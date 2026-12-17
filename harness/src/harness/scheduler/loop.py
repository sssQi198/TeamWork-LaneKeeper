"""One process-wide tick for reminders, weekly reports, and GitHub polling.

The loop starts with the application and uses the injected clock. Tests call
``check_now`` instead of waiting for Sunday. Database work runs in a worker
thread. A model call, when a weekly report is actually due, happens on the
event loop between those threads.

GitHub polling runs in the same tick, after the weekly step. Each group waits
for its ``stagger_offset`` minute inside the poll interval. The transport is
``UrllibTransport`` unless a caller passes another one.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass

from agents import Model

from harness.assistant.model import RetrySleep
from harness.assistant.reports import compose_report
from harness.assistant.texts import REPORT_FAILURE_TEXT, REPORT_QUOTA_TEXT
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.errors import ApiError
from harness.github.client import GithubTransport
from harness.realtime import publish
from harness.realtime.hub import EventHub
from harness.scheduler.reminders import deliver_reminders
from harness.scheduler.timing import due_weeks, stagger_offset
from harness.services.github import poll_if_due
from harness.services.messages import create_notice_message
from harness.services.reports import insert_proactive, proactive_count, system_notice_exists
from harness.services.usage import business_day_bounds
from harness.timeutil import Clock, format_utc, parse_api_datetime, utc_timestamp

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Group:
    group_id: str
    created_at: str


class Scheduler:
    """Runs reminder and weekly checks for every active group."""

    def __init__(
        self,
        settings: Settings,
        clock: Clock,
        hub: EventHub,
        *,
        model: Model | None = None,
        autostart: bool = True,
        retry_sleep: RetrySleep | None = None,
        github_transport: GithubTransport | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._hub = hub
        self.model = model
        self.retry_sleep = retry_sleep
        self.github_transport = github_transport
        self._autostart = autostart
        self._interval = settings.scheduler_interval_seconds
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock: asyncio.Lock | None = None
        self._closed = False
        self._unconfigured_logged = False
        self._ticks = 0
        self._tick_cond = threading.Condition()

    @property
    def started(self) -> bool:
        task = self._task
        return task is not None and not task.done()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Call from the app lifespan, on the running loop."""
        self._loop = loop
        self._lock = asyncio.Lock()
        if self._autostart:
            self._task = loop.create_task(self._run(), name="scheduler")

    async def aclose(self) -> None:
        """Cancel the loop. In-flight work stops without an extra notice."""
        self._closed = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._task = None
        self._loop = None

    def check_now(self, timeout: float = 30.0) -> None:
        """Run one check for the clock's current instant and wait until it finishes."""
        loop = self._loop
        if loop is None:
            raise RuntimeError("scheduler is not running")
        future = asyncio.run_coroutine_threadsafe(self.run_once(), loop)
        future.result(timeout)

    def wait_ticks(self, count: int, timeout: float = 2.0) -> None:
        """Block until the background loop has finished at least ``count`` ticks."""
        deadline = time.monotonic() + timeout
        with self._tick_cond:
            while self._ticks < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("scheduler tick did not finish")
                self._tick_cond.wait(remaining)

    async def _run(self) -> None:
        try:
            while not self._closed:
                try:
                    await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("scheduler tick failed")
                with self._tick_cond:
                    self._ticks += 1
                    self._tick_cond.notify_all()
                if self._closed:
                    return
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            return

    async def run_once(self) -> None:
        """Check every active group once. Overlapping calls wait for each other."""
        if self._lock is None:
            await self._tick()
            return
        async with self._lock:
            if self._closed:
                return
            await self._tick()

    async def _tick(self) -> None:
        now = self._clock()
        try:
            groups = await asyncio.to_thread(_list_groups, self._settings)
        except Exception:
            logger.warning("scheduler could not list groups")
            return
        for group in groups:
            if self._closed:
                return
            try:
                await self._remind(group, now)
                await self._weekly(group, now)
                await self._github(group)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("scheduler skipped group %s", group.group_id)

    async def _github(self, group: _Group) -> None:
        """Poll this group when its staggered minute is due. Failures stay here."""
        try:
            tasks = await asyncio.to_thread(
                poll_if_due,
                self._settings,
                self._clock,
                group.group_id,
                self.github_transport,
            )
        except Exception:
            logger.warning("github poll failed for group %s", group.group_id)
            return
        for task in tasks:
            publish(self._hub, group.group_id, "task.updated", task)

    async def _remind(self, group: _Group, now) -> None:
        message = await asyncio.to_thread(
            deliver_reminders,
            self._settings,
            self._clock,
            group.group_id,
            now,
        )
        if message is not None:
            publish(self._hub, group.group_id, "message.created", message)

    async def _weekly(self, group: _Group, now) -> None:
        if not self._settings.llm_configured:
            if not self._unconfigured_logged:
                logger.warning("weekly reports are off until the model is configured")
                self._unconfigured_logged = True
            return
        try:
            created = parse_api_datetime(group.created_at)
        except ValueError:
            logger.warning("scheduler skipped weekly reports for group %s", group.group_id)
            return
        offset = stagger_offset(group.group_id, self._settings.weekly_stagger_minutes)
        windows = due_weeks(
            now,
            created,
            self._settings.timezone,
            self._settings.weekly_weekday,
            self._settings.weekly_time,
            offset,
        )
        if not windows:
            return
        periods = await asyncio.to_thread(_weekly_periods, self._settings, group.group_id)
        for window in windows:
            key = (format_utc(window.period_start), format_utc(window.period_end))
            if key in periods:
                continue
            allowed = await asyncio.to_thread(_under_cap, self._settings, group.group_id, now)
            if not allowed:
                return
            try:
                report = await compose_report(
                    settings=self._settings,
                    clock=self._clock,
                    model=self.model,
                    group_id=group.group_id,
                    kind="weekly",
                    period_start=window.period_start,
                    period_end=window.period_end,
                    created_by_kind="assistant",
                    created_by_user_id=None,
                    retry_sleep=self.retry_sleep,
                )
            except ApiError as exc:
                await self._on_report_error(group.group_id, exc, now)
                if exc.code == "weekly_report_exists":
                    periods.add(key)
                    continue
                return
            periods.add(key)
            publish(self._hub, group.group_id, "report.created", report)
            message = await self._post_weekly(group.group_id, report)
            if message is not None:
                publish(self._hub, group.group_id, "message.created", message)

    async def _on_report_error(self, group_id: str, exc: ApiError, now) -> None:
        logger.warning("weekly report skipped for group %s (%s)", group_id, exc.code)
        if exc.code == "quota_exceeded":
            text = REPORT_QUOTA_TEXT
        elif exc.code == "report_failed":
            text = REPORT_FAILURE_TEXT
        else:
            return
        try:
            message = await asyncio.to_thread(
                _post_fixed_once,
                self._settings,
                self._clock,
                group_id,
                text,
                now,
            )
        except Exception:
            logger.warning("scheduler notice was not saved for group %s", group_id)
            return
        if message is not None:
            publish(self._hub, group_id, "message.created", message)

    async def _post_weekly(self, group_id: str, report: dict) -> dict | None:
        try:
            return await asyncio.to_thread(
                _post_weekly,
                self._settings,
                self._clock,
                group_id,
                report,
            )
        except Exception:
            logger.warning("weekly report notice was not saved for group %s", group_id)
            return None


