"""Decide whether a WebSocket may enter or stay in a group's chat.

Every function opens the databases it needs and closes them before returning.
Callers running on the event loop must use ``asyncio.to_thread`` around the
whole function. Do not pass a live connection in.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from harness.auth.permissions import CHAT, Action, permits
from harness.auth.sessions import find_active_user
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.realtime.hub import CLOSE_FORBIDDEN, CLOSE_NOT_FOUND, CLOSE_UNAUTHORIZED
from harness.services.groups import find_group, has_membership
from harness.services.messages import last_message_id
from harness.timeutil import Clock, is_expired

_TOKEN_MAX = 512


@dataclass(frozen=True)
class SocketOk:
    user_id: int
    token_hash: str
    group_id: str
    last_message_id: int


@dataclass(frozen=True)
class SocketDenial:
    code: int
    reason: str


def authenticate_socket(
    data_dir: Path,
    token: str,
    group_id: str,
    clock: Clock,
) -> SocketOk | SocketDenial:
    """Validate a bearer token and student membership. Staff are denied.

    The token is the raw value from the auth message, never from the URL.
    ``last_message_id`` is read only after the chat permission check succeeds,
    so a teacher or a non-member does not open the group database.
    """
    if not isinstance(token, str) or not token or len(token) > _TOKEN_MAX:
        return SocketDenial(CLOSE_UNAUTHORIZED, "未登录或登录已失效")
    common = open_common(data_dir)
    group_db: sqlite3.Connection | None = None
    try:
        user = find_active_user(common, token, clock)
        if user is None or user["disabled"]:
            return SocketDenial(CLOSE_UNAUTHORIZED, "未登录或登录已失效")
        group = find_group(common, group_id)
        if group is None:
            return SocketDenial(CLOSE_NOT_FOUND, "小组不存在")
        stored_id = str(group["id"])
        member = has_membership(common, stored_id, int(user["id"]))
        if not permits(CHAT, Action.READ, str(user["role"]), is_member=member):
            return SocketDenial(CLOSE_FORBIDDEN, "无权访问该小组的聊天")
        group_db = open_group_db(data_dir, common, stored_id)
        return SocketOk(
            user_id=int(user["id"]),
            token_hash=str(user["token_hash"]),
            group_id=stored_id,
            last_message_id=last_message_id(group_db),
        )
    finally:
        if group_db is not None:
            group_db.close()
        common.close()


def revalidate_socket(
    data_dir: Path,
    token_hash: str,
    group_id: str,
    clock: Clock,
) -> SocketDenial | None:
    """Return a close reason when the session or membership is no longer valid.

    ``None`` means the socket may stay. ``group_id`` must be the id stored at
    authentication time. An expired session row is deleted, matching HTTP.
    """
    common = open_common(data_dir)
    try:
        row = common.execute(
            """
            SELECT users.id, users.role, users.disabled, sessions.expires_at
            FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if row is None:
            return SocketDenial(CLOSE_UNAUTHORIZED, "登录已失效")
        if is_expired(row["expires_at"], clock()):
            common.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            return SocketDenial(CLOSE_UNAUTHORIZED, "登录已失效")
        if row["disabled"]:
            return SocketDenial(CLOSE_UNAUTHORIZED, "账号已被禁用")
        member = has_membership(common, group_id, int(row["id"]))
        if not permits(CHAT, Action.READ, str(row["role"]), is_member=member):
            return SocketDenial(CLOSE_FORBIDDEN, "已不在该小组")
        return None
    finally:
        common.close()
