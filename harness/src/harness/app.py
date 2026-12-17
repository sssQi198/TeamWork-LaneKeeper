"""Application factory."""

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from agents import Model
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from harness import __version__
from harness.api.admin import router as admin_router
from harness.api.auth import router as auth_router
from harness.api.errors import Utf8JSONResponse, install_exception_handlers
from harness.api.files import router as file_router
from harness.api.github import router as github_router
from harness.api.groups import router as group_router
from harness.api.health import router as health_router
from harness.api.messages import router as message_router
from harness.api.overview import router as overview_router
from harness.api.reports import router as report_router
from harness.api.security import SecurityMiddleware
from harness.api.tasks import router as task_router
from harness.api.ws import router as ws_router
from harness.assistant.limits import (
    DEFAULT_MAX_CONCURRENT,
    DEFAULT_MAX_TOOL_ROUNDS,
    DEFAULT_RUN_TIMEOUT_SECONDS,
    RECENT_MESSAGE_LIMIT,
    SUMMARY_BACKLOG,
)
from harness.assistant.model import RetrySleep
from harness.assistant.runner import AssistantRunner
from harness.auth.rate_limit import LoginRateLimiter
from harness.config import Settings
from harness.db.common import open_common
from harness.db.connection import ensure_sqlite_threadsafety
from harness.devpage import router as dev_router
from harness.github.client import GithubTransport
from harness.realtime.hub import (
    DEFAULT_SESSION_CHECK_INTERVAL_SECONDS,
    DEFAULT_WS_AUTH_TIMEOUT_SECONDS,
    EventHub,
)
from harness.scheduler import Scheduler
from harness.timeutil import Clock, system_clock


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    *,
    ws_auth_timeout: float = DEFAULT_WS_AUTH_TIMEOUT_SECONDS,
    ws_session_check_interval: float = DEFAULT_SESSION_CHECK_INTERVAL_SECONDS,
    assistant_model: Model | None = None,
    assistant_max_concurrent: int = DEFAULT_MAX_CONCURRENT,
    assistant_max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
    assistant_timeout_seconds: float = DEFAULT_RUN_TIMEOUT_SECONDS,
    assistant_retry_sleep: RetrySleep | None = None,
    assistant_recent_messages: int = RECENT_MESSAGE_LIMIT,
    assistant_summary_backlog: int = SUMMARY_BACKLOG,
    scheduler_autostart: bool = True,
    github_transport: GithubTransport | None = None,
) -> FastAPI:
    """Build the ASGI app. Tests pass a data directory, a clock, and short timeouts."""
    ensure_sqlite_threadsafety()
    resolved = settings or Settings()
    app_clock = clock or system_clock

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        app.state.hub.bind(loop)
        app.state.assistant.bind(loop)
        app.state.scheduler.bind(loop)
        warn_timezone_if_unset(app.state.settings)
        conn = open_common(app.state.settings.data_dir)
        try:
            from harness.services.llm_config import apply_saved

            apply_saved(app.state.settings, conn)
        finally:
            conn.close()
        try:
            yield
        finally:
            await app.state.scheduler.aclose()
            await app.state.assistant.aclose()
            await app.state.hub.aclose()

    app = FastAPI(
        title="Harness",
        version=__version__,
        description="课程项目管理后端",
        default_response_class=Utf8JSONResponse,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.clock = app_clock
    app.state.rate_limiter = LoginRateLimiter(app_clock)
    app.state.hub = EventHub()
    app.state.assistant = AssistantRunner(
        resolved,
        app_clock,
        app.state.hub,
        model=assistant_model,
        max_concurrent=assistant_max_concurrent,
        max_tool_rounds=assistant_max_tool_rounds,
        timeout_seconds=assistant_timeout_seconds,
        retry_sleep=assistant_retry_sleep,
        recent_messages=assistant_recent_messages,
        summary_backlog=assistant_summary_backlog,
    )
    app.state.scheduler = Scheduler(
        resolved,
        app_clock,
        app.state.hub,
        model=assistant_model,
        autostart=scheduler_autostart,
        retry_sleep=assistant_retry_sleep,
        github_transport=github_transport,
    )
    app.state.ws_auth_timeout = ws_auth_timeout
    app.state.ws_session_check_interval = ws_session_check_interval
    if resolved.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved.cors_origin_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    install_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(group_router)
    app.include_router(message_router)
    app.include_router(task_router)
    app.include_router(report_router)
    app.include_router(file_router)
    app.include_router(github_router)
    app.include_router(overview_router)
    app.include_router(admin_router)
    app.include_router(ws_router)
    app.include_router(dev_router)
    # Outermost: reject an oversized Content-Length before the body is read,
    # and attach security headers to every HTTP response and WebSocket accept.
    app.add_middleware(SecurityMiddleware, max_bytes=resolved.request_max_bytes)
    return app


def warn_timezone_if_unset(settings: Settings) -> None:
    """Print the required warning when ``HARNESS_TIMEZONE`` was not configured."""
    if settings.timezone_is_explicit:
        return
    print(
        "警告: 未设置 HARNESS_TIMEZONE，业务时区将使用 UTC。"
        "请在环境变量或 .env 中设置，例如 Asia/Shanghai。",
        file=sys.stderr,
    )
