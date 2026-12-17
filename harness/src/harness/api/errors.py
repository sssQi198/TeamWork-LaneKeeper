"""Convert every error response into ``{"error": {"code", "message"}}``."""

import json
import logging

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from harness.errors import ApiError

logger = logging.getLogger(__name__)

_HTTP_ERRORS = {
    401: ("unauthorized", "未登录"),
    403: ("forbidden", "无权执行此操作"),
    404: ("not_found", "资源不存在"),
    405: ("method_not_allowed", "请求方法不被允许"),
    422: ("validation_error", "请求参数不正确"),
    429: ("rate_limited", "请求过于频繁"),
}


class Utf8JSONResponse(JSONResponse):
    """JSON responses that keep Chinese text readable."""

    def render(self, content: object) -> bytes:
        return json.dumps(content, ensure_ascii=False).encode("utf-8")


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def handle_api_error(_request, exc: ApiError) -> JSONResponse:
        return Utf8JSONResponse(
            status_code=exc.status_code,
            content=exc.to_body(),
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(_request, exc: RequestValidationError) -> JSONResponse:
        return Utf8JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": _validation_message(exc)}},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(_request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _HTTP_ERRORS.get(exc.status_code, ("http_error", "请求失败"))
        return Utf8JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": code, "message": message}},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return Utf8JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "服务器内部错误"}},
            headers={"Cache-Control": "no-store"},
        )


def _validation_message(exc: RequestValidationError) -> str:
    """Name the bad fields without echoing submitted values."""
    fields: list[str] = []
    for error in exc.errors():
        parts = [str(part) for part in error.get("loc", ()) if part != "body"]
        fields.append(".".join(parts) if parts else "请求体")
    if not fields:
        return "请求参数不正确"
    return "请求参数不正确：" + "、".join(dict.fromkeys(fields))
