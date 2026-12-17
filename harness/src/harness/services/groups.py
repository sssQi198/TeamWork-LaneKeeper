"""Groups, invite codes, and memberships."""

import logging
import secrets
import shutil
import sqlite3
from pathlib import Path

from harness.auth.passwords import hash_password
from harness.auth.permissions import STAFF_ROLES
from harness.auth.sessions import issue_session
from harness.db.connection import transaction
from harness.db.group import (
    GROUP_ID_PATTERN,
    GroupNotFound,
    group_dir,
    initialize_group_storage,
)
from harness.errors import ApiError
from harness.present import group_out, member_out, sees_invite_code, user_out
from harness.timeutil import Clock, utc_timestamp
from harness.validate import (
    check_daily_token_limit,
    check_display_name,
    check_group_name,
    check_password,
    check_username,
    normalize_invite_code,
)

logger = logging.getLogger(__name__)

_GROUP_ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_INVITE_LENGTH = 10
_GROUP_COLUMNS = """
    id, name, invite_code, archived, daily_token_limit, created_by, created_at
"""


def register(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    username: str,
    password: str,
    display_name: str,
    invite_code: str | None,
) -> dict:
    username = check_username(username)
    password = check_password(password)
    display_name = check_display_name(display_name)
    group = None
    if invite_code:
        group = _require_joinable_group(conn, invite_code)
    password_hash = hash_password(password)
    created_at = utc_timestamp(clock)
    try:
        with transaction(conn):
            if conn.execute(
                "SELECT 1 FROM users WHERE username = ?",
                (username,),
            ).fetchone():
                raise ApiError(422, "username_taken", "用户名已被使用")
            conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, display_name, role,
                    github_login, disabled, created_at
                ) VALUES (?, ?, ?, 'student', NULL, 0, ?)
                """,
                (username, password_hash, display_name, created_at),
            )
            user_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            if group is not None:
                conn.execute(
                    """
                    INSERT INTO memberships (group_id, user_id, joined_at)
                    VALUES (?, ?, ?)
                    """,
                    (group["id"], user_id, created_at),
                )
            token, expires_at = issue_session(conn, user_id, clock)
    except sqlite3.IntegrityError as exc:
        raise ApiError(422, "username_taken", "用户名已被使用") from exc
    user = conn.execute(
        """
        SELECT id, username, display_name, role, github_login, disabled, created_at, email
        FROM users WHERE id = ?
        """,
        (user_id,),
    ).fetchone()
    payload = {
        "token": token,
        "expires_at": expires_at,
        "user": user_out(user),
    }
    if group is not None:
        payload["group"] = group_out(group, include_invite=False)
    return payload


def create_group(
    conn: sqlite3.Connection,
    data_dir: Path,
    clock: Clock,
    *,
    owner_id: int,
    role: str,
    name: str,
) -> dict:
    name = check_group_name(name)
    group_id = _new_group_id(conn)
    invite_code = _new_invite_code(conn)
    created_at = utc_timestamp(clock)
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO groups (
                id, name, invite_code, archived, daily_token_limit, created_by, created_at
            ) VALUES (?, ?, ?, 0, NULL, ?, ?)
            """,
            (group_id, name, invite_code, owner_id, created_at),
        )
        if role == "student":
            conn.execute(
                """
                INSERT INTO memberships (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
                """,
                (group_id, owner_id, created_at),
            )
    try:
        initialize_group_storage(data_dir, conn, group_id)
    except Exception as exc:
        _discard_group(conn, data_dir, group_id)
        logger.exception("failed to provision storage for group %s", group_id)
        raise ApiError(500, "internal_error", "创建小组存储失败") from exc
    row = find_group(conn, group_id)
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    return group_detail(conn, row, include_invite=True)


