"""GitHub configuration and events.

Members can write the repository and the group token. Staff can read. The
token is not part of any response. Other students are rejected by
``require_group``.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from harness.api.deps import GroupAccess, get_clock, get_common_db, get_settings, require_group
from harness.api.schemas import PutGithubIn
from harness.auth.permissions import GITHUB, Action
from harness.config import Settings
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.services import github as github_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["github"])


@router.get("/groups/{gid}/github", summary="读取 GitHub 配置")
def get_github(
    access: Annotated[GroupAccess, Depends(require_group(GITHUB, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with _group_db(settings, conn, access.group_id) as group_db:
        return github_service.get_config(group_db)


@router.put("/groups/{gid}/github", summary="保存 GitHub 配置")
def put_github(
    body: PutGithubIn,
    access: Annotated[GroupAccess, Depends(require_group(GITHUB, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with _group_db(settings, conn, access.group_id) as group_db:
        return github_service.save_config(
            group_db,
            clock,
            settings,
            repo=body.repo,
            token=body.token,
            clear_token=body.clear_token,
        )


@router.get("/groups/{gid}/github/events", summary="读取 GitHub 动态")
def list_github_events(
    access: Annotated[GroupAccess, Depends(require_group(GITHUB, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    with _group_db(settings, conn, access.group_id) as group_db:
        return github_service.list_events(group_db, limit=limit)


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
