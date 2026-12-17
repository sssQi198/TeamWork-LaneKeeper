"""In-process fan-out for one group's authenticated WebSocket connections.

A request thread must not wait on client sockets and must not touch this
object's queues except through ``call_soon_threadsafe``. ``deliver`` only
schedules work on the event loop. Each connection has its own queue, so one
slow client does not block the others or the loop.

Later milestones should not import this module's internals. Call
``harness.realtime.publish`` instead.
"""

import asyncio
from collections.abc import Callable

# Close codes in the private-use range, plus a few standard ones.
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404
CLOSE_BAD_MESSAGE = 4400
CLOSE_GOING_AWAY = 1001
CLOSE_TOO_SLOW = 1013
CLOSE_INTERNAL = 1011

DEFAULT_WS_AUTH_TIMEOUT_SECONDS = 10.0
DEFAULT_SESSION_CHECK_INTERVAL_SECONDS = 5.0

_QUEUE_MAX = 256
CLOSE_ITEM = object()
GONE_ITEM = object()


class Subscription:
    """One authenticated socket. The hub never stores the socket itself."""

    def __init__(self, group_id: str, user_id: int, token_hash: str) -> None:
        self.group_id = group_id
        self.user_id = user_id
        self.token_hash = token_hash
        self.queue: asyncio.Queue[object] = asyncio.Queue(maxsize=_QUEUE_MAX)
        self.wake = asyncio.Event()
        self.ready = asyncio.Event()
        self.close_code = 1000
        self.close_reason = ""
        self.close_requested = False
        self.client_gone = False

    def __repr__(self) -> str:
        return f"Subscription(group_id={self.group_id!r}, user_id={self.user_id})"


class EventHub:
    """Connections keyed by the group id stored in ``common.db``."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._by_group: dict[str, set[Subscription]] = {}
        self._by_token: dict[str, set[Subscription]] = {}
        self._closed = False

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Call from the app lifespan, on the running loop."""
        self._loop = loop
        self._closed = False

    async def aclose(self) -> None:
        """Ask remaining sockets to close. Safe to call from the lifespan."""
        self._closed = True
        for sub in self._all():
            self.close_subscription(sub, CLOSE_GOING_AWAY, "服务器正在关闭")
        self._loop = None

    def activate(self, sub: Subscription) -> None:
        """Make ``sub`` visible to fan-out. Call on the event loop, before awaiting."""
        self._by_group.setdefault(sub.group_id, set()).add(sub)
        self._by_token.setdefault(sub.token_hash, set()).add(sub)

    def deactivate(self, sub: Subscription) -> None:
        group = self._by_group.get(sub.group_id)
        if group is not None:
            group.discard(sub)
            if not group:
                del self._by_group[sub.group_id]
        tokens = self._by_token.get(sub.token_hash)
        if tokens is not None:
            tokens.discard(sub)
            if not tokens:
                del self._by_token[sub.token_hash]

    def deliver(self, group_id: str, payload: dict[str, object]) -> None:
        """Schedule one event. Returns immediately; does not wait for clients.

        Raises ``RuntimeError`` when the process is not serving, so a caller
        finds out instead of blocking forever on a socket that will never
        receive the event.
        """

        def fanout() -> None:
            if self._closed:
                return
            for sub in self._members(group_id):
                self.enqueue(sub, payload)

        self._on_loop(fanout, required=True)

    def disconnect_member(self, group_id: str, user_id: int) -> None:
        """Close this user's sockets in one group. Safe from a request thread."""

        def close() -> None:
            for sub in self._members(group_id):
                if sub.user_id == user_id:
                    self.close_subscription(sub, CLOSE_FORBIDDEN, "已不在该小组")

        self._on_loop(close, required=False)

    def disconnect_token(self, token_hash: str) -> None:
        """Close every socket that authenticated with this session."""

        def close() -> None:
            for sub in list(self._by_token.get(token_hash, ())):
                self.close_subscription(sub, CLOSE_UNAUTHORIZED, "登录已失效")

        self._on_loop(close, required=False)

    def request_session_check(self) -> None:
        """Re-read sessions now. Tests call this after moving the injected clock."""

        def wake() -> None:
            for sub in self._all():
                sub.wake.set()

        self._on_loop(wake, required=False)

    def enqueue(self, sub: Subscription, item: object) -> None:
        """Queue an outgoing event. Call on the event loop."""
        if sub.close_requested or sub.client_gone:
            return
        if sub.queue.full():
            self.close_subscription(sub, CLOSE_TOO_SLOW, "连接发送过慢")
            return
        sub.queue.put_nowait(item)

    def mark_client_gone(self, sub: Subscription) -> None:
        if sub.client_gone:
            return
        sub.client_gone = True
        self._put_control(sub, GONE_ITEM)

    def close_subscription(self, sub: Subscription, code: int, reason: str) -> None:
        if sub.close_requested or sub.client_gone:
            return
        sub.close_requested = True
        sub.close_code = code
        sub.close_reason = reason
        self._put_control(sub, CLOSE_ITEM)

    def _put_control(self, sub: Subscription, item: object) -> None:
        if sub.queue.full():
            try:
                sub.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            sub.queue.put_nowait(item)
        except asyncio.QueueFull:
            return

    def _members(self, group_id: str) -> list[Subscription]:
        return list(self._by_group.get(group_id, ()))

    def _all(self) -> list[Subscription]:
        return [sub for subs in self._by_group.values() for sub in subs]

    def _on_loop(self, callback: Callable[[], None], *, required: bool) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            if required:
                raise RuntimeError("event hub is not running")
            return
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:
            if required:
                raise
