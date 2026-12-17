"""WebSocket entry. The token stays out of the URL; see ``realtime.session``."""

from fastapi import APIRouter, WebSocket

from harness.realtime.session import serve_group_socket

router = APIRouter(tags=["realtime"])


@router.websocket("/ws/groups/{gid}")
async def group_socket(websocket: WebSocket, gid: str) -> None:
    await serve_group_socket(websocket, gid)