def list_groups(conn: sqlite3.Connection, *, user_id: int, role: str) -> dict:
    # Students only receive groups they belong to. Staff see every group.
    include_invite = sees_invite_code(role, is_member=True)
    columns = """
        groups.id, groups.name, groups.invite_code, groups.archived,
        groups.daily_token_limit, groups.created_by, groups.created_at
    """
    if role == "student":
        rows = conn.execute(
            f"""
            SELECT {columns}
            FROM groups
            JOIN memberships ON memberships.group_id = groups.id
            WHERE memberships.user_id = ?
            ORDER BY groups.created_at, groups.id
            """,
            (user_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {columns}
            FROM groups
            ORDER BY groups.created_at, groups.id
            """
        ).fetchall()
    return {"groups": [group_out(row, include_invite=include_invite) for row in rows]}


def group_detail(conn: sqlite3.Connection, group: sqlite3.Row, *, include_invite: bool) -> dict:
    members = conn.execute(
        """
        SELECT users.id AS user_id, users.username, users.display_name, users.role,
               users.github_login, users.disabled, memberships.joined_at
        FROM memberships
        JOIN users ON users.id = memberships.user_id
        WHERE memberships.group_id = ?
        ORDER BY memberships.joined_at, users.id
        """,
        (group["id"],),
    ).fetchall()
    return group_out(
        group,
        include_invite=include_invite,
        members=[member_out(row) for row in members],
    )


def update_group(
    conn: sqlite3.Connection,
    group_id: str,
    *,
    fields_set: set[str],
    name: str | None,
    archived: bool | None,
) -> dict:
    if not fields_set:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    updates: list[tuple[str, object]] = []
    if "name" in fields_set:
        if name is None:
            raise ApiError(422, "invalid_group_name", "小组名称需为 1 到 80 位且不能包含控制字符")
        updates.append(("name", check_group_name(name)))
    if "archived" in fields_set:
        if archived is None:
            raise ApiError(422, "validation_error", "archived 必须是布尔值")
        updates.append(("archived", 1 if archived else 0))
    if not updates:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    assignments = ", ".join(f"{column} = ?" for column, _ in updates)
    values: list[object] = [value for _, value in updates]
    values.append(group_id)
    with transaction(conn):
        conn.execute(f"UPDATE groups SET {assignments} WHERE id = ?", values)
    row = find_group(conn, group_id)
    if row is None:
        raise ApiError(404, "not_found", "小组不存在")
    return group_detail(conn, row, include_invite=True)


def regenerate_invite(conn: sqlite3.Connection, group_id: str) -> dict:
    invite_code = _new_invite_code(conn)
    with transaction(conn):
        conn.execute(
            "UPDATE groups SET invite_code = ? WHERE id = ?",
            (invite_code, group_id),
        )
    return {"invite_code": invite_code}


def join_group(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    user_id: int,
    role: str,
    invite_code: str,
) -> dict:
    if role in STAFF_ROLES:
        raise ApiError(403, "forbidden", "只有学生可以加入小组")
    group = _require_joinable_group(conn, invite_code)
    if has_membership(conn, group["id"], user_id):
        raise ApiError(422, "already_member", "已经是该小组成员")
    joined_at = utc_timestamp(clock)
    try:
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO memberships (group_id, user_id, joined_at)
                VALUES (?, ?, ?)
                """,
                (group["id"], user_id, joined_at),
            )
    except sqlite3.IntegrityError as exc:
        raise ApiError(422, "already_member", "已经是该小组成员") from exc
    row = find_group(conn, group["id"])
    if row is None:
        raise ApiError(404, "not_found", "小组不存在")
    return group_detail(conn, row, include_invite=sees_invite_code(role, is_member=True))


def set_daily_token_limit(
    conn: sqlite3.Connection,
    group_id: str,
    limit: int | None,
) -> dict:
    """Store a per-group cap. ``None`` means the process default applies.

    The returned group uses the same shape as ``PATCH /api/groups/{gid}``.
    ``daily_token_limit`` stays the stored override, not the effective number.
    """
    stored = check_daily_token_limit(limit)
    row = find_group(conn, group_id)
    if row is None:
        raise ApiError(404, "not_found", "小组不存在")
    with transaction(conn):
        conn.execute(
            "UPDATE groups SET daily_token_limit = ? WHERE id = ?",
            (stored, row["id"]),
        )
    updated = find_group(conn, row["id"])
    if updated is None:
        raise ApiError(404, "not_found", "小组不存在")
    return group_detail(conn, updated, include_invite=True)


def delete_group(
    conn: sqlite3.Connection,
    data_dir: Path,
    group_id: str,
) -> tuple[str, list[int]]:
    """Remove the group row, its memberships, its usage rows, and its directory.

    Memberships disappear with the group row (``ON DELETE CASCADE``).
    ``usage_log`` has no foreign key, so those rows are deleted here too;
    otherwise an admin usage query could still name a group that is gone.
    The directory is removed only after the row is gone, so a failed disk
    cleanup cannot leave students able to open the group. Returns the stored
    id and the member user ids that were in the group.
    """
    row = find_group(conn, group_id)
    if row is None:
        raise ApiError(404, "not_found", "小组不存在")
    stored_id = str(row["id"])
    try:
        directory = group_dir(data_dir, conn, stored_id)
    except GroupNotFound as exc:
        raise ApiError(404, "not_found", "小组不存在") from exc
    members = conn.execute(
        "SELECT user_id FROM memberships WHERE group_id = ? ORDER BY user_id",
        (stored_id,),
    ).fetchall()
    member_ids = [int(item["user_id"]) for item in members]
    with transaction(conn):
        conn.execute("DELETE FROM usage_log WHERE group_id = ?", (stored_id,))
        conn.execute("DELETE FROM groups WHERE id = ?", (stored_id,))
    if directory.exists():
        try:
            shutil.rmtree(directory)
        except OSError:
            logger.exception("failed to remove files for group %s", stored_id)
            raise ApiError(500, "internal_error", "删除小组文件失败") from None
    return stored_id, member_ids


def leave_group(conn: sqlite3.Connection, group_id: str, user_id: int) -> None:
    """Drop this membership. Archive the group when no members remain.

    The group row and its files stay. An archived group cannot be joined.
    """
    with transaction(conn):
        row = conn.execute(
            "SELECT 1 FROM memberships WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "该用户不是此小组成员")
        conn.execute(
            "DELETE FROM memberships WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        )
        remaining = conn.execute(
            "SELECT COUNT(*) FROM memberships WHERE group_id = ?",
            (group_id,),
        ).fetchone()
        if remaining is not None and int(remaining[0]) == 0:
            conn.execute(
                "UPDATE groups SET archived = 1 WHERE id = ?",
                (group_id,),
            )


def remove_member(conn: sqlite3.Connection, group_id: str, user_id: int) -> None:
    row = conn.execute(
        "SELECT 1 FROM memberships WHERE group_id = ? AND user_id = ?",
        (group_id, user_id),
    ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "该用户不是此小组成员")
    with transaction(conn):
        conn.execute(
            "DELETE FROM memberships WHERE group_id = ? AND user_id = ?",
            (group_id, user_id),
        )


def find_group(conn: sqlite3.Connection, group_id: str) -> sqlite3.Row | None:
    if GROUP_ID_PATTERN.fullmatch(group_id) is None:
        return None
    return conn.execute(
        f"SELECT {_GROUP_COLUMNS} FROM groups WHERE id = ?",
        (group_id,),
    ).fetchone()


def has_membership(conn: sqlite3.Connection, group_id: str, user_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM memberships WHERE group_id = ? AND user_id = ?",
        (group_id, user_id),
    ).fetchone()
    return row is not None


def _require_joinable_group(conn: sqlite3.Connection, invite_code: str) -> sqlite3.Row:
    code = normalize_invite_code(invite_code)
    if code is None:
        raise ApiError(422, "invalid_invite_code", "邀请码不正确")
    group = conn.execute(
        f"SELECT {_GROUP_COLUMNS} FROM groups WHERE invite_code = ?",
        (code,),
    ).fetchone()
    if group is None:
        raise ApiError(422, "invalid_invite_code", "邀请码不正确")
    if group["archived"]:
        raise ApiError(422, "group_archived", "该小组已归档，无法加入")
    return group


def _new_group_id(conn: sqlite3.Connection) -> str:
    for _ in range(8):
        group_id = "".join(secrets.choice(_GROUP_ID_ALPHABET) for _ in range(16))
        exists = conn.execute("SELECT 1 FROM groups WHERE id = ?", (group_id,)).fetchone()
        if exists is None:
            return group_id
    raise ApiError(500, "internal_error", "服务器内部错误")


def _new_invite_code(conn: sqlite3.Connection) -> str:
    for _ in range(8):
        code = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(_INVITE_LENGTH))
        exists = conn.execute(
            "SELECT 1 FROM groups WHERE invite_code = ?",
            (code,),
        ).fetchone()
        if exists is None:
            return code
    raise ApiError(500, "internal_error", "服务器内部错误")


def _discard_group(conn: sqlite3.Connection, data_dir: Path, group_id: str) -> None:
    try:
        directory = group_dir(data_dir, conn, group_id)
    except GroupNotFound:
        directory = None
    if directory is not None:
        shutil.rmtree(directory, ignore_errors=True)
    with transaction(conn):
        conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
