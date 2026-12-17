"""Group GitHub configuration, polled events, and task links.

HTTP routes and the assistant tool call the read functions. The scheduler
calls ``poll_if_due`` from its existing tick. ``poll_group`` runs one poll
immediately; tests use it with a fake transport.

The group token is selected into memory only while saving it or while building
the client. Reads select ``token_set`` and never the token column. Stored
titles are scrubbed with the tokens that the client was given.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import UTC, datetime

from harness.config import Settings
from harness.db.common import open_common
from harness.db.connection import transaction
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.github.client import (
    GithubClient,
    GithubHttpError,
    GithubTransport,
    UrllibTransport,
    repo_resource_url,
    resolve_access_token,
    split_repo,
)
from harness.github.parse import (
    GithubParseError,
    ParsedEvent,
    header_value,
    parse_events,
    rate_limit,
    task_refs,
)
from harness.present import github_event_out, task_out
from harness.timeutil import Clock, as_utc, format_utc, parse_api_datetime, utc_timestamp

logger = logging.getLogger(__name__)

RATE_LIMIT_FLOOR = 5
OVERVIEW_EVENTS = 5
OVERVIEW_TITLE = 120

NO_TOKEN_MESSAGE = "未配置 GitHub 令牌，已跳过查询"
RATE_MESSAGE = "GitHub 查询次数接近上限，本次已跳过，稍后会再试"
RATE_PARTIAL_MESSAGE = "已保存本次结果。GitHub 查询次数接近上限，剩余查询已跳过，稍后会再试"
OK_MESSAGE = "已更新"
NOT_MODIFIED_MESSAGE = "没有新的动态"
ERROR_MESSAGE = "GitHub 查询没有完成，请稍后再试"
UNAUTHORIZED_MESSAGE = "GitHub 令牌无效，已跳过查询"
FORBIDDEN_MESSAGE = "仓库不存在或当前令牌无权访问"
INVALID_REPO_MESSAGE = "仓库名必须是 owner/name，例如 octocat/Hello-World"

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,255}$")
_EVENT_LIMIT = 100
_TASK_COLUMNS = """
    id, title, description, status, assignee_id, due_at,
    created_by_kind, created_by_user_id, created_at, updated_at, completed_at
