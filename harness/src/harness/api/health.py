"""Liveness endpoint. It does not check the database."""

from fastapi import APIRouter

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", summary="健康检查")
def health() -> dict[str, str]:
    return {"status": "ok"}
