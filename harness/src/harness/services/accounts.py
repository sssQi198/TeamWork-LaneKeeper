"""Users, passwords, and sessions."""

import secrets
import sqlite3

from harness.auth.passwords import dummy_verify, hash_password, verify_password
from harness.auth.permissions import STAFF_ROLES
from harness.auth.rate_limit import LoginRateLimiter
from harness.auth.sessions import (
    delete_session,
    delete_user_sessions,
    issue_session,
)
from harness.db.connection import transaction
from harness.errors import ApiError
from harness.present import group_out, sees_invite_code, user_out
from harness.services.groups import _require_joinable_group, has_membership
from harness.site_client import (
    SiteRejected,
    SiteUnavailable,
    SiteUnconfigured,
    login_account,
    register_account,
)
from harness.timeutil import Clock, utc_timestamp
from harness.validate import (
    DISPLAY_NAME_MAX,
    EMAIL_MAX,
    USERNAME_MAX,
    check_display_name,
    check_email,
    check_github_login,
    check_password,
    check_role,
    check_username,
)

_USER_WITH_HASH = """
    id, username, password_hash, display_name, role, github_login, disabled, created_at, email
"""


def create_user(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    username: str,
    password: str,
    display_name: str,
    role: str,
    allow_student: bool,
) -> dict:
    username = check_username(username)
    password = check_password(password)
    display_name = check_display_name(display_name)
    role = check_role(role, allow_student=allow_student)
    password_hash = hash_password(password)
    created_at = utc_timestamp(clock)
    try:
        with transaction(conn):
            if _username_taken(conn, username):
                raise ApiError(422, "username_taken", "用户名已被使用")
            conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, display_name, role, github_login, disabled, created_at
                ) VALUES (?, ?, ?, ?, NULL, 0, ?)
                """,
                (username, password_hash, display_name, role, created_at),
            )
            user_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    except sqlite3.IntegrityError as exc:
        raise ApiError(422, "username_taken", "用户名已被使用") from exc
    row = get_user(conn, int(user_id))
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    return user_out(row)


def login(
    conn: sqlite3.Connection,
    clock: Clock,
    limiter: LoginRateLimiter,
    *,
    username: str,
    password: str,
    ip: str,
) -> dict:
    if limiter.is_blocked(username, ip):
        raise ApiError(429, "rate_limited", "登录失败次数过多，请稍后再试")
    normalized = username.strip().lower()
    row = conn.execute(
        f"SELECT {_USER_WITH_HASH} FROM users WHERE username = ?",
        (normalized,),
    ).fetchone()
    if row is None:
        dummy_verify(password)
        limiter.record_failure(username, ip)
        raise ApiError(401, "invalid_credentials", "用户名或口令不正确")
    if not verify_password(password, row["password_hash"]):
        limiter.record_failure(username, ip)
        raise ApiError(401, "invalid_credentials", "用户名或口令不正确")
    if row["disabled"]:
        raise ApiError(401, "account_disabled", "账号已被禁用")
    with transaction(conn):
        token, expires_at = issue_session(conn, row["id"], clock)
    limiter.clear(username, ip)
    return {"token": token, "expires_at": expires_at, "user": user_out(row)}


def login_with_email(
    conn: sqlite3.Connection,
    clock: Clock,
    limiter: LoginRateLimiter,
    *,
    origin: str,
    email: str,
    password: str,
    ip: str,
) -> dict:
    """Ask the website, then issue a harness bearer token.

    The website password is not stored. A later email login asks again.
    """
    normalized = _normalize_login_email(email)
    if not origin:
        raise ApiError(503, "site_unconfigured", "还没有接上网站账号")
    if limiter.is_blocked(normalized, ip):
        raise ApiError(429, "rate_limited", "登录失败次数过多，请稍后再试")
    try:
        profile = login_account(origin, normalized, password)
    except SiteRejected:
        limiter.record_failure(normalized, ip)
        raise ApiError(401, "invalid_credentials", "邮箱或口令不正确") from None
    except SiteUnconfigured:
        raise ApiError(503, "site_unconfigured", "还没有接上网站账号") from None
    except SiteUnavailable:
        raise ApiError(503, "site_unavailable", "网站账号暂时连不上") from None
    user_id, token, expires_at = _provision_site_user(
        conn,
        clock,
        email=normalized,
        site_name=profile.name,
        group=None,
    )
    limiter.clear(normalized, ip)
    row = get_user(conn, user_id)
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    return {"token": token, "expires_at": expires_at, "user": user_out(row)}


def register_with_site(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    origin: str,
    email: str,
    password: str,
    display_name: str,
    invite_code: str | None,
) -> dict:
    """Create a website account, then a local student, and issue a bearer token.

    HTTP 409 means the email is already registered there. The same password
    must then log in before a local student is created. A rejected password
    does not create a local user.
    """
    password = check_password(password)
    display_name = check_display_name(display_name)
    normalized = check_email(email)
    group = None
    if invite_code:
        group = _require_joinable_group(conn, invite_code)
    if not origin:
        raise ApiError(503, "site_unconfigured", "还没有接上网站账号")
    try:
        created = register_account(
            origin,
            name=display_name,
            email=normalized,
            password=password,
        )
        if created is None:
            created = login_account(origin, normalized, password)
    except SiteRejected:
        raise ApiError(401, "invalid_credentials", "邮箱或口令不正确") from None
    except SiteUnconfigured:
        raise ApiError(503, "site_unconfigured", "还没有接上网站账号") from None
    except SiteUnavailable:
        raise ApiError(503, "site_unavailable", "网站账号暂时连不上") from None
    user_id, token, expires_at = _provision_site_user(
        conn,
        clock,
        email=normalized,
        site_name=created.name,
        group=group,
    )
    row = get_user(conn, user_id)
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    payload = {"token": token, "expires_at": expires_at, "user": user_out(row)}
    if group is not None:
        payload["group"] = group_out(group, include_invite=False)
    return payload


def username_from_email(email: str) -> str:
    """Build a local username from the text before ``@``.

    Lowercase it, turn every other character into ``_``, and keep at most 24
    characters. Shorter than 3 characters becomes ``user``.
    """
    local = email.split("@", 1)[0].lower()
    cleaned: list[str] = []
    for char in local:
        if ("a" <= char <= "z") or ("0" <= char <= "9") or char == "_":
            cleaned.append(char)
        else:
            cleaned.append("_")
    base = "".join(cleaned)[:24]
    if len(base) < 3:
        return "user"
    return base


def username_with_suffix(base: str, number: int) -> str:
    """Append ``_2``, ``_3``, ... without exceeding 32 characters."""
    suffix = f"_{number}"
    if len(suffix) >= USERNAME_MAX:
        raise ApiError(422, "username_taken", "用户名已被使用")
    room = USERNAME_MAX - len(suffix)
    stem = base[:room]
    if len(stem) < 1:
        raise ApiError(422, "username_taken", "用户名已被使用")
    return stem + suffix


def logout(conn: sqlite3.Connection, token_hash: str) -> None:
    with transaction(conn):
        delete_session(conn, token_hash)


def get_user(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {_USER_WITH_HASH} FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()


def list_users(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, username, display_name, role, github_login, disabled, created_at, email
        FROM users
        ORDER BY id
        """
    ).fetchall()
    return [user_out(row) for row in rows]


