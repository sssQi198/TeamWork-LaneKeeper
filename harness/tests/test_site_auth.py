"""Email login asks a stand-in website. These tests never open a real socket."""

import json
import logging
import re
import urllib.error
import urllib.request
from email.message import Message
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from tests.conftest import ADMIN_PASSWORD, assert_error, bearer

from harness.auth.passwords import verify_password
from harness.db.common import open_common
from harness.services.accounts import create_user, username_from_email, username_with_suffix
from harness.site_client import TIMEOUT_SECONDS, SiteUnavailable, post_json

ORIGIN = "http://site.test"
SITE_PASSWORD = "site-secret-pass"
_USERNAME = re.compile(r"^[a-z0-9_]{3,32}$")


class FakeSite:
    """Stand-in for POST /api/auth/login and /api/auth/register."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.login_status = 200
        self.register_status = 201
        self.name = "小明"
        self.role = "管理员"
        self.down = False
        self.login_raw: bytes | None = None

    def __call__(
        self,
        url: str,
        payload: dict[str, str],
        *,
        timeout: float = TIMEOUT_SECONDS,
    ) -> tuple[int, bytes]:
        host = urlsplit(url).hostname
        assert host == "site.test"
        assert "10.2.24.32" not in url
        self.calls.append({"url": url, "payload": dict(payload), "timeout": timeout})
        if self.down:
            raise SiteUnavailable()
        if url.endswith("/api/auth/login"):
            assert set(payload) == {"email", "password"}
            if self.login_raw is not None:
                return self.login_status, self.login_raw
            if self.login_status != 200:
                return self.login_status, b""
            return self.login_status, self._body(payload["email"], self.name)
        if url.endswith("/api/auth/register"):
            assert set(payload) == {"name", "email", "password", "role"}
            assert payload["role"] == "组员"
            if self.register_status == 409:
                return 409, b"{}"
            if self.register_status != 201:
                return self.register_status, b""
            return 201, self._body(payload["email"], payload["name"])
        raise AssertionError(url)

    def _body(self, email: str, name: str) -> bytes:
        return json.dumps(
            {
                "user": {
                    "id": "u-site",
                    "name": name,
                    "email": email,
                    "role": self.role,
                    "createdAt": "2026-01-01T00:00:00.000Z",
                }
            }
        ).encode()


def _install(monkeypatch, client, fake: FakeSite, *, origin: str = ORIGIN) -> None:
    client.app.state.settings.site_origin = origin
    monkeypatch.setattr("harness.site_client.post_json", fake)


def _accounts(client) -> list[dict]:
    conn = open_common(client.app.state.settings.data_dir)
    try:
        rows = conn.execute(
            """
            SELECT id, username, email, role, password_hash, disabled, display_name
            FROM users
            ORDER BY id
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _session_count(client, user_id: int) -> int:
    conn = open_common(client.app.state.settings.data_dir)
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def _login(client, email: str, password: str = SITE_PASSWORD, **extra):
    body = {"email": email, "password": password}
    body.update(extra)
    return client.post("/api/auth/login", json=body)


