"""Request-size limit and security headers for every HTTP response.

The size check looks only at ``Content-Length``. This middleware does not
read the body. A missing or non-numeric length is left for the rest of the
stack. File uploads still stop at ``Settings.file_max_bytes`` while the
upload is copied.
"""

import json

# After leading zeros are stripped, a longer digit string cannot fit in the
# configured maximum (at most 110MB, which is 9 digits).
_MAX_CONTENT_LENGTH_DIGITS = 18

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
)

PAYLOAD_TOO_LARGE = "payload_too_large"


def too_large_message(max_bytes: int) -> str:
    """Chinese explanation of the configured request-size limit."""
    if max_bytes % (1024 * 1024) == 0:
        shown = f"{max_bytes // (1024 * 1024)}MB"
    else:
        shown = f"{max_bytes} 字节"
    return f"请求体超过大小上限（{shown}）"


class SecurityMiddleware:
    """Reject an oversized ``Content-Length`` and attach the security headers."""

    def __init__(self, app, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http":
            if _content_length_too_large(scope, self.max_bytes):
                await _send_too_large(send, self.max_bytes)
                return
            await self.app(scope, receive, _with_security_headers(send))
            return
        if scope["type"] == "websocket":
            await self.app(scope, receive, _with_security_headers(send))
            return
        await self.app(scope, receive, send)


def _with_security_headers(send):
    async def send_with_headers(message):
        if message["type"] in {"http.response.start", "websocket.accept"}:
            headers = _merge_security_headers(list(message.get("headers") or []))
            message = {**message, "headers": headers}
        await send(message)

    return send_with_headers


def _merge_security_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Add each security header that is not already present.

    Download responses already set ``X-Content-Type-Options``. Leaving that
    value in place keeps a single ``nosniff``.
    """
    present = {name.lower() for name, _value in headers}
    merged = list(headers)
    for name, value in SECURITY_HEADERS:
        if name not in present:
            merged.append((name, value))
            present.add(name)
    return merged


def _content_length_too_large(scope, max_bytes: int) -> bool:
    """True when any ``Content-Length`` value is above ``max_bytes``.

    Non-numeric values are ignored. The body is not inspected.
    """
    for name, value in scope.get("headers") or ():
        if not isinstance(name, (bytes, bytearray)) or name.lower() != b"content-length":
            continue
        if not isinstance(value, (bytes, bytearray)):
            continue
        text = bytes(value).strip()
        if not text.isdigit():
            continue
        digits = text.lstrip(b"0") or b"0"
        if len(digits) > _MAX_CONTENT_LENGTH_DIGITS or int(digits) > max_bytes:
            return True
    return False


async def _send_too_large(send, max_bytes: int) -> None:
    body = json.dumps(
        {"error": {"code": PAYLOAD_TOO_LARGE, "message": too_large_message(max_bytes)}},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = _merge_security_headers(
        [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ]
    )
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": body, "more_body": False})