def profile(conn: sqlite3.Connection, user_id: int, role: str) -> dict:
    row = get_user(conn, user_id)
    if row is None:
        raise ApiError(401, "unauthorized", "未登录或登录已失效")
    include_invite = sees_invite_code(role, is_member=True)
    groups = conn.execute(
        """
        SELECT groups.id, groups.name, groups.invite_code, groups.archived,
               groups.daily_token_limit, groups.created_by, groups.created_at,
               memberships.joined_at
        FROM memberships
        JOIN groups ON groups.id = memberships.group_id
        WHERE memberships.user_id = ?
        ORDER BY groups.created_at, groups.id
        """,
        (user_id,),
    ).fetchall()
    return {
        "user": user_out(row),
        "groups": [
            group_out(item, include_invite=include_invite, joined_at=item["joined_at"])
            for item in groups
        ],
    }


def update_self(
    conn: sqlite3.Connection,
    user: sqlite3.Row,
    *,
    token_hash: str,
    fields_set: set[str],
    display_name: str | None,
    github_login: str | None,
    password: str | None,
    current_password: str | None,
) -> dict:
    if not fields_set:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    updates: list[tuple[str, object]] = []
    if "display_name" in fields_set:
        if display_name is None:
            raise ApiError(422, "invalid_display_name", "显示名需为 1 到 64 位且不能包含控制字符")
        updates.append(("display_name", check_display_name(display_name)))
    if "github_login" in fields_set:
        updates.append(("github_login", check_github_login(github_login)))
    new_hash: str | None = None
    if "password" in fields_set:
        if "current_password" not in fields_set or not current_password:
            raise ApiError(422, "current_password_required", "修改口令需要提供当前口令")
        if not verify_password(current_password, user["password_hash"]):
            raise ApiError(422, "invalid_current_password", "当前口令不正确")
        if password is None:
            raise ApiError(422, "password_too_short", "口令至少需要 8 位")
        new_hash = hash_password(check_password(password))
        updates.append(("password_hash", new_hash))
    if not updates:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    assignments = ", ".join(f"{column} = ?" for column, _ in updates)
    values = [value for _, value in updates]
    values.append(user["id"])
    with transaction(conn):
        conn.execute(f"UPDATE users SET {assignments} WHERE id = ?", values)
        if new_hash is not None:
            delete_user_sessions(conn, user["id"], keep=token_hash)
    refreshed = get_user(conn, user["id"])
    if refreshed is None:
        raise ApiError(401, "unauthorized", "未登录或登录已失效")
    return user_out(refreshed)


