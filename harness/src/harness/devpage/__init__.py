"""The single-file chat and task-board page mounted at ``/dev``."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["dev"])

_PAGE_PATH = Path(__file__).resolve().parent / "page.html"


@router.get("/dev", summary="群聊与任务看板测试页", response_class=HTMLResponse)
def dev_page() -> HTMLResponse:
    html = _PAGE_PATH.read_text(encoding="utf-8")
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})
