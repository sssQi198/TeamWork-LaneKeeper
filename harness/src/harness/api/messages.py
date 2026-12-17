"""Group chat HTTP API.

Sending a message stores the row, broadcasts it, and returns that row. When
the stored ``mention_assistant`` flag is set, a group assistant run is
scheduled. The response does not wait for the run.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from harness.api.deps import GroupAccess, get_clock, get_common_db, get_settings, require_group
from harness.api.schemas import CreateMessageIn
from harness.auth.permissions import CHAT, Action
from harness.config import Settings
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.realtime import publish
from harness.services import messages as message_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["messages"])

_LIMIT_DEFAULT = 50
_LIMIT_MAX = 200


@router.get("/groups/{gid}/messages", summary="读取群聊消息")
def list_messages(
    access: Annotated[GroupAccess, Depends(require_group(CHAT, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    before_id: Annotated[int | None, Query(ge=1)] = None,
    after_id: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=_LIMIT_MAX)] = _LIMIT_DEFAULT,
) -> dict:
    if before_id is not None and after_id is not None:
        raise ApiError(422, "conflicting_cursors", "before_id 和 after_id 不能同时使用")
    with _group_db(settings, conn, access.group_id) as group_db:
        return message_service.list_messages(
            group_db,
            conn,
            before_id=before_id,
            after_id=after_id,
            limit=limit,
            assistant_name=settings.assistant_name,
        )


@router.post("/groups/{gid}/messages", summary="发送群聊消息", status_code=201)
def create_message(
    body: CreateMessageIn,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(CHAT, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        message = message_service.create_user_message(
            group_db,
            conn,
            clock,
            group_id=access.group_id,
            sender_user_id=access.user.id,
            content=body.content,
            mentions=body.mentions,
            mention_assistant=body.mention_assistant,
            assistant_name=settings.assistant_name,
        )
    publish(request.app.state.hub, access.group_id, "message.created", message)
    if message["mention_assistant"]:
        request.app.state.assistant.kick(access.group_id)
    return message


@contextmanager
def _group_db(
    settings: Settings,
    common: sqlite3.Connection,
    group_id: str,
) -> Iterator[sqlite3.Connection]:
    """Open the group file for this request and close it before returning.

    ``group_id`` comes from the row already loaded out of ``common.db``.
    """
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
    except GroupNotFound:
        raise ApiError(404, "not_found", "小组不存在") from None
    try:
        yield group_db
    finally:
        group_db.close()