"""
_RESOURCES = (
    ("commits", "commit", "etag_commits"),
    ("pulls", "pull", "etag_pulls"),
    ("issues", "issue", "etag_issues"),
)
_OBSERVE_SQL = {
    "commits": """
        UPDATE github_config
        SET etag_commits = ?, rate_remaining = ?, rate_reset_at = ?
        WHERE id = 1
    """,
    "pulls": """
        UPDATE github_config
        SET etag_pulls = ?, rate_remaining = ?, rate_reset_at = ?
        WHERE id = 1
    """,
    "issues": """
        UPDATE github_config
        SET etag_issues = ?, rate_remaining = ?, rate_reset_at = ?
        WHERE id = 1
    """,
}
_EMPTY_CONFIG = {
    "repo": None,
    "token_set": False,
    "last_polled_at": None,
    "status": None,
    "status_message": None,
}


def get_config(group_db: sqlite3.Connection) -> dict:
    """Public configuration. The token column is not selected."""
    row = group_db.execute(
        """
        SELECT repo,
               (token IS NOT NULL AND length(token) > 0) AS token_set,
               last_polled_at, status, status_message
        FROM github_config
        WHERE id = 1
        """
    ).fetchone()
    if row is None:
        return dict(_EMPTY_CONFIG)
    return {
        "repo": row["repo"],
        "token_set": bool(row["token_set"]),
        "last_polled_at": row["last_polled_at"],
        "status": row["status"],
        "status_message": row["status_message"],
    }


def save_config(
    group_db: sqlite3.Connection,
    clock: Clock,
    settings: Settings,
    *,
    repo: str | None,
    token: str | None,
    clear_token: bool,
) -> dict:
    """Create or update the single config row. Returns the public shape.

    Changing the repository deletes stored events and conditional-request
    state. Those events belonged to the previous repository. Task activity
    already written is left in place.
    """
    if clear_token and token is not None:
        raise ApiError(422, "invalid_github_token", "不能同时设置和清除令牌")
    if repo is None and token is None and not clear_token:
        raise ApiError(422, "invalid_github_config", "请提供仓库名或令牌")
    new_repo = _checked_repo(repo)
    new_token = _checked_token(token)
    if repo is None and token is None and clear_token:
        existing = group_db.execute("SELECT 1 FROM github_config WHERE id = 1").fetchone()
        if existing is None:
            return get_config(group_db)
    now = utc_timestamp(clock)
    with transaction(group_db):
        row = group_db.execute("SELECT repo, token FROM github_config WHERE id = 1").fetchone()
        current_repo = None if row is None or row["repo"] is None else str(row["repo"])
        current_token = None if row is None or row["token"] is None else str(row["token"])
        repo_value = current_repo if new_repo is None else new_repo
        if clear_token:
            token_value = None
        elif new_token is None:
            token_value = current_token
        else:
            token_value = new_token
        status, message = _status_for_save(repo_value, token_value, settings)
        repo_changed = row is not None and current_repo != repo_value
        token_changed = (current_token or None) != (token_value or None)
        if row is None:
            group_db.execute(
                """
                INSERT INTO github_config (
                    id, repo, token, status, status_message, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?)
                """,
                (repo_value, token_value, status, message, now),
            )
        elif repo_changed:
            group_db.execute("DELETE FROM github_events")
            group_db.execute(
                """
                UPDATE github_config
                SET repo = ?, token = ?, status = ?, status_message = ?,
                    etag_commits = NULL, etag_pulls = NULL, etag_issues = NULL,
                    rate_remaining = NULL, rate_reset_at = NULL,
                    last_polled_at = NULL, updated_at = ?
                WHERE id = 1
                """,
                (repo_value, token_value, status, message, now),
            )
        elif token_changed:
            group_db.execute(
                """
                UPDATE github_config
                SET token = ?, status = ?, status_message = ?,
                    rate_remaining = NULL, rate_reset_at = NULL, updated_at = ?
                WHERE id = 1
                """,
                (token_value, status, message, now),
            )
        else:
            group_db.execute(
                """
                UPDATE github_config
                SET status = ?, status_message = ?, updated_at = ?
                WHERE id = 1
                """,
                (status, message, now),
            )
    return get_config(group_db)


def list_events(group_db: sqlite3.Connection, *, limit: int) -> dict:
    """Newest events first. No token column exists on this table."""
    rows = group_db.execute(
        """
        SELECT id, kind, external_id, title, url, author,
               occurred_at, task_id, created_at
        FROM github_events
        ORDER BY occurred_at DESC, id DESC
        LIMIT ?
        """,
        (_cap_limit(limit, _EVENT_LIMIT),),
    ).fetchall()
    return {"events": [github_event_out(row) for row in rows]}


def overview_github(group_db: sqlite3.Connection) -> dict:
    """Short summary for the staff overview. Titles are clipped. No token."""
    row = group_db.execute("SELECT repo FROM github_config WHERE id = 1").fetchone()
    repo = None if row is None or row["repo"] is None else str(row["repo"])
    rows = group_db.execute(
        """
        SELECT kind, title, occurred_at, task_id
        FROM github_events
        ORDER BY occurred_at DESC, id DESC
        LIMIT ?
        """,
        (OVERVIEW_EVENTS,),
    ).fetchall()
    recent: list[dict] = []
    for item in rows:
        task_id = item["task_id"]
        recent.append(
            {
                "kind": item["kind"],
                "title": _clip(str(item["title"]), OVERVIEW_TITLE),
                "occurred_at": item["occurred_at"],
                "task_id": None if task_id is None else int(task_id),
            }
        )
    latest = None if not recent else recent[0]["occurred_at"]
    return {"repo": repo, "latest_event_at": latest, "recent_events": recent}


def poll_if_due(
    settings: Settings,
    clock: Clock,
    group_id: str,
    transport: GithubTransport | None = None,
) -> list[dict]:
    """Poll when this group's staggered minute has arrived.

    Returns task payloads that gained a ``github_linked`` activity row, so
    the scheduler can publish ``task.updated`` after the database is closed.
    """
    now = clock()
    interval = _interval(settings)
    if not _slot_matches(group_id, now, interval):
        return []
    return _open_and_poll(settings, clock, group_id, transport, respect_slot=True)


def poll_group(
    settings: Settings,
    clock: Clock,
    group_id: str,
    transport: GithubTransport | None = None,
) -> list[dict]:
    """Poll now, ignoring the stagger slot. Tests and a manual run use this."""
    return _open_and_poll(settings, clock, group_id, transport, respect_slot=False)


def _open_and_poll(
    settings: Settings,
    clock: Clock,
    group_id: str,
    transport: GithubTransport | None,
    *,
    respect_slot: bool,
) -> list[dict]:
    common = open_common(settings.data_dir)
    try:
        try:
            group_db = open_group_db(settings.data_dir, common, group_id)
        except GroupNotFound:
            return []
        try:
            return _poll_db(
                settings,
                clock,
                group_db,
                group_id,
                transport,
                respect_slot=respect_slot,
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _poll_db(
    settings: Settings,
    clock: Clock,
    group_db: sqlite3.Connection,
    group_id: str,
    transport: GithubTransport | None,
    *,
    respect_slot: bool,
) -> list[dict]:
    now = utc_timestamp(clock)
    moment = clock()
    row = _config_row(group_db)
    if row is None or row["repo"] is None:
        return []
    if respect_slot and _same_slot(row["last_polled_at"], moment, _interval(settings)):
        return []
    parsed = split_repo(str(row["repo"]))
    if parsed is None:
        _set_status(group_db, now, "error", INVALID_REPO_MESSAGE)
        return []
    if _rate_blocked(row["rate_remaining"], row["rate_reset_at"], moment):
        _set_status(group_db, now, "rate_limited", RATE_MESSAGE)
        return []
    chosen, secrets = resolve_access_token(settings, _read_token(group_db))
    if not chosen:
        _set_status(group_db, now, "no_token", NO_TOKEN_MESSAGE)
        return []
    client = GithubClient(chosen, transport or UrllibTransport())
    owner, name = parsed
    linked: list[int] = []
    inserted_any = False
    saw_response = False
    rate_stopped = False
    error_message: str | None = None
    for resource, kind, etag_column in _RESOURCES:
        etag = row[etag_column]
        etag_text = None if etag is None else str(etag)
        try:
            response = client.get(repo_resource_url(owner, name, resource), etag_text)
        except GithubHttpError:
            error_message = ERROR_MESSAGE
            break
        saw_response = True
        remaining, reset_epoch = rate_limit(response.headers)
        reset_at = _reset_text(reset_epoch)
        near = remaining is not None and remaining <= RATE_LIMIT_FLOOR
        if response.status_code == 304:
            fresh_etag = header_value(response.headers, "etag") or etag_text
            _observe(group_db, resource, fresh_etag, remaining, reset_at, [], now, secrets)
            if near:
                rate_stopped = True
                break
            continue
        if response.status_code == 200:
            try:
                events = parse_events(kind, response.body, now)
            except GithubParseError:
                _save_rate(group_db, remaining, reset_at)
                error_message = ERROR_MESSAGE
                break
            fresh_etag = header_value(response.headers, "etag") or etag_text
            new_ids = _observe(
                group_db,
                resource,
                fresh_etag,
                remaining,
                reset_at,
                events,
                now,
                secrets,
            )
            linked.extend(new_ids)
            inserted_any = inserted_any or bool(new_ids)
            if near:
                rate_stopped = True
                break
            continue
        _save_rate(group_db, remaining, reset_at)
        if response.status_code == 429 or (response.status_code == 403 and near):
            rate_stopped = True
            break
        if response.status_code == 401:
            error_message = UNAUTHORIZED_MESSAGE
            break
        if response.status_code in (403, 404):
            error_message = FORBIDDEN_MESSAGE
            break
        error_message = ERROR_MESSAGE
        break
    status, message = _outcome(inserted_any, saw_response, rate_stopped, error_message)
    _set_status(group_db, now, status, message)
    if status == "error":
        logger.warning("github poll failed for group %s", group_id)
    return _tasks_for(group_db, linked)


def _outcome(
    inserted_any: bool,
    saw_response: bool,
    rate_stopped: bool,
    error_message: str | None,
) -> tuple[str, str]:
    if error_message is not None:
        return "error", error_message
    if rate_stopped and inserted_any:
        return "rate_limited", RATE_PARTIAL_MESSAGE
    if rate_stopped:
        return "rate_limited", RATE_MESSAGE
    if inserted_any:
        return "ok", OK_MESSAGE
    if saw_response:
        return "not_modified", NOT_MODIFIED_MESSAGE
    return "error", ERROR_MESSAGE


def _observe(
    group_db: sqlite3.Connection,
    resource: str,
    etag: str | None,
    remaining: int | None,
    reset_at: str | None,
    events: list[ParsedEvent],
    now: str,
    secrets: tuple[str, ...],
) -> list[int]:
    linked: list[int] = []
    statement = _OBSERVE_SQL[resource]
    with transaction(group_db):
        for event in events:
            linked.extend(_store_event(group_db, event, now, secrets))
        group_db.execute(statement, (etag, remaining, reset_at))
    return linked


def _store_event(
    group_db: sqlite3.Connection,
    event: ParsedEvent,
    now: str,
    secrets: tuple[str, ...],
) -> list[int]:
    """Insert one new event and link tasks. Duplicates insert nothing."""
    existing = _existing_tasks(group_db, task_refs(event.link_text))
    task_id = existing[0] if existing else None
    title = _stored_title(event.title, secrets)
    url = _redact(event.url, secrets)
    author = _redact(event.author, secrets)
    before = group_db.total_changes
    group_db.execute(
        """
        INSERT OR IGNORE INTO github_events (
            kind, external_id, title, url, author, occurred_at, task_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event.kind,
            event.external_id,
            title,
            url,
            author,
            event.occurred_at,
            task_id,
            now,
        ),
    )
    if group_db.total_changes == before:
        return []
    for linked_id in existing:
        _insert_activity(group_db, linked_id, event.kind, event.external_id, title, url, now)
    return existing


