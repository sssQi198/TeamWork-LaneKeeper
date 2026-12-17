"""One group WebSocket: authenticate, then push events until the socket ends.

The handler is ``async``. SQLite work is a whole open/use/close inside
``asyncio.to_thread``. Outgoing frames are sent by a single task so a broadcast
never waits on the event loop for a slow client; ``EventHub.deliver`` only
enqueues.
"""

import asyncio
import json
import logging
from collections.abc import Callable

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from harness.realtime.access import SocketDenial, SocketOk, authenticate_socket, revalidate_socket
from harness.realtime.hub import (
    CLOSE_BAD_MESSAGE,
    CLOSE_INTERNAL,
    CLOSE_ITEM,
    CLOSE_UNAUTHORIZED,
    GONE_ITEM,
    EventHub,
    Subscription,
)
from harness.timeutil import Clock

logger = logging.getLogger(__name__)

_MAX_CLIENT_TEXT = 4096


async def serve_group_socket(websocket: WebSocket, gid: str) -> None:
    """Accept, require an auth message, then stay up for ping and events.

    The token is read from ``{"type":"auth","token":"..."}`` only. Query
    parameters are ignored.
    """
    await websocket.accept()
    try:
        await _authenticated_session(websocket, gid)
    except WebSocketDisconnect:
        return
    except Exception:
        logger.exception("group websocket failed")
        await _safe_close(websocket, CLOSE_INTERNAL, "服务器内部错误")


async def _authenticated_session(websocket: WebSocket, gid: str) -> None:
    settings = websocket.app.state.settings
    clock: Clock = websocket.app.state.clock
    timeout = float(websocket.app.state.ws_auth_timeout)
    text = await _read_auth_text(websocket, timeout)
    if text is None:
        return
    token = _token_from_auth(text)
    if token is None:
        await _safe_close(websocket, CLOSE_UNAUTHORIZED, "未登录或登录已失效")
        return
    try:
        result = await asyncio.to_thread(
            authenticate_socket,
            settings.data_dir,
            token,
            gid,
            clock,
        )
    except Exception:
        logger.exception("websocket authentication failed")
        await _safe_close(websocket, CLOSE_INTERNAL, "服务器内部错误")
        return
    if isinstance(result, SocketDenial):
        await _safe_close(websocket, result.code, result.reason)
        return
    hub: EventHub = websocket.app.state.hub
    sub = Subscription(result.group_id, result.user_id, result.token_hash)
    # Register before the first await that follows, so a message posted after
    # the client sees "ready" is queued behind that frame rather than dropped.
    hub.activate(sub)
    try:
        await _run(
            websocket,
            hub,
            sub,
            ready={"type": "ready", "last_message_id": result.last_message_id},
            check=_checker(settings.data_dir, result, clock),
            interval=float(websocket.app.state.ws_session_check_interval),
        )
    finally:
        hub.deactivate(sub)


def _checker(data_dir, result: SocketOk, clock: Clock) -> Callable[[], SocketDenial | None]:
    def check() -> SocketDenial | None:
        return revalidate_socket(data_dir, result.token_hash, result.group_id, clock)

    return check


async def _run(
    websocket: WebSocket,
    hub: EventHub,
    sub: Subscription,
    *,
    ready: dict,
    check: Callable[[], SocketDenial | None],
    interval: float,
) -> None:
    send_task = asyncio.create_task(_send_loop(websocket, sub, ready), name="ws-send")
    watch_task = asyncio.create_task(_watch_loop(hub, sub, interval, check), name="ws-watch")
    recv_task = asyncio.create_task(_receive_loop(websocket, hub, sub, check), name="ws-recv")
    tasks = (send_task, watch_task, recv_task)
    try:
        await send_task
    finally:
        # TestClient cancels this task on disconnect. Finish the child tasks
        # before that cancellation moves on, or it takes down every socket
        # sharing the server's task group.
        await _finish_tasks(tasks)