def update_user_admin(
    conn: sqlite3.Connection,
    *,
    actor_id: int,
    user_id: int,
    fields_set: set[str],
    disabled: bool | None,
    role: str | None,
    password: str | None,
    display_name: str | None,
) -> dict:
    if not fields_set:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    target = get_user(conn, user_id)
    if target is None:
        raise ApiError(404, "not_found", "用户不存在")
    if actor_id == user_id and "disabled" in fields_set and disabled:
        raise ApiError(422, "cannot_disable_self", "不能禁用自己的账号")
    if actor_id == user_id and "role" in fields_set and role != target["role"]:
        raise ApiError(422, "cannot_change_own_role", "不能修改自己的角色")
    updates: list[tuple[str, object]] = []
    if "display_name" in fields_set:
        if display_name is None:
            raise ApiError(422, "invalid_display_name", "显示名需为 1 到 64 位且不能包含控制字符")
        updates.append(("display_name", check_display_name(display_name)))
    if "role" in fields_set:
        if role is None:
            raise ApiError(422, "invalid_role", "角色必须是 admin、teacher、ta 或 student 之一")
        updates.append(("role", check_role(role, allow_student=True)))
    if "disabled" in fields_set:
        if disabled is None:
            raise ApiError(422, "validation_error", "disabled 必须是布尔值")
        updates.append(("disabled", 1 if disabled else 0))
    password_changed = False
    if "password" in fields_set:
        if password is None:
            raise ApiError(422, "password_too_short", "口令至少需要 8 位")
        updates.append(("password_hash", hash_password(check_password(password))))
        password_changed = True
    if not updates:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    next_role = role if "role" in fields_set and role is not None else target["role"]
    if "disabled" not in fields_set or disabled is None:
        next_disabled = target["disabled"]
    else:
        next_disabled = 1 if disabled else 0
    if next_role != "admin" or next_disabled:
        if target["role"] == "admin" and not target["disabled"]:
            others = conn.execute(
                """
                SELECT COUNT(*) AS n FROM users
                WHERE role = 'admin' AND disabled = 0 AND id != ?
                """,
                (user_id,),
            ).fetchone()
            if int(others["n"]) == 0:
                raise ApiError(422, "last_admin", "必须保留至少一个可用的管理员")
    assignments = ", ".join(f"{column} = ?" for column, _ in updates)
    values = [value for _, value in updates]
    values.append(user_id)
    with transaction(conn):
        conn.execute(f"UPDATE users SET {assignments} WHERE id = ?", values)
        if target["role"] == "student" and next_role in STAFF_ROLES:
            conn.execute("DELETE FROM memberships WHERE user_id = ?", (user_id,))
        # A disabled account is rejected on every request while its session
        # rows remain, so the client can be told the account is disabled.
        # Re-enabling or changing the password drops those sessions.
        if password_changed or ("disabled" in fields_set and disabled is False):
            delete_user_sessions(conn, user_id)
    refreshed = get_user(conn, user_id)
    if refreshed is None:
        raise ApiError(404, "not_found", "用户不存在")
    return user_out(refreshed)