def _insert_activity(
    group_db: sqlite3.Connection,
    task_id: int,
    kind: str,
    external_id: str,
    title: str,
    url: str | None,
    now: str,
) -> None:
    detail = {
        "external_id": external_id,
        "kind": kind,
        "title": title,
        "url": url,
    }
    group_db.execute(
        """
        INSERT INTO task_activity (
            task_id, actor_kind, actor_user_id, action, detail, created_at
        ) VALUES (?, 'system', NULL, 'github_linked', ?, ?)
        """,
        (
            task_id,
            json.dumps(detail, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            now,
        ),
    )


def _existing_tasks(group_db: sqlite3.Connection, task_ids: list[int]) -> list[int]:
    if not task_ids:
        return []
    placeholders = ",".join("?" * len(task_ids))
    rows = group_db.execute(
        f"SELECT id FROM tasks WHERE id IN ({placeholders})",
        task_ids,
    ).fetchall()
    found = {int(row["id"]) for row in rows}
    return [task_id for task_id in task_ids if task_id in found]


def _tasks_for(group_db: sqlite3.Connection, task_ids: list[int]) -> list[dict]:
    unique = list(dict.fromkeys(task_ids))
    if not unique:
        return []
    placeholders = ",".join("?" * len(unique))
    rows = group_db.execute(
        f"""
        SELECT {_TASK_COLUMNS}
        FROM tasks
        WHERE id IN ({placeholders})
        ORDER BY id
        """,
        unique,
    ).fetchall()
    return [task_out(row) for row in rows]


def _config_row(group_db: sqlite3.Connection) -> sqlite3.Row | None:
    return group_db.execute(
        """
        SELECT repo, etag_commits, etag_pulls, etag_issues,
               rate_remaining, rate_reset_at, last_polled_at
        FROM github_config
        WHERE id = 1
        """
    ).fetchone()


def _read_token(group_db: sqlite3.Connection) -> str | None:
    row = group_db.execute("SELECT token FROM github_config WHERE id = 1").fetchone()
    if row is None or row["token"] is None:
        return None
    text = str(row["token"])
    return text or None


def _save_rate(
    group_db: sqlite3.Connection,
    remaining: int | None,
    reset_at: str | None,
) -> None:
    with transaction(group_db):
        group_db.execute(
            """
            UPDATE github_config
            SET rate_remaining = ?, rate_reset_at = ?
            WHERE id = 1
            """,
            (remaining, reset_at),
        )


def _set_status(group_db: sqlite3.Connection, now: str, status: str, message: str) -> None:
    with transaction(group_db):
        group_db.execute(
            """
            UPDATE github_config
            SET status = ?, status_message = ?, last_polled_at = ?, updated_at = ?
            WHERE id = 1
            """,
            (status, message, now, now),
        )


def _checked_repo(repo: str | None) -> str | None:
    if repo is None:
        return None
    parsed = split_repo(repo)
    if parsed is None:
        raise ApiError(422, "invalid_repo", INVALID_REPO_MESSAGE)
    return f"{parsed[0]}/{parsed[1]}"


def _checked_token(token: str | None) -> str | None:
    if token is None:
        return None
    if not isinstance(token, str) or token != token.strip() or _TOKEN_RE.fullmatch(token) is None:
        raise ApiError(422, "invalid_github_token", "GitHub 令牌不正确")
    return token


def _status_for_save(
    repo: str | None,
    token: str | None,
    settings: Settings,
) -> tuple[str | None, str | None]:
    if not repo:
        return None, None
    if token or settings.github_configured:
        return None, None
    return "no_token", NO_TOKEN_MESSAGE


def _slot_matches(group_id: str, now: datetime, interval: int) -> bool:
    # Lazy import: ``harness.scheduler`` loads this module from its tick, so a
    # module-level import of ``stagger_offset`` would cycle.
    from harness.scheduler.timing import stagger_offset

    minute = int(as_utc(now).timestamp() // 60)
    return minute % interval == stagger_offset(group_id, interval)


def _same_slot(last_polled_at: object, now: datetime, interval: int) -> bool:
    if not isinstance(last_polled_at, str) or not last_polled_at:
        return False
    try:
        last = parse_api_datetime(last_polled_at)
    except ValueError:
        return False
    last_bucket = int(last.timestamp() // 60) // interval
    now_bucket = int(as_utc(now).timestamp() // 60) // interval
    return last_bucket == now_bucket


def _rate_blocked(remaining: object, reset_at: object, now: datetime) -> bool:
    if remaining is None:
        return False
    try:
        left = int(remaining)
    except (TypeError, ValueError):
        return False
    if left > RATE_LIMIT_FLOOR:
        return False
    if not isinstance(reset_at, str) or not reset_at:
        return True
    try:
        reset = parse_api_datetime(reset_at)
    except ValueError:
        return True
    return as_utc(now) < reset


def _reset_text(epoch: int | None) -> str | None:
    if epoch is None or epoch <= 0:
        return None
    try:
        return format_utc(datetime.fromtimestamp(epoch, UTC))
    except (OverflowError, OSError, ValueError):
        return None


def _interval(settings: Settings) -> int:
    value = settings.github_poll_interval_minutes
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 15
    return value


def _cap_limit(limit: int, ceiling: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return 1
    if limit > ceiling:
        return ceiling
    return limit


def _stored_title(title: str, secrets: tuple[str, ...]) -> str:
    text = _redact(title, secrets) or "(无标题)"
    return _clip(text, 240)


def _redact(text: str | None, secrets: tuple[str, ...]) -> str | None:
    if text is None:
        return None
    cleaned = text
    for secret in secrets:
        if len(secret) >= 8:
            cleaned = cleaned.replace(secret, "**********")
    return cleaned


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"
