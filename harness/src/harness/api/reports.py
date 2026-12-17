"""Report HTTP API.

Members can read reports and trigger generation. Staff can read. Other
students are rejected by ``require_group``. Generation runs the model on the
event loop. Database work inside that call opens, uses, and closes its own
connections on a worker thread. ``report.created`` is published only after
the report row has committed.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from harness.api.deps import GroupAccess, get_clock, get_common_db, get_settings, require_group
from harness.api.schemas import CreateReportIn
from harness.assistant.reports import compose_report
from harness.auth.permissions import REPORTS, Action
from harness.config import Settings
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.realtime import publish
from harness.services import reports as report_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/groups/{gid}/reports", summary="读取小组报告")
def list_reports(
    access: Annotated[GroupAccess, Depends(require_group(REPORTS, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        return report_service.list_reports(group_db)


@router.get("/groups/{gid}/reports/{report_id}", summary="读取一份报告")
def get_report(
    report_id: int,
    access: Annotated[GroupAccess, Depends(require_group(REPORTS, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        return report_service.get_report(group_db, report_id)


@router.post("/groups/{gid}/reports", summary="生成报告", status_code=201)
async def create_report(
    body: CreateReportIn,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(REPORTS, Action.WRITE))],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    report = await compose_report(
        settings=settings,
        clock=clock,
        model=request.app.state.scheduler.model,
        group_id=access.group_id,
        kind=body.kind,
        period_start=body.period_start,
        period_end=body.period_end,
        created_by_kind="user",
        created_by_user_id=access.user.id,
        retry_sleep=request.app.state.scheduler.retry_sleep,
    )
    publish(request.app.state.hub, access.group_id, "report.created", report)
    return report


@contextmanager
def _group_db(
    settings: Settings,
    common: sqlite3.Connection,
    group_id: str,
) -> Iterator[sqlite3.Connection]:
    """Open this group's database and close it before the response is sent."""
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
    except GroupNotFound:
        raise ApiError(404, "not_found", "小组不存在") from None
    try:
        yield group_db
    finally:
        group_db.close()
