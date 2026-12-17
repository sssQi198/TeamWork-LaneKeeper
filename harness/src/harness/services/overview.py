"""Cross-group summary for admin, teacher, and ta accounts.

The payload is counts and timestamps. It does not include chat text, report
bodies, file bytes, file names, download URLs, invite codes, or secrets.
``github`` is a short summary of the repository name and the latest events.
It does not include a token. ``last_activity_at`` stays the latest chat, task,
report, or file time and does not move because of a GitHub event.
Each group database is opened from the id stored in ``common.db`` and closed
before the next group is read. Connections are not stored on ``app.state``.

``last_activity_at`` is the latest of message, task update, task activity,
report, and file timestamps in that group's database. It is null when the
group has none of those rows. ``overdue_count`` counts tasks that are not
``done``, have a due time, and are due at or before the request clock
(the same inclusive instant used for reminders). ``daily_token_limit`` is the
stored override: null means the process default. ``usage_today`` is the
business-timezone day and ``usage_total`` is every recorded token.
``latest_weekly_report`` is only the newest weekly report's id and time.
"""

import sqlite3
from pathlib import Path

from harness.config import Settings
from harness.db.group import open_group_db
from harness.services.github import overview_github
from harness.services.usage import business_day_bounds, usage_totals_by_group
from harness.timeutil import Clock, format_utc


def build_overview(
    common: sqlite3.Connection,
    data_dir: Path,
    settings: Settings,
    clock: Clock,
) -> dict:
    """One entry per group that still exists. Archived groups stay in the list."""
    now = clock()
    day_start, day_end = business_day_bounds(now, settings.timezone)
    now_text = format_utc(now)
    members = _member_counts(common)
    usage = usage_totals_by_group(common, day_start=day_start, day_end=day_end)
    rows = common.execute(
        """
        SELECT id, name, archived, daily_token_limit
        FROM groups
        ORDER BY created_at, id
        """
    ).fetchall()
    groups = [
        _one_group(common, data_dir, row, members, usage, now_text) for row in rows
    ]
    return {"groups": groups}


def _one_group(
    common: sqlite3.Connection,
    data_dir: Path,
    row: sqlite3.Row,
    members: dict[str, int],
    usage: dict[str, tuple[int, int]],
    now_text: str,
) -> dict:
    group_id = str(row["id"])
    group_db = open_group_db(data_dir, common, group_id)
    try:
        tasks = _task_counts(group_db)
        overdue = _overdue_count(group_db, now_text)
        activity = _last_activity(group_db)
        weekly = _latest_weekly(group_db)
        github = overview_github(group_db)
    finally:
        group_db.close()
    today, total = usage.get(group_id, (0, 0))
    payload = {
        "id": group_id,
        "name": row["name"],
        "archived": bool(row["archived"]),
        "member_count": members.get(group_id, 0),
        "tasks": tasks,
        "overdue_count": overdue,
        "last_activity_at": activity,
        "latest_weekly_report": weekly,
        "github": github,
        "daily_token_limit": row["daily_token_limit"],
        "usage_today": today,
        "usage_total": total,
    }
    return payload


def _member_counts(common: sqlite3.Connection) -> dict[str, int]:
    rows = common.execute(
        "SELECT group_id, COUNT(*) AS n FROM memberships GROUP BY group_id"
    ).fetchall()
    return {str(row["group_id"]): int(row["n"]) for row in rows}


def _task_counts(group_db: sqlite3.Connection) -> dict[str, int]:
    counts = {"todo": 0, "doing": 0, "done": 0}
    rows = group_db.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status").fetchall()
    for row in rows:
        status = str(row["status"])
        if status in counts:
            counts[status] = int(row["n"])
    return counts


def _overdue_count(group_db: sqlite3.Connection, now_text: str) -> int:
    row = group_db.execute(
        """
        SELECT COUNT(*) AS n FROM tasks
        WHERE status != 'done' AND due_at IS NOT NULL AND due_at <= ?
        """,
        (now_text,),
    ).fetchone()
    return int(row["n"])


def _last_activity(group_db: sqlite3.Connection) -> str | None:
    row = group_db.execute(
        """
        SELECT MAX(ts) AS last_activity_at FROM (
            SELECT created_at AS ts FROM messages
            UNION ALL
            SELECT updated_at AS ts FROM tasks
            UNION ALL
            SELECT created_at AS ts FROM task_activity
            UNION ALL
            SELECT created_at AS ts FROM reports
            UNION ALL
            SELECT created_at AS ts FROM files
        )
        """
    ).fetchone()
    value = row["last_activity_at"]
    if value is None:
        return None
    return str(value)


def _latest_weekly(group_db: sqlite3.Connection) -> dict | None:
    row = group_db.execute(
        """
        SELECT id, created_at FROM reports
        WHERE kind = 'weekly'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return {"id": int(row["id"]), "created_at": row["created_at"]}
