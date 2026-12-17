"""One assistant run per group, with a process-wide cap.

A mention schedules a run. Mentions that arrive while that run is in progress
set a flag and become the next run, after this one releases its slot. Two
runs of the same group never overlap. The whole run has one timeout. Database
work opens, uses, and closes its connections inside ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from agents import Agent, Model, RunConfig, Runner

from harness.assistant.context import (
    SUMMARY_INSTRUCTIONS,
    load_reply_context,
    next_summary_batch,
    render_instructions,
    render_summary_input,
    render_transcript,
    store_summary,
)
from harness.assistant.limits import (
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_MAX_TOOL_ROUNDS,
    DEFAULT_RUN_TIMEOUT_SECONDS,
    MAX_SUMMARY_ROUNDS,
    RECENT_MESSAGE_LIMIT,
    SUMMARY_BACKLOG,
    SUMMARY_BATCH,
)
from harness.assistant.model import (
    NO_SDK_RETRY,
    AssistantModelError,
    MeteredModel,
    QuotaExceeded,
    RetrySleep,
    UsageKind,
    build_chat_model,
    close_chat_model,
    response_text,
)
from harness.assistant.texts import (
    EMPTY_REPLY_TEXT,
    FAILURE_TEXT,
    NOT_CONFIGURED_TEXT,
    QUOTA_TEXT,
)
from harness.assistant.tools import build_tools
from harness.config import Settings
from harness.realtime import publish
from harness.realtime.hub import EventHub
from harness.services import messages as message_service
from harness.timeutil import Clock

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GateView:
    """How many runs have reached the global cap, and how many are waiting."""

    arrived: int
    used: int
    waiting: int


class SlotGate:
    """Limits concurrent runs. Only the event-loop thread may call it."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("concurrency limit must be at least 1")
        self.limit = limit
        self.arrived = 0
        self.used = 0
        self.waiting = 0
        self._waiters: list[asyncio.Future[None]] = []

    async def acquire(self, on_change: Callable[[], None]) -> None:
        self.arrived += 1
        if self.used < self.limit and not self._waiters:
            self.used += 1
            on_change()
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append(future)
        self.waiting = len(self._waiters)
        on_change()
        try:
            await future
        except asyncio.CancelledError:
            self._drop(future)
            on_change()
            raise
        self.waiting = len(self._waiters)
        on_change()

    def release(self) -> None:
        if self._waiters:
            future = self._waiters.pop(0)
            self.waiting = len(self._waiters)
            if not future.done():
                future.set_result(None)
            return
        if self.used > 0:
            self.used -= 1

    def cancel_waiters(self) -> None:
        waiters = self._waiters
        self._waiters = []
        self.waiting = 0
        for future in waiters:
            if not future.done():
                future.cancel()

    def _drop(self, future: asyncio.Future[None]) -> None:
        self._waiters = [item for item in self._waiters if item is not future]
        self.waiting = len(self._waiters)


