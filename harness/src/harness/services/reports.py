"""Read and write one group's reports, reminder rows, and proactive-speech log.

Callers own the connections. This module does not call a model and does not
publish events. Weekly uniqueness is one row per exact period. A member can
still request minutes or a progress summary for a range that already has one.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from harness.db.connection import transaction
from harness.errors import ApiError
from harness.present import report_out

_REPORT_COLUMNS = """
    id, kind, period_start, period_end, content,
    created_by_kind, created_by_user_id, created_at
"""
_KINDS = frozenset({"weekly", "minutes", "progress"})
_ACTORS = frozenset({"user", "assistant", "system"})
_LIST_LIMIT = 200
_CONTENT_MAX = 12_000
_MESSAGE_CHARS = 500
_DETAIL_CHARS = 300
_REPORT_CHARS = 800
_MAX_ACTIVITIES = 80
_MAX_OPEN_TASKS = 30
_MAX_EXISTING_REPORTS = 20
_MAX_GITHUB_EVENTS = 40


@dataclass(frozen=True)
class SourceMessage:
    message_id: int
    created_at: str
    speaker: str
    content: str


@dataclass(frozen=True)
class SourceActivity:
    activity_id: int
    task_id: int
    action: str
    detail: str
    created_at: str


@dataclass(frozen=True)
class SourceReport:
    report_id: int
    kind: str
    period_start: str
    period_end: str
    content: str
    created_at: str


@dataclass(frozen=True)
class OpenTaskLine:
    task_id: int
    title: str
    status: str
    assignee_id: int | None
    due_at: str | None


@dataclass(frozen=True)
class SourceGithub:
    kind: str
    title: str
    occurred_at: str
    task_id: int | None


@dataclass(frozen=True)
class ReportSources:
    """Material for one report. Chat text is data, copied and clipped."""

    group_name: str
    messages: list[SourceMessage]
    messages_truncated: bool
    activities: list[SourceActivity]
    open_tasks: list[OpenTaskLine]
    reports: list[SourceReport]
    github_repo: str | None
    github_events: list[SourceGithub]


def list_reports(group_db: sqlite3.Connection) -> dict:
    """Return ``{"reports": [...]}``, newest id first, at most 200."""
    rows = group_db.execute(
        f"""
        SELECT {_REPORT_COLUMNS}
        FROM reports
        ORDER BY id DESC
        LIMIT ?
        """,
        (_LIST_LIMIT,),
    ).fetchall()
    return {"reports": [report_out(row) for row in rows]}


def get_report(group_db: sqlite3.Connection, report_id: int) -> dict:
    """Return one report, or 404 when this group has no such id."""
    if isinstance(report_id, bool) or not isinstance(report_id, int) or report_id < 1:
        raise ApiError(404, "not_found", "报告不存在")
    row = group_db.execute(
        f"SELECT {_REPORT_COLUMNS} FROM reports WHERE id = ?",
        (report_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "报告不存在")
    return report_out(row)


def weekly_exists(group_db: sqlite3.Connection, period_start: str, period_end: str) -> bool:
    row = group_db.execute(
        """
        SELECT 1 FROM reports
        WHERE kind = 'weekly' AND period_start = ? AND period_end = ?
        LIMIT 1
        """,
        (period_start, period_end),
    ).fetchone()
    return row is not None


def insert_report(
    group_db: sqlite3.Connection,
    *,
    kind: str,
    period_start: str,
    period_end: str,
    content: str,
    created_by_kind: str,
    created_by_user_id: int | None,
    created_at: str,
) -> dict:
    """Insert one report and return its JSON shape. The write has committed."""
    if kind not in _KINDS:
        raise ApiError(422, "invalid_report_kind", "报告类型必须是 weekly、minutes 或 progress")
    if created_by_kind not in _ACTORS:
        raise ValueError("report actor is invalid")
    if created_by_kind == "user":
        if created_by_user_id is None:
            raise ValueError("a user report needs a user id")
    elif created_by_user_id is not None:
        raise ValueError("only a user report stores a user id")
    text = content.strip()
    if not text:
        raise ApiError(422, "report_failed", "报告这次没有生成，请稍后再试。")
    if len(text) > _CONTENT_MAX:
        text = text[: _CONTENT_MAX - 1] + "…"
    with transaction(group_db):
        if kind == "weekly" and weekly_exists(group_db, period_start, period_end):
            raise ApiError(422, "weekly_report_exists", "这一周的周报已经有了")
        try:
            group_db.execute(
                """
                INSERT INTO reports (
                    kind, period_start, period_end, content,
                    created_by_kind, created_by_user_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    period_start,
                    period_end,
                    text,
                    created_by_kind,
                    created_by_user_id,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError:
            raise ApiError(422, "weekly_report_exists", "这一周的周报已经有了") from None
        report_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
    return get_report(group_db, report_id)


def proactive_count(group_db: sqlite3.Connection, start: str, end: str) -> int:
    """How many proactive speeches this group already made in ``[start, end)``."""
    row = group_db.execute(
        """
        SELECT COUNT(*) AS n FROM proactive_log
        WHERE created_at >= ? AND created_at < ?
        """,
        (start, end),
    ).fetchone()
    return int(row["n"])


def insert_proactive(group_db: sqlite3.Connection, kind: str, created_at: str) -> None:
    """Insert one cap row. The caller is already inside a transaction."""
    group_db.execute(
        "INSERT INTO proactive_log (kind, created_at) VALUES (?, ?)",
        (kind, created_at),
    )


def insert_reminders(
    group_db: sqlite3.Connection,
    rows: Iterable[tuple[int, str, str]],
    sent_at: str,
) -> None:
    """Insert reminder rows. The caller is already inside a transaction."""
    group_db.executemany(
        """
        INSERT INTO reminders_sent (task_id, kind, due_at, sent_at)
        VALUES (?, ?, ?, ?)
        """,
        [(task_id, kind, due_at, sent_at) for task_id, kind, due_at in rows],
    )


def system_notice_exists(
    group_db: sqlite3.Connection,
    content: str,
    start: str,
    end: str,
) -> bool:
    row = group_db.execute(
        """
        SELECT 1 FROM messages
        WHERE sender_kind = 'system' AND content = ?
          AND created_at >= ? AND created_at < ?
        LIMIT 1
        """,
        (content, start, end),
    ).fetchone()
    return row is not None


def load_sources(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    *,
    group_id: str,
    assistant_name: str,
    period_start: str,
    period_end: str,
    message_limit: int,
) -> ReportSources:
    """Collect this group's material for ``[period_start, period_end)``."""
    name_row = common.execute(
        "SELECT name FROM groups WHERE id = ?",
        (group_id,),
    ).fetchone()
    group_name = "" if name_row is None else str(name_row["name"])
    messages, truncated = _messages(
        group_db,
        common,
        assistant_name=assistant_name,
        period_start=period_start,
        period_end=period_end,
        limit=message_limit,
    )
    return ReportSources(
        group_name=group_name,
        messages=messages,
        messages_truncated=truncated,
        activities=_activities(group_db, period_start, period_end),
        open_tasks=_open_tasks(group_db),
        reports=_existing_reports(group_db, period_start, period_end),
        github_repo=_github_repo(group_db),
        github_events=_github_events(group_db, period_start, period_end),
    )


def _messages(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    *,
    assistant_name: str,
    period_start: str,
    period_end: str,
    limit: int,
) -> tuple[list[SourceMessage], bool]:
    rows = group_db.execute(
        """
        SELECT id, sender_kind, sender_user_id, content, created_at
        FROM messages
        WHERE created_at >= ? AND created_at < ?
        ORDER BY id
        """,
        (period_start, period_end),
    ).fetchall()
    truncated = len(rows) > limit
    if truncated:
        rows = rows[-limit:]
    names = _display_names(
        common,
        [int(row["sender_user_id"]) for row in rows if row["sender_user_id"] is not None],
    )
    messages = [
        SourceMessage(
            message_id=int(row["id"]),
            created_at=str(row["created_at"]),
            speaker=_speaker(row, names, assistant_name),
            content=_clip(" ".join(str(row["content"]).split()), _MESSAGE_CHARS),
        )
        for row in rows
    ]
    return messages, truncated


def _activities(
    group_db: sqlite3.Connection,
    period_start: str,
    period_end: str,
) -> list[SourceActivity]:
    rows = group_db.execute(
        """
        SELECT id, task_id, action, detail, created_at
        FROM task_activity
        WHERE created_at >= ? AND created_at < ?
        ORDER BY id
        LIMIT ?
        """,
        (period_start, period_end, _MAX_ACTIVITIES),
    ).fetchall()
    return [
        SourceActivity(
            activity_id=int(row["id"]),
            task_id=int(row["task_id"]),
            action=str(row["action"]),
            detail=_compact_detail(str(row["detail"])),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


def _open_tasks(group_db: sqlite3.Connection) -> list[OpenTaskLine]:
    rows = group_db.execute(
        """
        SELECT id, title, status, assignee_id, due_at
        FROM tasks
        WHERE status IN ('todo', 'doing')
        ORDER BY id
        LIMIT ?
        """,
        (_MAX_OPEN_TASKS,),
    ).fetchall()
    lines: list[OpenTaskLine] = []
    for row in rows:
        assignee = row["assignee_id"]
        lines.append(
            OpenTaskLine(
                task_id=int(row["id"]),
                title=_clip(" ".join(str(row["title"]).split()), 200),
                status=str(row["status"]),
                assignee_id=None if assignee is None else int(assignee),
                due_at=None if row["due_at"] is None else str(row["due_at"]),
            )
        )
    return lines


def _existing_reports(
    group_db: sqlite3.Connection,
    period_start: str,
    period_end: str,
) -> list[SourceReport]:
    rows = group_db.execute(
        """
        SELECT id, kind, period_start, period_end, content, created_at
        FROM reports
        WHERE created_at >= ? AND created_at < ?
        ORDER BY id
        LIMIT ?
        """,
        (period_start, period_end, _MAX_EXISTING_REPORTS),
    ).fetchall()
    return [
        SourceReport(
            report_id=int(row["id"]),
            kind=str(row["kind"]),
            period_start=str(row["period_start"]),
            period_end=str(row["period_end"]),
            content=_clip(" ".join(str(row["content"]).split()), _REPORT_CHARS),
            created_at=str(row["created_at"]),
        )
        for row in rows
    ]


def _github_repo(group_db: sqlite3.Connection) -> str | None:
    row = group_db.execute("SELECT repo FROM github_config WHERE id = 1").fetchone()
    if row is None or row["repo"] is None:
        return None
    return str(row["repo"])


def _github_events(
    group_db: sqlite3.Connection,
    period_start: str,
    period_end: str,
) -> list[SourceGithub]:
    """Events whose GitHub time falls in the report window. No token column."""
    rows = group_db.execute(
        """
        SELECT kind, title, occurred_at, task_id
        FROM github_events
        WHERE occurred_at >= ? AND occurred_at < ?
        ORDER BY occurred_at, id
        LIMIT ?
        """,
        (period_start, period_end, _MAX_GITHUB_EVENTS),
    ).fetchall()
    events: list[SourceGithub] = []
    for row in rows:
        task_id = row["task_id"]
        events.append(
            SourceGithub(
                kind=str(row["kind"]),
                title=_clip(" ".join(str(row["title"]).split()), _DETAIL_CHARS),
                occurred_at=str(row["occurred_at"]),
                task_id=None if task_id is None else int(task_id),
            )
        )
    return events


def _display_names(common: sqlite3.Connection, user_ids: list[int]) -> dict[int, str]:
    unique = sorted(set(user_ids))
    if not unique:
        return {}
    placeholders = ",".join("?" * len(unique))
    rows = common.execute(
        f"SELECT id, display_name FROM users WHERE id IN ({placeholders})",
        unique,
    ).fetchall()
    return {int(row["id"]): str(row["display_name"]) for row in rows}


def _speaker(row: sqlite3.Row, names: dict[int, str], assistant_name: str) -> str:
    kind = row["sender_kind"]
    if kind == "assistant":
        return assistant_name
    if kind == "system":
        return "系统"
    user_id = row["sender_user_id"]
    if user_id is None:
        return "未知用户"
    return names.get(int(user_id), "未知用户")


def _compact_detail(raw: str) -> str:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return _clip(text, _DETAIL_CHARS)


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"
