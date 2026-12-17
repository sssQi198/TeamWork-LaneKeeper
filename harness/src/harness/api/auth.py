"""Registration, login, logout, and the current user."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from harness.api.deps import (
    AuthContext,
    get_clock,
    get_common_db,
    get_current_user,
    get_settings,
)
from harness.api.errors import Utf8JSONResponse
from harness.api.schemas import LoginIn, PatchMeIn, RegisterIn
from harness.auth.rate_limit import LoginRateLimiter
from harness.config import Settings
from harness.errors import ApiError
from harness.services import accounts
from harness.services import groups as group_service
from harness.services.accounts import get_user
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/register", summary="注册学生账号，邀请码可选", status_code=201)
def register(
    body: RegisterIn,
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Utf8JSONResponse:
    email = body.email.strip() if body.email else ""
    if email:
        payload = accounts.register_with_site(
            conn,
            clock,
            origin=settings.site_origin,
            email=body.email or "",
            password=body.password,
            display_name=body.display_name,
            invite_code=body.invite_code,
        )
    else:
        payload = group_service.register(
            conn,
            clock,
            username=body.username,
            password=body.password,
            display_name=body.display_name,
            invite_code=body.invite_code,
        )
    return Utf8JSONResponse(
        status_code=201,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/auth/login", summary="登录")
def login(
    body: LoginIn,
    request: Request,
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Utf8JSONResponse:
    limiter: LoginRateLimiter = request.app.state.rate_limiter
    username = body.username.strip() if body.username else ""
    email = body.email.strip() if body.email else ""
    if email:
        payload = accounts.login_with_email(
            conn,
            clock,
            limiter,
            origin=settings.site_origin,
            email=body.email or "",
            password=body.password,
            ip=_client_ip(request),
        )
    elif username:
        payload = accounts.login(
            conn,
            clock,
            limiter,
            username=body.username or "",
            password=body.password,
            ip=_client_ip(request),
        )
    else:
        raise ApiError(422, "validation_error", "需要提供用户名或邮箱")
    return Utf8JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


@router.post("/auth/logout", summary="退出登录")
def logout(
    request: Request,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict[str, bool]:
    accounts.logout(conn, user.token_hash)
    request.app.state.hub.disconnect_token(user.token_hash)
    return {"ok": True}


@router.get("/me", summary="当前用户和所属小组")
def get_me(
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    return accounts.profile(conn, user.id, user.role)


@router.patch("/me", summary="修改显示名、GitHub 用户名或口令")
def patch_me(
    body: PatchMeIn,
    user: Annotated[AuthContext, Depends(get_current_user)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
) -> dict:
    row = get_user(conn, user.id)
    if row is None:
        raise ApiError(401, "unauthorized", "未登录或登录已失效")
    return accounts.update_self(
        conn,
        row,
        token_hash=user.token_hash,
        fields_set=set(body.model_fields_set),
        display_name=body.display_name,
        github_login=body.github_login,
        password=body.password,
        current_password=body.current_password,
    )


def _client_ip(request: Request) -> str:
    client = request.client
    if client is None or not client.host:
        return "unknown"
    return client.host
