"""Request-size limit and security headers. The body is not read to decide."""

import asyncio

from fastapi.testclient import TestClient
from tests.conftest import bearer
from tests.test_messages import _group, _register

from harness.api.security import SecurityMiddleware, too_large_message
from harness.app import create_app
from harness.config import Settings


def test_too_large_message_units() -> None:
    assert too_large_message(2 * 1024 * 1024) == "请求体超过大小上限（2MB）"
    assert too_large_message(32) == "请求体超过大小上限（32 字节）"


def test_health_and_errors_carry_security_headers(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    _assert_security_headers(health)
    denied = client.get("/api/me")
    assert denied.status_code == 401
    _assert_security_headers(denied)
    assert denied.headers["cache-control"] == "no-store"


def test_content_length_over_the_limit_is_413(clock, tmp_path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        request_max_bytes=32,
        _env_file=None,
    )
    app = create_app(settings, clock=clock.now, scheduler_autostart=False)
    body = b'{"username":"admin","password":"adminpass1"}'
    assert len(body) > 32
    with TestClient(app) as test_client:
        over = test_client.post(
            "/api/auth/login",
            content=body,
            headers={"content-type": "application/json"},
        )
        under = test_client.post(
            "/api/auth/login",
            content=b"x" * 32,
            headers={"content-type": "application/json"},
        )
    assert over.status_code == 413
    assert over.json() == {
        "error": {"code": "payload_too_large", "message": "请求体超过大小上限（32 字节）"}
    }
    _assert_security_headers(over)
    assert over.headers["cache-control"] == "no-store"
    assert under.status_code != 413


def test_download_keeps_a_single_nosniff(client: TestClient, admin: dict) -> None:
    group = _group(client, admin, "文件组")
    student = _register(client, group["invite_code"], "filesec", "文件学生")
    uploaded = client.post(
        f"/api/groups/{group['id']}/files",
        headers=bearer(student["token"]),
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    _assert_security_headers(uploaded)
    downloaded = client.get(
        f"/api/groups/{group['id']}/files/{uploaded.json()['id']}",
        headers=bearer(student["token"]),
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert "," not in downloaded.headers["x-content-type-options"]
    assert downloaded.headers["referrer-policy"] == "no-referrer"
    assert downloaded.headers["x-frame-options"] == "DENY"


def test_oversize_content_length_does_not_read_the_body() -> None:
    async def app(scope, receive, send):
        del scope, send
        await receive()
        raise AssertionError("app was called")

    sent = _run(
        SecurityMiddleware(app, max_bytes=8),
        _http_scope([(b"content-length", b"9")]),
    )
    assert sent[0]["status"] == 413
    assert sent[1]["body"]


def test_long_digit_string_is_rejected_without_reading_the_body() -> None:
    async def app(scope, receive, send):
        del scope, send
        await receive()
        raise AssertionError("app was called")

    sent = _run(
        SecurityMiddleware(app, max_bytes=8),
        _http_scope([(b"content-length", b"9" * 19)]),
    )
    assert sent[0]["status"] == 413


def test_leading_zeros_use_the_numeric_value() -> None:
    calls = {"receive": 0}

    async def app(scope, receive, send):
        del scope
        message = await receive()
        calls["receive"] += 1
        assert message["body"] == b"hi"
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b"hi", "more_body": False}

    allowed = _run(
        SecurityMiddleware(app, max_bytes=8),
        _http_scope([(b"content-length", b"0000000002")]),
        receive,
    )
    assert allowed[0]["status"] == 204
    assert calls["receive"] == 1

    async def blocked(scope, receive, send):
        del scope, send
        await receive()
        raise AssertionError("app was called")

    rejected = _run(
        SecurityMiddleware(blocked, max_bytes=8),
        _http_scope([(b"content-length", b"0000000009")]),
    )
    assert rejected[0]["status"] == 413


def test_missing_or_invalid_content_length_is_not_rejected_here() -> None:
    async def app(scope, receive, send):
        del scope, receive
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"x-content-type-options", b"nosniff")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    for headers in (
        [],
        [(b"content-length", b"abc")],
        [(b"content-length", b"")],
    ):
        sent = _run(SecurityMiddleware(app, max_bytes=8), _http_scope(headers))
        assert sent[0]["status"] == 200
        names = [name for name, _value in sent[0]["headers"]]
        assert names.count(b"x-content-type-options") == 1
        assert b"referrer-policy" in names
        assert b"x-frame-options" in names


def test_websocket_accept_includes_security_headers() -> None:
    async def app(scope, receive, send):
        del scope, receive
        await send({"type": "websocket.accept", "headers": []})

    sent = _run(SecurityMiddleware(app, max_bytes=8), {"type": "websocket", "headers": []})
    names = [name for name, _value in sent[0]["headers"]]
    assert b"x-content-type-options" in names
    assert b"referrer-policy" in names
    assert b"x-frame-options" in names


def _assert_security_headers(response) -> None:
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"


def _http_scope(headers: list[tuple[bytes, bytes]]) -> dict:
    return {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/api/auth/login",
        "raw_path": b"/api/auth/login",
        "query_string": b"",
        "headers": headers,
        "scheme": "http",
        "client": ("127.0.0.1", 9),
        "server": ("127.0.0.1", 8000),
    }


def _run(middleware: SecurityMiddleware, scope: dict, receive=None) -> list:
    sent: list = []

    async def send(message):
        sent.append(message)

    async def unread():
        raise AssertionError("body was read")

    asyncio.run(middleware(scope, receive or unread, send))
    return sent
