"""Group list, detail, membership, and invite codes."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from harness.api.deps import (
    AuthContext,
    GroupAccess,
    get_clock,
    get_common_db,
    get_current_user,
    get_settings,
    require_group,
    require_group_creator,
    require_group_leaver,
    require_group_manager,
    require_invite_regenerator,
)
from harness.api.schemas import CreateGroupIn, JoinIn, PatchGroupIn
from harness.auth.permissions import GROUP_INFO, Action
from harness.config import Settings
from harness.present import sees_invite_code
from harness.services import groups as group_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["groups"])


@router.post("/groups", summary="创建小组", status_code=201)
def create_group(
    body: CreateGroupIn,
    user: Annotated[AuthContext, Depends(require_group_creator)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    return group_service.create_group(
        conn,
        settings.data_dir,
        clock,
        owner_id=user.id,
        role=user.role,
        name=body.name,
    )


@router.get("/groups", summary="小组列表")
def list_groups(
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return group_service.list_groups(conn, user_id=user.id, role=user.role)


@router.post("/groups/join", summary="用邀请码加入小组")
def join_group(
    body: JoinIn,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    return group_service.join_group(
        conn,
        clock,
        user_id=user.id,
        role=user.role,
        invite_code=body.invite_code,
    )


@router.get("/groups/{gid}", summary="小组基本信息和成员列表")
def get_group(
    access: Annotated[GroupAccess, Depends(require_group(GROUP_INFO, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return group_service.group_detail(
        conn,
        access.group,
        include_invite=sees_invite_code(access.user.role, is_member=access.is_member),
    )


@router.patch("/groups/{gid}", summary="修改小组名称或归档状态")
def patch_group(
    body: PatchGroupIn,
    access: Annotated[GroupAccess, Depends(require_group_manager)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return group_service.update_group(
        conn,
        access.group_id,
        fields_set=set(body.model_fields_set),
        name=body.name,
        archived=body.archived,
    )


@router.post("/groups/{gid}/invite-code/regenerate", summary="重新生成邀请码")
def regenerate_invite(
    access: Annotated[GroupAccess, Depends(require_invite_regenerator)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return group_service.regenerate_invite(conn, access.group_id)


@router.delete("/groups/{gid}/members/{user_id}", summary="将成员移出小组")
def remove_member(
    user_id: int,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group_manager)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict[str, bool]:
    group_service.remove_member(conn, access.group_id, user_id)
    request.app.state.hub.disconnect_member(access.group_id, user_id)
    return {"ok": True}


@router.post("/groups/{gid}/leave", summary="退出小组")
def leave_group(
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group_leaver)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict[str, bool]:
    group_service.leave_group(conn, access.group_id, access.user.id)
    request.app.state.hub.disconnect_member(access.group_id, access.user.id)
    return {"ok": True}