def _list_groups(settings: Settings) -> list[_Group]:
    common = open_common(settings.data_dir)
    try:
        rows = common.execute(
            """
            SELECT id, created_at FROM groups
            WHERE archived = 0
            ORDER BY id
            """
        ).fetchall()
        return [_Group(str(row["id"]), str(row["created_at"])) for row in rows]
    finally:
        common.close()


def _weekly_periods(settings: Settings, group_id: str) -> set[tuple[str, str]]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            rows = group_db.execute(
                "SELECT period_start, period_end FROM reports WHERE kind = 'weekly'"
            ).fetchall()
            return {(str(row["period_start"]), str(row["period_end"])) for row in rows}
        finally:
            group_db.close()
    finally:
        common.close()


def _under_cap(settings: Settings, group_id: str, now) -> bool:
    start, end = business_day_bounds(now, settings.timezone)
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            return proactive_count(group_db, start, end) < settings.proactive_daily_limit
        finally:
            group_db.close()
    finally:
        common.close()


def _post_weekly(settings: Settings, clock: Clock, group_id: str, report: dict) -> dict:
    content = f"【周报】{report['period_start']} 至 {report['period_end']}\n{report['content']}"
    sent_at = utc_timestamp(clock)

    def record(group_db) -> None:
        insert_proactive(group_db, "weekly", sent_at)

    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            return create_notice_message(
                group_db,
                common,
                clock,
                sender_kind="assistant",
                content=content,
                assistant_name=settings.assistant_name,
                within_transaction=record,
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _post_fixed_once(
    settings: Settings,
    clock: Clock,
    group_id: str,
    content: str,
    now,
) -> dict | None:
    start, end = business_day_bounds(now, settings.timezone)
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            if system_notice_exists(group_db, content, start, end):
                return None
            return create_notice_message(
                group_db,
                common,
                clock,
                sender_kind="system",
                content=content,
                assistant_name=settings.assistant_name,
            )
        finally:
            group_db.close()
    finally:
        common.close()
