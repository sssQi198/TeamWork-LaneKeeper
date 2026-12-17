"""Staff overview. Students are rejected by ``require_overview``."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends

from harness.api.deps import AuthContext, get_clock, get_common_db, get_settings, require_overview
from harness.config import Settings
from harness.services.overview import build_overview
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["overview"])


@router.get("/overview", summary="教职总览")
def get_overview(
    _user: Annotated[AuthContext, Depends(require_overview)],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> dict:
    return build_overview(conn, settings.data_dir, settings, clock)