async def _finish_tasks(tasks: tuple[asyncio.Task[object], ...]) -> None:
    """Cancel the socket's tasks and wait until they finish.

    The TestClient cancels this task as soon as the client disconnects, which
    can land in the middle of this wait. Clearing that flag lets the wait
    finish; the caller's cancel scope still ends the ASGI task afterwards.
    """
    for task in tasks:
        task.cancel()
    current = asyncio.current_task()
    for _attempt in range(20):
        if current is not None:
            while current.cancelling():
                current.uncancel()
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            if all(task.done() for task in tasks):
                return
            continue
        for result in results:
            if isinstance(result, Exception):
                logger.error("websocket task ended with an error", exc_info=result)
        return


async def _send_loop(websocket: WebSocket, sub: Subscription, ready: dict) -> None:
    try:
        await websocket.send_json(ready)
    except (WebSocketDisconnect, RuntimeError):
        return
    sub.ready.set()
    while True:
        item = await sub.queue.get()
        if item is GONE_ITEM:
            return
        if item is CLOSE_ITEM:
            await _safe_close(websocket, sub.close_code, sub.close_reason)
            return
        try:
            await websocket.send_json(item)
        except (WebSocketDisconnect, RuntimeError):
            return


async def _receive_loop(
    websocket: WebSocket,
    hub: EventHub,
    sub: Subscription,
    check: Callable[[], SocketDenial | None],
) -> None:
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                hub.mark_client_gone(sub)
                return
            if sub.close_requested or sub.client_gone:
                return
            text = message.get("text")
            if not isinstance(text, str):
                hub.close_subscription(sub, CLOSE_BAD_MESSAGE, "无法识别的消息")
                return
            if len(text) > _MAX_CLIENT_TEXT:
                hub.close_subscription(sub, CLOSE_BAD_MESSAGE, "消息过长")
                return
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                hub.close_subscription(sub, CLOSE_BAD_MESSAGE, "消息不是 JSON")
                return
            if not isinstance(payload, dict) or payload.get("type") != "ping":
                continue
            try:
                denial = await asyncio.to_thread(check)
            except Exception:
                logger.exception("session check failed for group %s", sub.group_id)
                hub.close_subscription(sub, CLOSE_INTERNAL, "服务器内部错误")
                return
            if denial is not None:
                hub.close_subscription(sub, denial.code, denial.reason)
                return
            hub.enqueue(sub, {"type": "pong"})
    except WebSocketDisconnect:
        hub.mark_client_gone(sub)


async def _watch_loop(
    hub: EventHub,
    sub: Subscription,
    interval: float,
    check: Callable[[], SocketDenial | None],
) -> None:
    await sub.ready.wait()
    while True:
        if sub.client_gone or sub.close_requested:
            return
        try:
            if interval > 0:
                await asyncio.wait_for(sub.wake.wait(), timeout=interval)
            else:
                await sub.wake.wait()
        except TimeoutError:
            pass
        sub.wake.clear()
        if sub.client_gone or sub.close_requested:
            return
        try:
            denial = await asyncio.to_thread(check)
        except Exception:
            logger.exception("session check failed for group %s", sub.group_id)
            continue
        if denial is not None:
            hub.close_subscription(sub, denial.code, denial.reason)
            return


async def _read_auth_text(websocket: WebSocket, timeout: float) -> str | None:
    try:
        message = await asyncio.wait_for(websocket.receive(), timeout=timeout)
    except TimeoutError:
        await _safe_close(websocket, CLOSE_UNAUTHORIZED, "认证超时")
        return None
    except WebSocketDisconnect:
        return None
    if message["type"] == "websocket.disconnect":
        return None
    text = message.get("text")
    if not isinstance(text, str) or len(text) > _MAX_CLIENT_TEXT:
        await _safe_close(websocket, CLOSE_BAD_MESSAGE, "认证消息不正确")
        return None
    return text


def _token_from_auth(text: str) -> str | None:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or payload.get("type") != "auth":
        return None
    token = payload.get("token")
    if not isinstance(token, str) or not token or len(token) > 512:
        return None
    return token


async def _safe_close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except RuntimeError:
        return