def _username_taken(conn: sqlite3.Connection, username: str) -> bool:
    row = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
    return row is not None


def _normalize_login_email(raw: str) -> str:
    email = raw.strip().lower()
    if not email:
        raise ApiError(422, "validation_error", "需要提供用户名或邮箱")
    if "\x00" in email or len(email) > EMAIL_MAX:
        raise ApiError(422, "validation_error", "邮箱格式不对")
    return email


def display_name_from_site(site_name: str, email: str) -> str:
    """Use the website name. An empty name falls back to the email."""
    candidates: list[str] = []
    stripped = site_name.strip()
    if stripped:
        candidates.append(stripped)
    if email:
        candidates.append(email)
        if len(email) > DISPLAY_NAME_MAX:
            candidates.append(email[:DISPLAY_NAME_MAX])
    candidates.append("学生")
    for candidate in candidates:
        try:
            return check_display_name(candidate)
        except ApiError:
            continue
    raise ApiError(422, "invalid_display_name", "显示名需为 1 到 64 位且不能包含控制字符")


def _unusable_password_hash() -> str:
    """Hash a random password so the website password is not stored."""
    return hash_password(secrets.token_urlsafe(32))


def _user_by_email(conn: sqlite3.Connection, email: str) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {_USER_WITH_HASH} FROM users WHERE email = ?",
        (email,),
    ).fetchone()


def _allocate_username(conn: sqlite3.Connection, email: str) -> str:
    base = username_from_email(email)
    candidate = base
    number = 2
    while _username_taken(conn, candidate):
        if number > 1_000_000:
            raise ApiError(422, "username_taken", "用户名已被使用")
        candidate = username_with_suffix(base, number)
        number += 1
    return check_username(candidate)


def _provision_site_user(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    email: str,
    site_name: str,
    group: sqlite3.Row | None,
) -> tuple[int, str, str]:
    """Find or create the local student and issue a bearer session.

    The website password and its free-text role are not parameters, so neither
    can be stored as the local password or as admin, teacher, or ta.
    """
    display_name = display_name_from_site(site_name, email)
    for _attempt in range(5):
        try:
            with transaction(conn):
                user_id = _insert_or_reuse_site_user(
                    conn,
                    clock,
                    email=email,
                    display_name=display_name,
                    group=group,
                )
                token, expires_at = issue_session(conn, user_id, clock)
            return user_id, token, expires_at
        except ApiError:
            raise
        except sqlite3.IntegrityError:
            continue
    raise ApiError(422, "username_taken", "用户名已被使用")


def _insert_or_reuse_site_user(
    conn: sqlite3.Connection,
    clock: Clock,
    *,
    email: str,
    display_name: str,
    group: sqlite3.Row | None,
) -> int:
    existing = _user_by_email(conn, email)
    if existing is not None:
        if existing["disabled"]:
            raise ApiError(401, "account_disabled", "账号已被禁用")
        user_id = int(existing["id"])
    else:
        created_at = utc_timestamp(clock)
        conn.execute(
            """
            INSERT INTO users (
                username, password_hash, display_name, role,
                github_login, disabled, created_at, email
            ) VALUES (?, ?, ?, 'student', NULL, 0, ?, ?)
            """,
            (
                _allocate_username(conn, email),
                _unusable_password_hash(),
                display_name,
                created_at,
                email,
            ),
        )
        user_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    if group is not None and not has_membership(conn, str(group["id"]), user_id):
        conn.execute(
            """
            INSERT INTO memberships (group_id, user_id, joined_at)
            VALUES (?, ?, ?)
            """,
            (group["id"], user_id, utc_timestamp(clock)),
        )
    return user_id