def test_email_login_creates_a_student_then_reuses_the_same_id(client, monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    first = _login(client, "  Student.One@Example.COM ")
    assert first.status_code == 200, first.text
    assert "set-cookie" not in {key.lower() for key in first.headers}
    assert SITE_PASSWORD not in first.text
    body = first.json()
    assert body["user"]["role"] == "student"
    assert body["user"]["role"] != "admin"
    assert fake.role == "管理员"
    assert body["user"]["username"] == "student_one"
    assert body["user"]["email"] == "student.one@example.com"
    assert body["user"]["display_name"] == "小明"
    assert _USERNAME.fullmatch(body["user"]["username"])
    token = body["token"]
    me = client.get("/api/me", headers=bearer(token))
    assert me.status_code == 200, me.text
    assert me.json()["user"]["email"] == "student.one@example.com"
    stored = _accounts(client)
    assert len(stored) == 1
    assert stored[0]["role"] == "student"
    assert verify_password(SITE_PASSWORD, stored[0]["password_hash"]) is False
    assert SITE_PASSWORD not in stored[0]["password_hash"]
    first_hash = stored[0]["password_hash"]
    user_id = stored[0]["id"]

    again = _login(client, "Student.One@Example.com")
    assert again.status_code == 200, again.text
    assert again.json()["user"]["id"] == user_id
    assert again.json()["token"] != token
    assert "set-cookie" not in {key.lower() for key in again.headers}
    stored = _accounts(client)
    assert len(stored) == 1
    assert stored[0]["id"] == user_id
    assert stored[0]["password_hash"] == first_hash
    assert stored[0]["role"] == "student"
    assert [call["url"] for call in fake.calls] == [
        f"{ORIGIN}/api/auth/login",
        f"{ORIGIN}/api/auth/login",
    ]
    assert {call["payload"]["email"] for call in fake.calls} == {"student.one@example.com"}
    assert all(call["timeout"] == 5.0 for call in fake.calls)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert SITE_PASSWORD not in logged


def test_wrong_site_password_does_not_create_a_user(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.login_status = 401
    _install(monkeypatch, client, fake)
    response = _login(client, "student.one@example.com")
    body = assert_error(response, 401, "invalid_credentials")
    assert body["error"]["message"] == "邮箱或口令不正确"
    assert _accounts(client) == []
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("kind", "code", "message"),
    [
        ("down", "site_unavailable", "网站账号暂时连不上"),
        ("html", "site_unavailable", "网站账号暂时连不上"),
        ("redirect", "site_unavailable", "网站账号暂时连不上"),
        ("unset", "site_unconfigured", "还没有接上网站账号"),
    ],
)
def test_site_problems_do_not_create_a_user(
    client, monkeypatch, caplog, kind, code, message
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSite()
    origin = ORIGIN
    if kind == "down":
        fake.down = True
    elif kind == "html":
        fake.login_raw = b"<html>not json"
    elif kind == "redirect":
        fake.login_status = 302
        fake.login_raw = b"<html>moved"
    elif kind == "unset":
        origin = ""
    _install(monkeypatch, client, fake, origin=origin)
    response = _login(client, "student.one@example.com")
    body = assert_error(response, 503, code)
    assert body["error"]["message"] == message
    assert SITE_PASSWORD not in response.text
    assert _accounts(client) == []
    if kind == "unset":
        assert fake.calls == []
    else:
        assert len(fake.calls) == 1
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert SITE_PASSWORD not in logged


def test_disabled_local_email_is_rejected(client, monkeypatch) -> None:
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    first = _login(client, "student.one@example.com")
    assert first.status_code == 200, first.text
    user_id = first.json()["user"]["id"]
    assert _session_count(client, user_id) == 1
    conn = open_common(client.app.state.settings.data_dir)
    try:
        conn.execute("UPDATE users SET disabled = 1 WHERE id = ?", (user_id,))
    finally:
        conn.close()
    rejected = _login(client, "student.one@example.com")
    body = assert_error(rejected, 401, "account_disabled")
    assert body["error"]["message"] == "账号已被禁用"
    stored = _accounts(client)
    assert len(stored) == 1
    assert stored[0]["id"] == user_id
    assert stored[0]["role"] == "student"
    assert stored[0]["disabled"] == 1
    assert _session_count(client, user_id) == 1
    assert len(fake.calls) == 2


def test_login_without_username_or_email_is_422(client) -> None:
    missing = client.post("/api/auth/login", json={"password": "password1"})
    body = assert_error(missing, 422, "validation_error")
    assert body["error"]["message"] == "需要提供用户名或邮箱"
    blank = client.post(
        "/api/auth/login",
        json={"username": "  ", "email": "", "password": "password1"},
    )
    body = assert_error(blank, 422, "validation_error")
    assert body["error"]["message"] == "需要提供用户名或邮箱"


def test_username_login_stays_local_when_the_site_is_configured(client, admin, monkeypatch) -> None:
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    assert response.json()["user"]["role"] == "admin"
    assert response.json()["user"]["email"] is None
    assert fake.calls == []


def test_email_wins_when_username_is_also_sent(client, admin, monkeypatch) -> None:
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    response = _login(
        client,
        "student.one@example.com",
        username="admin",
        password="not-the-admin-password",
    )
    assert response.status_code == 200, response.text
    user = response.json()["user"]
    assert user["role"] == "student"
    assert user["username"] == "student_one"
    assert user["username"] != "admin"
    assert fake.role == "管理员"
    stored = [row for row in _accounts(client) if row["email"] == "student.one@example.com"]
    assert len(stored) == 1
    assert verify_password("not-the-admin-password", stored[0]["password_hash"]) is False


def test_blank_site_name_uses_the_email(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.name = "   "
    _install(monkeypatch, client, fake)
    response = _login(client, "Blank.Name@Example.com")
    assert response.status_code == 200, response.text
    user = response.json()["user"]
    assert user["display_name"] == "blank.name@example.com"
    assert user["username"] == "blank_name"
    assert user["role"] == "student"


def test_short_local_part_and_conflicts(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.name = "甲"
    _install(monkeypatch, client, fake)
    first = _login(client, "a@b.co")
    assert first.status_code == 200, first.text
    assert first.json()["user"]["username"] == "user"
    second = _login(client, "ab@b.co")
    assert second.status_code == 200, second.text
    assert second.json()["user"]["username"] == "user_2"
    assert second.json()["user"]["id"] != first.json()["user"]["id"]
    assert second.json()["user"]["role"] == "student"


def test_conflicting_username_gets_a_numeric_suffix(client, monkeypatch) -> None:
    conn = open_common(client.app.state.settings.data_dir)
    try:
        create_user(
            conn,
            client.app.state.clock,
            username="student_one",
            password="localpass1",
            display_name="已有",
            role="student",
            allow_student=True,
        )
    finally:
        conn.close()
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    response = _login(client, "Student.One@Example.com")
    assert response.status_code == 200, response.text
    assert response.json()["user"]["username"] == "student_one_2"
    assert _USERNAME.fullmatch(response.json()["user"]["username"])
    assert len(response.json()["user"]["username"]) <= 32


def test_username_from_email_shape() -> None:
    assert username_from_email("Ab.C@Example.com") == "ab_c"
    assert username_from_email("a@b.co") == "user"
    assert username_from_email("!!@b.co") == "user"
    assert username_from_email("___@b.co") == "___"
    assert username_from_email(("A" * 40) + "@example.com") == "a" * 24
    assert username_with_suffix("user", 2) == "user_2"
    assert username_with_suffix("a" * 24, 2) == ("a" * 24) + "_2"
    longer = username_with_suffix("a" * 24, 10_000_000)
    assert longer == ("a" * 23) + "_10000000"
    assert len(longer) == 32
    assert _USERNAME.fullmatch(longer)


def test_register_with_email_creates_a_local_student(client, admin, monkeypatch) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "第一组"},
    )
    assert created.status_code == 201, created.text
    invite = created.json()["invite_code"]
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    response = client.post(
        "/api/auth/register",
        json={
            "username": "chosenname",
            "password": SITE_PASSWORD,
            "display_name": "小明",
            "email": "Student.One@Example.com",
            "invite_code": invite,
        },
    )
    assert response.status_code == 201, response.text
    assert "set-cookie" not in {key.lower() for key in response.headers}
    assert SITE_PASSWORD not in response.text
    user = response.json()["user"]
    assert user["username"] == "student_one"
    assert user["username"] != "chosenname"
    assert user["role"] == "student"
    assert user["email"] == "student.one@example.com"
    assert user["display_name"] == "小明"
    assert response.json()["group"]["id"] == created.json()["id"]
    assert len(fake.calls) == 1
    assert fake.calls[0]["url"] == f"{ORIGIN}/api/auth/register"
    assert fake.calls[0]["payload"]["name"] == "小明"
    assert fake.calls[0]["payload"]["role"] == "组员"
    assert fake.calls[0]["timeout"] == 5.0
    me = client.get("/api/me", headers=bearer(response.json()["token"]))
    assert me.json()["groups"][0]["id"] == created.json()["id"]
    stored = [row for row in _accounts(client) if row["email"] == "student.one@example.com"]
    assert len(stored) == 1
    assert stored[0]["role"] == "student"
    assert verify_password(SITE_PASSWORD, stored[0]["password_hash"]) is False


def test_register_conflict_with_wrong_password_does_not_create_a_user(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.register_status = 409
    fake.login_status = 401
    _install(monkeypatch, client, fake)
    response = client.post(
        "/api/auth/register",
        json={
            "username": "chosenname",
            "password": SITE_PASSWORD,
            "display_name": "小明",
            "email": "student.one@example.com",
        },
    )
    body = assert_error(response, 401, "invalid_credentials")
    assert body["error"]["message"] == "邮箱或口令不正确"
    assert _accounts(client) == []
    assert [urlsplit(call["url"]).path for call in fake.calls] == [
        "/api/auth/register",
        "/api/auth/login",
    ]
    assert fake.calls[0]["payload"]["password"] == SITE_PASSWORD
    assert fake.calls[1]["payload"]["password"] == SITE_PASSWORD
    assert fake.calls[0]["payload"]["role"] == "组员"


def test_register_conflict_with_the_right_password_creates_the_student(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.register_status = 409
    fake.name = "原先的名字"
    _install(monkeypatch, client, fake)
    response = client.post(
        "/api/auth/register",
        json={
            "username": "chosenname",
            "password": SITE_PASSWORD,
            "display_name": "新的名字",
            "email": "Student.One@Example.com",
        },
    )
    assert response.status_code == 201, response.text
    user = response.json()["user"]
    assert user["display_name"] == "原先的名字"
    assert user["username"] == "student_one"
    assert user["role"] == "student"
    assert fake.calls[0]["payload"]["name"] == "新的名字"
    assert fake.calls[0]["payload"]["role"] == "组员"
    assert urlsplit(fake.calls[1]["url"]).path == "/api/auth/login"
    stored = _accounts(client)
    assert len(stored) == 1
    assert verify_password(SITE_PASSWORD, stored[0]["password_hash"]) is False
    assert SITE_PASSWORD not in stored[0]["password_hash"]


def test_register_without_email_does_not_call_the_site(client, monkeypatch) -> None:
    fake = FakeSite()
    _install(monkeypatch, client, fake)
    response = client.post(
        "/api/auth/register",
        json={
            "username": "solo",
            "password": "studentpass1",
            "display_name": "独自",
        },
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["username"] == "solo"
    assert response.json()["user"]["email"] is None
    assert fake.calls == []
    stored = _accounts(client)
    assert len(stored) == 1
    assert verify_password("studentpass1", stored[0]["password_hash"]) is True


def test_register_email_when_the_site_is_unconfigured(client, monkeypatch) -> None:
    fake = FakeSite()
    _install(monkeypatch, client, fake, origin="")
    response = client.post(
        "/api/auth/register",
        json={
            "username": "chosenname",
            "password": SITE_PASSWORD,
            "display_name": "小明",
            "email": "student.one@example.com",
        },
    )
    body = assert_error(response, 503, "site_unconfigured")
    assert body["error"]["message"] == "还没有接上网站账号"
    assert fake.calls == []
    assert _accounts(client) == []


def test_email_login_is_rate_limited_without_creating_a_user(client, monkeypatch) -> None:
    fake = FakeSite()
    fake.login_status = 401
    _install(monkeypatch, client, fake)
    for _ in range(5):
        assert_error(_login(client, "student.one@example.com"), 401, "invalid_credentials")
    assert len(fake.calls) == 5
    assert_error(_login(client, "Student.One@Example.com"), 429, "rate_limited")
    assert len(fake.calls) == 5
    assert _accounts(client) == []


def test_dev_login_form_submits_email(client) -> None:
    page = client.get("/dev")
    assert page.status_code == 200
    html = page.text
    assert 'type="email"' in html
    assert 'autocomplete="email"' in html
    assert "邮箱" in html
    assert "me.user.email" in html
    assert 'id="username"' not in html
    assert "username:" not in html


def test_post_json_times_out_without_logging_the_password(monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    seen: dict = {}

    class FakeOpener:
        def open(self, request, timeout=None):
            seen["timeout"] = timeout
            seen["data"] = request.data
            seen["cookie"] = request.has_header("Cookie")
            seen["content_type"] = request.get_header("Content-type")
            raise urllib.error.URLError("timed out")

    def build_opener(*handlers):
        seen["handlers"] = handlers
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    with pytest.raises(SiteUnavailable) as caught:
        post_json(
            f"{ORIGIN}/api/auth/login",
            {"email": "a@b.co", "password": SITE_PASSWORD},
        )
    assert seen["timeout"] == 5.0
    assert seen["cookie"] is False
    assert seen["content_type"].startswith("application/json")
    assert SITE_PASSWORD.encode() in seen["data"]
    assert SITE_PASSWORD not in str(caught.value)
    handler = seen["handlers"][0]
    request = urllib.request.Request(f"{ORIGIN}/api/auth/login", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as redirected:
        handler().redirect_request(
            request,
            BytesIO(b""),
            302,
            "Found",
            Message(),
            "http://evil.test/steal",
        )
    assert redirected.value.code == 302
    assert "evil.test" not in str(redirected.value.url)
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert SITE_PASSWORD not in logged


def test_post_json_does_not_return_or_log_site_cookies(monkeypatch, caplog) -> None:
    caplog.set_level(logging.DEBUG)

    class FakeOpener:
        def open(self, request, timeout=None):
            headers = Message()
            headers["Set-Cookie"] = "sid=session-cookie-value"
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                headers,
                BytesIO(b'{"error":"no"}'),
            )

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    status, raw = post_json(
        f"{ORIGIN}/api/auth/login",
        {"email": "a@b.co", "password": SITE_PASSWORD},
    )
    assert status == 401
    assert b"session-cookie-value" not in raw
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "session-cookie-value" not in logged
    assert SITE_PASSWORD not in logged
