"""Task board HTTP API.

Members can read tasks and change status. Staff can read. Other students are
rejected by ``require_group``. Creating, editing, and deleting are allowed for
members only when ``HARNESS_ALLOW_MEMBER_TASK_EDIT`` is on. Otherwise those
three routes return ``member_task_edit_disabled`` after the group has already
been found, so the failure is the switch and not a missing group. Staff stay
read-only even when the switch is on.

The actor recorded for these routes is always ``user``. Publish runs after the
group connection is closed, which is after the write has committed.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from harness.api.deps import GroupAccess, get_clock, get_common_db, get_settings, require_group
from harness.api.schemas import CreateTaskIn, PatchTaskIn, PatchTaskStatusIn
from harness.auth.permissions import TASKS, TASKS_MEMBER_EDIT, Action
from harness.config import Settings
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.realtime import publish
from harness.services import tasks as task_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["tasks"])


@router.get("/groups/{gid}/tasks", summary="读取小组任务")
def list_tasks(
    access: Annotated[GroupAccess, Depends(require_group(TASKS, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    status: Annotated[str | None, Query(max_length=16)] = None,
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        return task_service.list_tasks(group_db, status=status)


@router.get("/groups/{gid}/tasks/{tid}", summary="读取任务和变更记录")
def get_task(
    tid: int,
    access: Annotated[GroupAccess, Depends(require_group(TASKS, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        return task_service.get_task(group_db, tid)


@router.patch("/groups/{gid}/tasks/{tid}/status", summary="修改任务状态")
def patch_task_status(
    tid: int,
    body: PatchTaskStatusIn,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(TASKS, Action.STATUS))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        saved = task_service.set_task_status(
            group_db,
            conn,
            clock,
            group_id=access.group_id,
            task_id=tid,
            actor_kind="user",
            actor_user_id=access.user.id,
            status=body.status,
        )
    return _emit(request, access.group_id, "task.updated", saved)


@router.post("/groups/{gid}/tasks", summary="新建任务", status_code=201)
def create_task(
    body: CreateTaskIn,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(TASKS_MEMBER_EDIT, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    _member_edit_enabled(settings)
    with _group_db(settings, conn, access.group_id) as group_db:
        saved = task_service.create_task(
            group_db,
            conn,
            clock,
            group_id=access.group_id,
            actor_kind="user",
            actor_user_id=access.user.id,
            title=body.title,
            description=body.description,
            status=body.status,
            assignee_id=body.assignee_id,
            due_at=body.due_at,
        )
    return _emit(request, access.group_id, "task.created", saved)


@router.patch("/groups/{gid}/tasks/{tid}", summary="修改任务")
def patch_task(
    tid: int,
    body: PatchTaskIn,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(TASKS_MEMBER_EDIT, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    _member_edit_enabled(settings)
    changes = _update_args(body)
    with _group_db(settings, conn, access.group_id) as group_db:
        saved = task_service.update_task(
            group_db,
            conn,
            clock,
            group_id=access.group_id,
            task_id=tid,
            actor_kind="user",
            actor_user_id=access.user.id,
            **changes,
        )
    return _emit(request, access.group_id, "task.updated", saved)


@router.delete("/groups/{gid}/tasks/{tid}", summary="删除任务")
def delete_task(
    tid: int,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(TASKS_MEMBER_EDIT, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    _member_edit_enabled(settings)
    with _group_db(settings, conn, access.group_id) as group_db:
        saved = task_service.delete_task(
            group_db,
            clock,
            task_id=tid,
            actor_kind="user",
            actor_user_id=access.user.id,
        )
    return _emit(request, access.group_id, "task.deleted", saved)


def _member_edit_enabled(settings: Settings) -> None:
    if settings.allow_member_task_edit:
        return
    raise ApiError(403, "member_task_edit_disabled", "当前不允许组员直接增删改任务")


def _update_args(body: PatchTaskIn) -> dict[str, object]:
    if not body.model_fields_set:
        raise ApiError(422, "validation_error", "没有可更新的字段")
    args: dict[str, object] = {}
    fields = body.model_fields_set
    if "title" in fields:
        args["title"] = "" if body.title is None else body.title
    if "description" in fields:
        args["description"] = "" if body.description is None else body.description
    if "assignee_id" in fields:
        args["assignee_id"] = body.assignee_id
    if "due_at" in fields:
        args["due_at"] = body.due_at
    return args


def _emit(request: Request, group_id: str, event_name: str, saved: task_service.SavedTask) -> dict:
    if saved.changed:
        publish(request.app.state.hub, group_id, event_name, saved.task)
    return saved.task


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
