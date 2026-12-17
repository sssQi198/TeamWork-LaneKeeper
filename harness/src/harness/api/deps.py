"""Shared FastAPI dependencies.

How to get a database connection
--------------------------------
``get_common_db`` opens one connection for the current request and closes it
when the request finishes. FastAPI may create that connection, run
``get_current_user`` / ``require_group`` / the endpoint, and close it on
different thread-pool threads. That is safe here because ``connect`` requires
``sqlite3.threadsafety == 3`` and disables ``check_same_thread``. It is still
one connection per request: do not store it, and do not use it from two
threads at the same time.

Sync routes should take the connection with ``Depends(get_common_db)`` and
pass ``access.group_id`` (the id loaded from ``common.db``) to
``open_group_db``. Close that group connection in a ``finally`` before the
endpoint returns; do not share it with another request.

``async def`` routes, WebSocket handlers, and background tasks must not touch
SQLite on the event loop. Open, use, and close the connection inside the
function passed to ``asyncio.to_thread``. Do not pass a connection that
another thread is still using into ``to_thread``.

Permissions
-----------
Group routes should depend on ``require_group`` instead of checking roles
inline::

    @router.get("/{gid}/messages")
    def list_messages(
        access: Annotated[GroupAccess, Depends(require_group(CHAT, Action.READ))],
        conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    ):
        group_id = access.group_id

``require_group(POLICY, Action.READ | STATUS | WRITE)`` applies section 5.1.
``require_group_manager`` is staff write access for the group itself
(rename, archive, remove members). Admin, teacher, and ta share it.
Students regenerate an invite or leave through separate dependencies.
``require_admin`` is user administration.
``require_overview`` is the staff-only read of ``GET /api/overview``.
Staff accounts are not group members; ``permits`` still ignores a membership
row for staff and uses the staff column only.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Header, Request

from harness.auth.permissions import (
    Action,
    ResourcePolicy,
    can_admin_users,
    can_create_group,
    can_leave_group,
    can_manage_groups,
    can_read_overview,
    can_regenerate_invite,
    permits,
)
from harness.auth.sessions import find_active_user
from harness.config import Settings
from harness.db.common import open_common
from harness.errors import ApiError
from harness.services.groups import find_group, has_membership
from harness.timeutil import Clock


@dataclass
class AuthContext:
    """The caller of one request. ``repr`` hides the password hash and token."""

    id: int
    username: str
    display_name: str
    role: str
    github_login: str | None
    disabled: bool
    created_at: str
    password_hash: str
    token_hash: str

    def __repr__(self) -> str:
        return f"AuthContext(id={self.id}, username={self.username!r}, role={self.role!r})"


@dataclass
class GroupAccess:
    """A group the caller is allowed to touch for this request."""

    group: sqlite3.Row
    user: AuthContext
    is_member: bool

    @property
    def group_id(self) -> str:
        return str(self.group["id"])


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def get_common_db(request: Request):
    conn = open_common(request.app.state.settings.data_dir)
    try:
        yield conn
    finally:
        conn.close()


def client_ip(request: Request) -> str:
    client = request.client
    if client is None or not client.host:
        return "unknown"
    return client.host


def get_current_user(
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    token = _bearer_token(authorization)
    row = find_active_user(conn, token, request.app.state.clock)
    if row is None:
        raise ApiError(401, "unauthorized", "未登录或登录已失效")
    if row["disabled"]:
        raise ApiError(401, "account_disabled", "账号已被禁用")
    return AuthContext(
        id=int(row["id"]),
        username=row["username"],
        display_name=row["display_name"],
        role=row["role"],
        github_login=row["github_login"],
        disabled=bool(row["disabled"]),
        created_at=row["created_at"],
        password_hash=row["password_hash"],
        token_hash=row["token_hash"],
    )


def require_group_creator(
    user: Annotated[AuthContext, Depends(get_current_user)],
) -> AuthContext:
    """Students and staff. Only a student creator becomes a member."""
    if not can_create_group(user.role):
        raise ApiError(403, "forbidden", "无权执行此操作")
    return user


def require_admin(
    user: Annotated[AuthContext, Depends(get_current_user)],
) -> AuthContext:
    if not can_admin_users(user.role):
        raise ApiError(403, "forbidden", "无权执行此操作")
    return user


def require_overview(
    user: Annotated[AuthContext, Depends(get_current_user)],
) -> AuthContext:
    """Admin, teacher, and ta. Students are rejected."""
    if not can_read_overview(user.role):
        raise ApiError(403, "forbidden", "无权执行此操作")
    return user


def require_group_manager(
    gid: str,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> GroupAccess:
    """Staff only: admin, teacher, and ta. The group must already exist."""
    group = find_group(conn, gid)
    if group is None:
        raise ApiError(404, "not_found", "小组不存在")
    if not can_manage_groups(user.role):
        raise ApiError(403, "forbidden", "无权修改该小组")
    return GroupAccess(
        group=group,
        user=user,
        is_member=has_membership(conn, group["id"], user.id),
    )


def require_invite_regenerator(
    gid: str,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> GroupAccess:
    """Staff, or a student who belongs to this group."""
    group = find_group(conn, gid)
    if group is None:
        raise ApiError(404, "not_found", "小组不存在")
    member = has_membership(conn, group["id"], user.id)
    if not can_regenerate_invite(user.role, is_member=member):
        raise ApiError(403, "forbidden", "无权修改该小组")
    return GroupAccess(group=group, user=user, is_member=member)


def require_group_leaver(
    gid: str,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> GroupAccess:
    """A student who belongs to this group. Staff are rejected."""
    group = find_group(conn, gid)
    if group is None:
        raise ApiError(404, "not_found", "小组不存在")
    member = has_membership(conn, group["id"], user.id)
    if not can_leave_group(user.role, is_member=member):
        raise ApiError(403, "forbidden", "只有本组学生可以退出小组")
    return GroupAccess(group=group, user=user, is_member=member)


@lru_cache
def require_group(policy: ResourcePolicy, action: Action) -> Callable:
    """Build a dependency that enforces one resource policy and action."""

    def dependency(
        gid: str,
        user: Annotated[AuthContext, Depends(get_current_user)],
        conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    ) -> GroupAccess:
        group = find_group(conn, gid)
        if group is None:
            raise ApiError(404, "not_found", "小组不存在")
        member = has_membership(conn, group["id"], user.id)
        if not permits(policy, action, user.role, is_member=member):
            raise ApiError(403, "forbidden", "无权访问该小组")
        return GroupAccess(group=group, user=user, is_member=member)

    return dependency


def _bearer_token(authorization: str | None) -> str:
    if authorization is None or not authorization.strip():
        raise ApiError(401, "unauthorized", "未登录")
    scheme, _, rest = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not rest.strip():
        raise ApiError(401, "unauthorized", "未登录")
    token = rest.strip()
    if len(token) > 512:
        raise ApiError(401, "unauthorized", "未登录")
    return token
