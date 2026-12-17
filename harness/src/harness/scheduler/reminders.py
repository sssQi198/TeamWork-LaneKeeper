"""Fixed-template deadline reminders. This module does not call a model.

One check produces at most one message per group. Each open task contributes
only its latest due stage. Assignees are mentioned only when they are still
students in this group.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.errors import ApiError
from harness.scheduler.timing import due_reminder_kind, in_quiet_hours
from harness.services.messages import create_notice_message
from harness.services.reports import (
    insert_proactive,
    insert_reminders,
    proactive_count,
)
from harness.services.usage import business_day_bounds
from harness.timeutil import Clock, as_utc, parse_api_datetime, utc_timestamp

_KIND_TEXT = {
    "before_24h": "将在 24 小时内到期",
    "before_2h": "将在 2 小时内到期",
    "overdue": "已经到期",
    "overdue_1": "已逾期 1 天",
    "overdue_2": "已逾期 2 天",
    "overdue_3": "已逾期 3 天",
}


@dataclass(frozen=True)
class _Task:
    task_id: int
    title: str
    assignee_id: int | None
    due_at: datetime
    due_text: str


@dataclass(frozen=True)
class _Chosen:
    task: _Task
    kind: str


def deliver_reminders(
    settings: Settings,
    clock: Clock,
    group_id: str,
    now: datetime,
) -> dict | None:
    """Write one merged reminder when any task is due, else return None.

    Opens the databases on this thread and closes them before returning.
    Does not publish. The caller broadcasts ``message.created`` after commit.
    """
    if in_quiet_hours(now, settings.timezone, settings.quiet_start, settings.quiet_end):
        return None
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            return _deliver(group_db, common, settings, clock, group_id, now)
        finally:
            group_db.close()
    finally:
        common.close()


def _deliver(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    settings: Settings,
    clock: Clock,
    group_id: str,
    now: datetime,
) -> dict | None:
    start, end = business_day_bounds(now, settings.timezone)
    if proactive_count(group_db, start, end) >= settings.proactive_daily_limit:
        return None
    chosen = _choose(group_db, now)
    if not chosen:
        return None
    names = _student_names(common, group_id, [item.task.assignee_id for item in chosen])
    content, mention_ids = _render(chosen, names, settings.timezone)
    sent_at = utc_timestamp(clock)

    def record(db: sqlite3.Connection) -> None:
        insert_reminders(
            db,
            ((item.task.task_id, item.kind, item.task.due_text) for item in chosen),
            sent_at,
        )
        insert_proactive(db, "reminder", sent_at)

    try:
        return create_notice_message(
            group_db,
            common,
            clock,
            sender_kind="assistant",
            content=content,
            assistant_name=settings.assistant_name,
            mentions=mention_ids,
            group_id=group_id,
            within_transaction=record,
        )
    except ApiError as exc:
        if exc.code != "invalid_mention" or not mention_ids:
            raise
        return create_notice_message(
            group_db,
            common,
            clock,
            sender_kind="assistant",
            content=content,
            assistant_name=settings.assistant_name,
            within_transaction=record,
        )


def _choose(group_db: sqlite3.Connection, now: datetime) -> list[_Chosen]:
    rows = group_db.execute(
        """
        SELECT id, title, assignee_id, due_at
        FROM tasks
        WHERE due_at IS NOT NULL AND status IN ('todo', 'doing')
        ORDER BY due_at, id
        """
    ).fetchall()
    sent_rows = group_db.execute(
        "SELECT task_id, kind, due_at FROM reminders_sent"
    ).fetchall()
    sent: dict[tuple[int, str], set[str]] = {}
    for row in sent_rows:
        sent.setdefault((int(row["task_id"]), str(row["due_at"])), set()).add(str(row["kind"]))
    chosen: list[_Chosen] = []
    for row in rows:
        due_text = str(row["due_at"])
        try:
            due = parse_api_datetime(due_text)
        except ValueError:
            continue
        kind = due_reminder_kind(due, now, sent.get((int(row["id"]), due_text), set()))
        if kind is None:
            continue
        assignee = row["assignee_id"]
        chosen.append(
            _Chosen(
                task=_Task(
                    task_id=int(row["id"]),
                    title=str(row["title"]),
                    assignee_id=None if assignee is None else int(assignee),
                    due_at=due,
                    due_text=due_text,
                ),
                kind=kind,
            )
        )
    chosen.sort(key=lambda item: (as_utc(item.task.due_at), item.task.task_id))
    return chosen


def _student_names(
    common: sqlite3.Connection,
    group_id: str,
    user_ids: list[int | None],
) -> dict[int, str]:
    unique = [user_id for user_id in dict.fromkeys(user_ids) if isinstance(user_id, int)]
    if not unique:
        return {}
    placeholders = ",".join("?" * len(unique))
    rows = common.execute(
        f"""
        SELECT users.id, users.display_name
        FROM users
        JOIN memberships ON memberships.user_id = users.id
        WHERE memberships.group_id = ?
          AND users.role = 'student'
          AND users.id IN ({placeholders})
        """,
        (group_id, *unique),
    ).fetchall()
    return {int(row["id"]): str(row["display_name"]) for row in rows}


def _render(
    chosen: list[_Chosen],
    names: dict[int, str],
    timezone_name: str,
) -> tuple[str, list[int]]:
    lines = ["【截止提醒】"]
    mentions: list[int] = []
    seen: set[int] = set()
    for item in chosen:
        assignee = item.task.assignee_id
        name = names.get(assignee) if assignee is not None else None
        if name is None:
            who = "尚未指定本组负责人" if assignee is None else "负责人已不在本组"
        else:
            who = f"@{name}"
            if assignee not in seen:
                seen.add(assignee)
                mentions.append(assignee)
        lines.append(
            f"《{item.task.title}》{_KIND_TEXT[item.kind]}，"
            f"截止 {_format_local(item.task.due_at, timezone_name)}，请 {who} 留意。"
        )
    return "\n".join(lines), mentions


def _format_local(due: datetime, timezone_name: str) -> str:
    local = as_utc(due).astimezone(ZoneInfo(timezone_name))
    return local.strftime("%Y-%m-%d %H:%M") + f"（{timezone_name}）"
