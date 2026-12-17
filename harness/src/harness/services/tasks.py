"""Create, update, and delete tasks in one group's database.

HTTP routes and later assistant tools call these functions. They do not read a
FastAPI request and they do not publish WebSocket events. The caller passes
who is acting. After the call returns, the group transaction has committed and
the caller may publish.

The caller owns ``group_db`` and ``common`` and must close them. Do not call
these functions with a transaction already open on ``group_db``. ``group_id``
is the id loaded from ``common.db`` for that same group database. It is only
used to check that an assignee is a student in the group. This module does not
resolve filesystem paths.

``actor_kind`` is ``user``, ``assistant``, or ``system``. A user actor includes
that user's id. Assistant and system actors pass ``user_id=None``. HTTP routes
always pass ``user`` and the logged-in user. Omit ``update_task`` fields that
should stay as they are; pass ``None`` to clear ``assignee_id`` or ``due_at``.

``due_at`` is an aware datetime or None. Naive values and plain strings raise
``invalid_due_at``. Stored timestamps use a ``Z`` suffix and no fractions.

Activity ``detail`` is a JSON object and never includes secrets:

- ``created``: the stored title, description, status, assignee, due time, and
  completed time
- ``updated``: each changed field as ``{"from", "to"}``, including status when
  it changes together with something else
- ``status_changed``: status and, when it actually changes, completed time
- ``deleted``: id, title, and status of the removed task

Entering ``done`` sets ``completed_at``. Leaving ``done`` clears it. A write
that does not change the row does not add activity.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from harness.db.connection import transaction
from harness.errors import ApiError
from harness.present import activity_out, task_out
from harness.timeutil import Clock, format_utc, utc_timestamp
from harness.validate import check_task_description, check_task_status, check_task_title

_MAX_ID = 2**63 - 1
_ACTORS = frozenset({"user", "assistant", "system"})
_STATUS_FIELDS = frozenset({"status", "completed_at"})
_WRITABLE = (
    "title",
    "description",
    "status",
    "assignee_id",
    "due_at",
    "completed_at",
    "updated_at",
)
_TASK_COLUMNS = """
    id, title, description, status, assignee_id, due_at,
    created_by_kind, created_by_user_id, created_at, updated_at, completed_at
"""
_ACTIVITY_COLUMNS = """
    id, task_id, actor_kind, actor_user_id, action, detail, created_at
"""


class _Unset:
    """Marks an ``update_task`` field the caller did not pass."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()


@dataclass(frozen=True)
class SavedTask:
    """A task after a write attempt.

    ``changed`` is false when the row was already in the requested state.
    ``task`` is the task JSON object and does not include activity.
    """

    task: dict
    changed: bool


def list_tasks(group_db: sqlite3.Connection, *, status: str | None = None) -> dict:
    """Return ``{"tasks": [...]}`` in ascending id order, without activity."""
    if status is None:
        rows = group_db.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks ORDER BY id",
        ).fetchall()
    else:
        rows = group_db.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks WHERE status = ? ORDER BY id",
            (check_task_status(status),),
        ).fetchall()
    return {"tasks": [task_out(row) for row in rows]}


def get_task(group_db: sqlite3.Connection, task_id: int) -> dict:
    """Return one task plus ``activity`` in ascending time order."""
    row = _require_task(group_db, task_id)
    activity = group_db.execute(
        f"""
        SELECT {_ACTIVITY_COLUMNS}
        FROM task_activity
        WHERE task_id = ?
        ORDER BY created_at ASC, id ASC
        """,
        (int(row["id"]),),
    ).fetchall()
    task = task_out(row)
    task["activity"] = [activity_out(item) for item in activity]
    return task


