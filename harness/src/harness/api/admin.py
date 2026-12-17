"""Staff account administration, group limits, usage, export, and deletion.

Students register themselves with an invite code. Changing a group's token
cap, reading the usage log, exporting a group, and deleting a group are
admin-only. Teachers keep using ``PATCH /api/groups/{gid}`` to archive.
"""

import shutil
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from harness.api.deps import AuthContext, get_clock, get_common_db, get_settings, require_admin
from harness.api.schemas import CreateStaffIn, PatchGroupLimitIn, PatchLlmIn, PatchUserIn
from harness.config import Settings
from harness.errors import ApiError
from harness.services import accounts
from harness.services import groups as group_service
from harness.services.backup import export_group_zip
from harness.services.groups import find_group
from harness.services.llm_config import public_view, update_settings
from harness.services.usage import business_day_bounds, list_usage_records, usage_totals
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["admin"])


@router.post("/admin/users", summary="创建教职账号", status_code=201)
def create_user(
    body: CreateStaffIn,
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    user = accounts.create_user(
        conn,
        clock,
        username=body.username,
        password=body.password,
        display_name=body.display_name,
        role=body.role,
        allow_student=False,
    )
    return {"user": user}


@router.get("/admin/users", summary="用户列表")
def list_users(
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return {"users": accounts.list_users(conn)}


@router.patch("/admin/users/{id}", summary="禁用、改角色或重置口令")
def update_user(
    id: int,
    body: PatchUserIn,
    admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    user = accounts.update_user_admin(
        conn,
        actor_id=admin.id,
        user_id=id,
        fields_set=set(body.model_fields_set),
        disabled=body.disabled,
        role=body.role,
        password=body.password,
        display_name=body.display_name,
    )
    return {"user": user}


@router.patch("/admin/groups/{gid}", summary="设置小组每日 token 上限")
def patch_group_limit(
    gid: str,
    body: PatchGroupLimitIn,
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return group_service.set_daily_token_limit(conn, gid, body.daily_token_limit)


@router.get("/admin/llm", summary="读取模型接口配置")
def get_llm(
    _admin: Annotated[AuthContext, Depends(require_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return public_view(settings)


@router.patch("/admin/llm", summary="修改模型接口配置")
def patch_llm(
    body: PatchLlmIn,
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return update_settings(
        settings,
        conn,
        fields_set=set(body.model_fields_set),
        base_url=body.base_url,
        model=body.model,
        provider=body.provider,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
    )


@router.get("/admin/usage", summary="查询用量记录")
def list_usage(
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    group_id: Annotated[str | None, Query(max_length=64)] = None,
) -> dict:
    selected = _usage_group_id(conn, group_id)
    day_start, day_end = business_day_bounds(clock(), settings.timezone)
    today, total = usage_totals(
        conn,
        group_id=selected,
        day_start=day_start,
        day_end=day_end,
    )
    return {
        "records": list_usage_records(conn, group_id=selected),
        "usage_today": today,
        "usage_total": total,
    }


@router.get("/admin/groups/{gid}/export", summary="导出小组备份")
def export_group(
    gid: str,
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> FileResponse:
    zip_path, temp_dir = export_group_zip(settings.data_dir, conn, gid)
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=zip_path.name,
        content_disposition_type="attachment",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(_discard_export, str(temp_dir)),
    )


@router.delete("/admin/groups/{gid}", summary="删除小组")
def remove_group(
    gid: str,
    request: Request,
    _admin: Annotated[AuthContext, Depends(require_admin)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, bool]:
    stored_id, member_ids = group_service.delete_group(conn, settings.data_dir, gid)
    for user_id in member_ids:
        request.app.state.hub.disconnect_member(stored_id, user_id)
    return {"ok": True}


def _usage_group_id(conn: sqlite3.Connection, group_id: str | None) -> str | None:
    if group_id is None:
        return None
    text = group_id.strip()
    if not text:
        raise ApiError(422, "validation_error", "请求参数不正确：group_id")
    if find_group(conn, text) is None:
        raise ApiError(404, "not_found", "小组不存在")
    return text


def _discard_export(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)