class AssistantRunner:
    """Schedules assistant runs for the groups of one process."""

    def __init__(
        self,
        settings: Settings,
        clock: Clock,
        hub: EventHub,
        *,
        model: Model | None = None,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
        timeout_seconds: float = DEFAULT_RUN_TIMEOUT_SECONDS,
        retry_sleep: RetrySleep | None = None,
        recent_messages: int = RECENT_MESSAGE_LIMIT,
        summary_backlog: int = SUMMARY_BACKLOG,
    ) -> None:
        if max_concurrent < 1 or max_tool_rounds < 1 or timeout_seconds <= 0:
            raise ValueError("assistant limits must be positive")
        if recent_messages < 1 or summary_backlog < 0:
            raise ValueError("assistant history limits are invalid")
        self._settings = settings
        self._clock = clock
        self._hub = hub
        self._model = model
        self._max_concurrent = max_concurrent
        self._max_tool_rounds = max_tool_rounds
        self._timeout = timeout_seconds
        self._retry_sleep = retry_sleep
        self._recent_messages = recent_messages
        self._summary_backlog = summary_backlog
        self._cond = threading.Condition()
        self._idle = threading.Event()
        self._idle.set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._gate: SlotGate | None = None
        self._closed = False
        self._pending: set[str] = set()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._running: set[str] = set()
        self._max_running = 0
        self._kicks_handled = 0
        self._gate_arrived = 0
        self._gate_used = 0
        self._gate_waiting = 0

    @property
    def max_concurrent(self) -> int:
        return self._max_concurrent

    @property
    def running_count(self) -> int:
        with self._cond:
            return len(self._running)

    @property
    def max_running_seen(self) -> int:
        with self._cond:
            return self._max_running

    @property
    def kicks_handled(self) -> int:
        with self._cond:
            return self._kicks_handled

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Call from the app lifespan, on the running loop."""
        self._loop = loop
        self._gate = SlotGate(self._max_concurrent)
        loop.call_soon(self._start_pending)

    async def aclose(self) -> None:
        """Cancel in-flight runs. Does not post a failure notice for shutdown."""
        self._closed = True
        if self._gate is not None:
            self._gate.cancel_waiters()
        with self._cond:
            tasks = [task for task in self._tasks.values() if not task.done()]
            self._pending.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._loop = None
        with self._cond:
            self._tasks.clear()
            self._running.clear()
            self._idle.set()

    def kick(self, group_id: str) -> None:
        """Schedule a run, or fold this mention into the run that follows the current one."""
        with self._cond:
            if self._closed:
                return
            self._pending.add(group_id)
            self._idle.clear()
            loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._on_loop_kick, group_id)

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Block until every scheduled mention has finished. Tests use this."""
        if not self._idle.wait(timeout):
            raise TimeoutError("assistant run did not finish")

    def wait_kicks(self, count: int, timeout: float = 2.0) -> None:
        """Block until the loop has observed at least ``count`` mentions."""
        deadline = _deadline(timeout)
        with self._cond:
            while self._kicks_handled < count:
                remaining = deadline - _now()
                if remaining <= 0:
                    raise TimeoutError("assistant kick was not observed")
                self._cond.wait(remaining)

    def wait_gate(self, arrived: int, timeout: float = 2.0) -> GateView:
        """Block until at least ``arrived`` runs have reached the global cap."""
        deadline = _deadline(timeout)
        with self._cond:
            while self._gate_arrived < arrived:
                remaining = deadline - _now()
                if remaining <= 0:
                    raise TimeoutError("assistant gate was not reached")
                self._cond.wait(remaining)
            return GateView(self._gate_arrived, self._gate_used, self._gate_waiting)

    def _start_pending(self) -> None:
        with self._cond:
            groups = list(self._pending)
        for group_id in groups:
            self._ensure_worker(group_id)

    def _on_loop_kick(self, group_id: str) -> None:
        with self._cond:
            self._kicks_handled += 1
            self._cond.notify_all()
        self._ensure_worker(group_id)

    def _ensure_worker(self, group_id: str) -> None:
        with self._cond:
            if self._closed:
                return
            current = self._tasks.get(group_id)
            if current is not None and not current.done():
                return
            task = asyncio.create_task(self._worker(group_id), name=f"assistant-{group_id}")
            self._tasks[group_id] = task

    async def _worker(self, group_id: str) -> None:
        try:
            while not self._closed:
                with self._cond:
                    if group_id not in self._pending:
                        return
                    self._pending.discard(group_id)
                gate = self._gate
                if gate is None:
                    return
                await gate.acquire(self._publish_gate)
                with self._cond:
                    self._running.add(group_id)
                    self._max_running = max(self._max_running, len(self._running))
                try:
                    if not self._closed:
                        await self._execute(group_id)
                finally:
                    with self._cond:
                        self._running.discard(group_id)
                    gate.release()
                    self._publish_gate()
        finally:
            self._finish_worker(group_id)

    def _finish_worker(self, group_id: str) -> None:
        with self._cond:
            current = self._tasks.get(group_id)
            if current is asyncio.current_task():
                self._tasks.pop(group_id, None)
            restart = (
                not self._closed and group_id in self._pending and group_id not in self._tasks
            )
            if not self._tasks and not self._pending:
                self._idle.set()
        if restart:
            self._ensure_worker(group_id)

    def _publish_gate(self) -> None:
        gate = self._gate
        if gate is None:
            return
        with self._cond:
            self._gate_arrived = gate.arrived
            self._gate_used = gate.used
            self._gate_waiting = gate.waiting
            self._cond.notify_all()

    async def _execute(self, group_id: str) -> None:
        self._status(group_id, "started")
        outcome = "finished"
        try:
            await asyncio.wait_for(self._body(group_id), self._timeout)
        except asyncio.CancelledError:
            raise
        except QuotaExceeded:
            await self._post_quietly(group_id, "assistant", QUOTA_TEXT)
        except Exception as exc:
            outcome = "failed"
            code = exc.code if isinstance(exc, AssistantModelError) else "error"
            logger.warning("assistant run failed for group %s (%s)", group_id, code)
            await self._post_quietly(group_id, "system", FAILURE_TEXT)
        self._status(group_id, outcome)

    async def _body(self, group_id: str) -> None:
        if not self._settings.llm_configured:
            await self._post(group_id, "assistant", NOT_CONFIGURED_TEXT)
            return
        inner = self._model
        owned = inner is None
        if inner is None:
            inner = build_chat_model(self._settings)
        kind = UsageKind("reply")
        metered = MeteredModel(
            inner,
            settings=self._settings,
            clock=self._clock,
            group_id=group_id,
            kind=kind,
            sleep=self._retry_sleep,
        )
        try:
            await self._summarize(group_id, metered, kind)
            reply = await self._reply(group_id, metered, kind)
            await self._post(group_id, "assistant", reply)
        finally:
            if owned:
                try:
                    await close_chat_model(inner)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("assistant model client was not closed for group %s", group_id)

    async def _summarize(self, group_id: str, model: MeteredModel, kind: UsageKind) -> None:
        for _ in range(MAX_SUMMARY_ROUNDS):
            batch = await asyncio.to_thread(
                next_summary_batch,
                self._settings.data_dir,
                group_id,
                assistant_name=self._settings.assistant_name,
                recent_limit=self._recent_messages,
                backlog=self._summary_backlog,
                batch_size=SUMMARY_BATCH,
            )
            if batch is None:
                return
            kind.kind = "summary"
            response = await model.get_response(
                SUMMARY_INSTRUCTIONS,
                render_summary_input(batch),
                NO_SDK_RETRY,
                [],
                None,
                [],
                _tracing_disabled(),
                previous_response_id=None,
                conversation_id=None,
                prompt=None,
            )
            text = response_text(response)
            if not text:
                raise AssistantModelError("empty_summary")
            await asyncio.to_thread(
                store_summary,
                self._settings.data_dir,
                self._clock,
                group_id,
                text,
                batch.last_message_id,
            )

    async def _reply(self, group_id: str, model: MeteredModel, kind: UsageKind) -> str:
        kind.kind = "reply"
        context = await asyncio.to_thread(
            load_reply_context,
            self._settings.data_dir,
            group_id,
            assistant_name=self._settings.assistant_name,
            recent_limit=self._recent_messages,
        )
        instructions = render_instructions(
            context,
            assistant_name=self._settings.assistant_name,
            timezone_name=self._settings.timezone,
            now=self._clock(),
        )
        agent = Agent(
            name=self._settings.assistant_name,
            instructions=instructions,
            model=model,
            tools=build_tools(
                data_dir=self._settings.data_dir,
                group_id=group_id,
                clock=self._clock,
                hub=self._hub,
                assistant_name=self._settings.assistant_name,
                settings=self._settings,
                model=model,
                retry_sleep=self._retry_sleep,
            ),
            model_settings=NO_SDK_RETRY,
        )
        result = await Runner.run(
            agent,
            render_transcript(context.recent),
            max_turns=self._max_tool_rounds + 1,
            run_config=RunConfig(tracing_disabled=True, trace_include_sensitive_data=False),
        )
        raw = result.final_output
        if not isinstance(raw, str) or not raw.strip():
            return EMPTY_REPLY_TEXT
        return raw.strip()

    async def _post(self, group_id: str, sender_kind: str, content: str) -> None:
        message = await asyncio.to_thread(self._insert, group_id, sender_kind, content)
        publish(self._hub, group_id, "message.created", message)

    async def _post_quietly(self, group_id: str, sender_kind: str, content: str) -> None:
        try:
            await self._post(group_id, sender_kind, content)
        except Exception:
            logger.warning("assistant notice was not saved for group %s", group_id)

    def _insert(self, group_id: str, sender_kind: str, content: str) -> dict:
        from harness.db.common import open_common
        from harness.db.group import open_group_db

        common = open_common(self._settings.data_dir)
        try:
            group_db = open_group_db(self._settings.data_dir, common, group_id)
            try:
                return message_service.create_notice_message(
                    group_db,
                    common,
                    self._clock,
                    sender_kind=sender_kind,
                    content=content,
                    assistant_name=self._settings.assistant_name,
                )
            finally:
                group_db.close()
        finally:
            common.close()

    def _status(self, group_id: str, phase: str) -> None:
        try:
            publish(self._hub, group_id, "assistant.status", {"phase": phase})
        except Exception:
            logger.warning("assistant status was not published for group %s", group_id)


def _tracing_disabled():
    from agents import ModelTracing

    return ModelTracing.DISABLED


def _now() -> float:
    return time.monotonic()


def _deadline(timeout: float) -> float:
    return _now() + timeout