def create_task(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    clock: Clock,
    *,
    group_id: str,
    actor_kind: str,
    actor_user_id: int | None,
    title: str,
    description: str = "",
    status: str = "todo",
    assignee_id: int | None = None,
    due_at: datetime | None = None,
) -> SavedTask:
    """Insert a task and a ``created`` activity row. Always ``changed``."""
    kind, actor_id = _actor(actor_kind, actor_user_id)
    stored_title = check_task_title(title)
    stored_description = check_task_description(description)
    stored_status = check_task_status(status)
    stored_assignee = _student_assignee(common, group_id, assignee_id)
    stored_due = _due_text(due_at)
    with transaction(group_db):
        now = utc_timestamp(clock)
        completed = now if stored_status == "done" else None
        group_db.execute(
            """
            INSERT INTO tasks (
                title, description, status, assignee_id, due_at,
                created_by_kind, created_by_user_id,
                created_at, updated_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                stored_title,
                stored_description,
                stored_status,
                stored_assignee,
                stored_due,
                kind,
                actor_id,
                now,
                now,
                completed,
            ),
        )
        task_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
        _insert_activity(
            group_db,
            task_id=task_id,
            actor_kind=kind,
            actor_user_id=actor_id,
            action="created",
            detail={
                "title": stored_title,
                "description": stored_description,
                "status": stored_status,
                "assignee_id": stored_assignee,
                "due_at": stored_due,
                "completed_at": completed,
            },
            created_at=now,
        )
        row = _require_task(group_db, task_id)
    return SavedTask(task_out(row), True)


def update_task(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    clock: Clock,
    *,
    group_id: str,
    task_id: int,
    actor_kind: str,
    actor_user_id: int | None,
    title: str | _Unset = UNSET,
    description: str | _Unset = UNSET,
    status: str | _Unset = UNSET,
    assignee_id: int | None | _Unset = UNSET,
    due_at: datetime | None | _Unset = UNSET,
) -> SavedTask:
    """Change the fields that were passed. Unchanged rows do not add activity."""
    kind, actor_id = _actor(actor_kind, actor_user_id)
    prepared = _prepared(
        common,
        group_id,
        title=title,
        description=description,
        status=status,
        assignee_id=assignee_id,
        due_at=due_at,
    )
    with transaction(group_db):
        row = _require_task(group_db, task_id)
        task, changed = _apply(group_db, row, prepared, kind, actor_id, clock)
    return SavedTask(task, changed)


def set_task_status(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    clock: Clock,
    *,
    group_id: str,
    task_id: int,
    actor_kind: str,
    actor_user_id: int | None,
    status: str,
) -> SavedTask:
    """Change status only. Entering or leaving ``done`` updates ``completed_at``."""
    return update_task(
        group_db,
        common,
        clock,
        group_id=group_id,
        task_id=task_id,
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        status=status,
    )


def delete_task(
    group_db: sqlite3.Connection,
    clock: Clock,
    *,
    task_id: int,
    actor_kind: str,
    actor_user_id: int | None,
) -> SavedTask:
    """Delete the task, keep the activity rows, and return the removed task."""
    kind, actor_id = _actor(actor_kind, actor_user_id)
    with transaction(group_db):
        row = _require_task(group_db, task_id)
        task = task_out(row)
        _insert_activity(
            group_db,
            task_id=task["id"],
            actor_kind=kind,
            actor_user_id=actor_id,
            action="deleted",
            detail={"id": task["id"], "title": task["title"], "status": task["status"]},
            created_at=utc_timestamp(clock),
        )
        group_db.execute("DELETE FROM tasks WHERE id = ?", (task["id"],))
    return SavedTask(task, True)


def _prepared(
    common: sqlite3.Connection,
    group_id: str,
    *,
    title: str | _Unset,
    description: str | _Unset,
    status: str | _Unset,
    assignee_id: int | None | _Unset,
    due_at: datetime | None | _Unset,
) -> dict[str, object]:
    prepared: dict[str, object] = {}
    if title is not UNSET:
        prepared["title"] = check_task_title(title)
    if description is not UNSET:
        prepared["description"] = check_task_description(description)
    if status is not UNSET:
        prepared["status"] = check_task_status(status)
    if assignee_id is not UNSET:
        prepared["assignee_id"] = _student_assignee(common, group_id, assignee_id)
    if due_at is not UNSET:
        prepared["due_at"] = _due_text(due_at)
    return prepared


def _apply(
    group_db: sqlite3.Connection,
    row: sqlite3.Row,
    prepared: dict[str, object],
    actor_kind: str,
    actor_user_id: int | None,
    clock: Clock,
) -> tuple[dict, bool]:
    diff: dict[str, dict[str, object]] = {}
    for column, new_value in prepared.items():
        old_value = _column_value(row, column)
        if old_value != new_value:
            diff[column] = {"from": old_value, "to": new_value}
    if not diff:
        return task_out(row), False
    now = utc_timestamp(clock)
    if "status" in diff:
        new_completed = now if diff["status"]["to"] == "done" else None
        old_completed = row["completed_at"]
        if old_completed != new_completed:
            diff["completed_at"] = {"from": old_completed, "to": new_completed}
    values: dict[str, object] = {column: change["to"] for column, change in diff.items()}
    values["updated_at"] = now
    _update_row(group_db, int(row["id"]), values)
    action = "updated" if any(column not in _STATUS_FIELDS for column in diff) else "status_changed"
    _insert_activity(
        group_db,
        task_id=int(row["id"]),
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        action=action,
        detail=diff,
        created_at=now,
    )
    return task_out(_require_task(group_db, int(row["id"]))), True


def _update_row(group_db: sqlite3.Connection, task_id: int, values: dict[str, object]) -> None:
    columns = [name for name in _WRITABLE if name in values]
    assignments = ", ".join(f"{name} = ?" for name in columns)
    group_db.execute(
        f"UPDATE tasks SET {assignments} WHERE id = ?",
        [values[name] for name in columns] + [task_id],
    )


def _insert_activity(
    group_db: sqlite3.Connection,
    *,
    task_id: int,
    actor_kind: str,
    actor_user_id: int | None,
    action: str,
    detail: dict,
    created_at: str,
) -> None:
    group_db.execute(
        """
        INSERT INTO task_activity (
            task_id, actor_kind, actor_user_id, action, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            task_id,
            actor_kind,
            actor_user_id,
            action,
            json.dumps(detail, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            created_at,
        ),
    )


def _require_task(group_db: sqlite3.Connection, task_id: object) -> sqlite3.Row:
    if isinstance(task_id, bool) or not isinstance(task_id, int):
        raise ApiError(404, "not_found", "任务不存在")
    if task_id < 1 or task_id > _MAX_ID:
        raise ApiError(404, "not_found", "任务不存在")
    row = group_db.execute(
        f"SELECT {_TASK_COLUMNS} FROM tasks WHERE id = ?",
        (task_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "任务不存在")
    return row


def _column_value(row: sqlite3.Row, column: str) -> object:
    if column == "assignee_id":
        value = row["assignee_id"]
        return None if value is None else int(value)
    return row[column]


def _actor(kind: object, user_id: object) -> tuple[str, int | None]:
    if kind not in _ACTORS:
        raise ApiError(422, "invalid_actor", "操作者类型不正确")
    if kind == "user":
        return "user", _positive_id(user_id, code="invalid_actor", message="操作者用户不正确")
    if user_id is not None:
        raise ApiError(422, "invalid_actor", "助手或系统操作不能带上用户")
    return str(kind), None


def _student_assignee(
    common: sqlite3.Connection,
    group_id: str,
    assignee_id: object,
) -> int | None:
    """None leaves the task unassigned. Anyone else must be a student here."""
    if assignee_id is None:
        return None
    user_id = _positive_id(
        assignee_id,
        code="invalid_assignee",
        message="负责人必须是本组学生",
    )
    row = common.execute(
        """
        SELECT 1
        FROM users
        JOIN memberships ON memberships.user_id = users.id
        WHERE memberships.group_id = ?
          AND users.id = ?
          AND users.role = 'student'
        """,
        (group_id, user_id),
    ).fetchone()
    if row is None:
        raise ApiError(422, "invalid_assignee", "负责人必须是本组学生")
    return user_id


def _positive_id(value: object, *, code: str, message: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(422, code, message)
    if value < 1 or value > _MAX_ID:
        raise ApiError(422, code, message)
    return value


def _due_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ApiError(422, "invalid_due_at", "截止时间必须带时区偏移")
    try:
        return format_utc(value)
    except ValueError as exc:
        raise ApiError(422, "invalid_due_at", "截止时间必须带时区偏移") from exc
