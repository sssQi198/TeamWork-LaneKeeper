"""Register, login, logout, profile, and session expiry."""

import hashlib
import logging

from tests.conftest import ADMIN_PASSWORD, assert_error, bearer

from harness.db.common import open_common

HTTP_ROUTES = {
    ("/api/health", "get"),
    ("/api/auth/register", "post"),
    ("/api/auth/login", "post"),
    ("/api/auth/logout", "post"),
    ("/api/me", "get"),
    ("/api/me", "patch"),
    ("/api/groups", "get"),
    ("/api/groups", "post"),
    ("/api/groups/join", "post"),
    ("/api/groups/{gid}", "get"),
    ("/api/groups/{gid}", "patch"),
    ("/api/groups/{gid}/invite-code/regenerate", "post"),
    ("/api/groups/{gid}/leave", "post"),
    ("/api/groups/{gid}/members/{user_id}", "delete"),
    ("/api/groups/{gid}/messages", "get"),
    ("/api/groups/{gid}/messages", "post"),
    ("/api/groups/{gid}/tasks", "get"),
    ("/api/groups/{gid}/tasks", "post"),
    ("/api/groups/{gid}/tasks/{tid}", "get"),
    ("/api/groups/{gid}/tasks/{tid}", "patch"),
    ("/api/groups/{gid}/tasks/{tid}", "delete"),
    ("/api/groups/{gid}/tasks/{tid}/status", "patch"),
    ("/api/groups/{gid}/reports", "get"),
    ("/api/groups/{gid}/reports", "post"),
    ("/api/groups/{gid}/reports/{report_id}", "get"),
    ("/api/groups/{gid}/files", "get"),
    ("/api/groups/{gid}/files", "post"),
    ("/api/groups/{gid}/files/{file_id}", "get"),
    ("/api/groups/{gid}/files/{file_id}", "delete"),
    ("/api/groups/{gid}/github", "get"),
    ("/api/groups/{gid}/github", "put"),
    ("/api/groups/{gid}/github/events", "get"),
    ("/api/admin/users", "get"),
    ("/api/admin/users", "post"),
    ("/api/admin/users/{id}", "patch"),
    ("/api/overview", "get"),
    ("/api/admin/groups/{gid}", "patch"),
    ("/api/admin/groups/{gid}", "delete"),
    ("/api/admin/groups/{gid}/export", "get"),
    ("/api/admin/usage", "get"),
    ("/api/admin/llm", "get"),
    ("/api/admin/llm", "patch"),
    ("/dev", "get"),
}


def test_only_expected_routes_are_registered(client) -> None:
    spec = client.get("/openapi.json").json()
    found = set()
    for path, methods in spec["paths"].items():
        for method in methods:
            if method in {"get", "post", "patch", "delete", "put"}:
                found.add((path, method))
    assert found == HTTP_ROUTES
    socket_paths: set[str] = set()
    for route in client.app.routes:
        router = getattr(route, "original_router", None)
        if router is None:
            continue
        for item in router.routes:
            if type(item).__name__ == "APIWebSocketRoute":
                socket_paths.add(item.path)
    assert socket_paths == {"/ws/groups/{gid}"}


def test_health_and_framework_errors_use_the_error_shape(client) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert_error(client.get("/api/does-not-exist"), 404, "not_found")
    assert_error(client.post("/api/health"), 405, "method_not_allowed")
    response = client.post("/api/auth/login", json={"username": "a", "password": 123456789})
    body = assert_error(response, 422, "validation_error")
    assert "123456789" not in response.text
    assert "password" in body["error"]["message"]


def test_register_login_logout_and_me(client, admin) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "第一组"},
    )
    assert created.status_code == 201, created.text
    invite = created.json()["invite_code"]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": "Alice",
            "password": "studentpass1",
            "display_name": "爱丽丝",
            "invite_code": invite.lower(),
        },
    )
    assert registered.status_code == 201, registered.text
    payload = registered.json()
    assert payload["user"]["username"] == "alice"
    assert payload["user"]["role"] == "student"
    assert payload["user"]["display_name"] == "爱丽丝"
    assert "invite_code" not in payload["group"]
    assert payload["group"]["id"] == created.json()["id"]
    assert "password_hash" not in registered.text
    assert "scrypt$" not in registered.text
    token = payload["token"]
    digest = hashlib.sha256(token.encode()).hexdigest()
    assert digest not in registered.text

    me = client.get("/api/me", headers=bearer(token))
    assert me.status_code == 200, me.text
    assert me.json()["user"]["username"] == "alice"
    assert me.json()["groups"][0]["id"] == created.json()["id"]
    assert me.json()["groups"][0]["invite_code"] == invite
    assert token not in me.text
    assert digest not in me.text

    again = client.post(
        "/api/auth/login",
        json={"username": "ALICE", "password": "studentpass1"},
    )
    assert again.status_code == 200, again.text
    second = again.json()["token"]
    assert second != token

    logged_out = client.post("/api/auth/logout", headers=bearer(token))
    assert logged_out.json() == {"ok": True}
    assert_error(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")
    assert client.get("/api/me", headers=bearer(second)).status_code == 200

    conn = open_common(client.app.state.settings.data_dir)
    try:
        stored = conn.execute(
            "SELECT token_hash FROM sessions WHERE token_hash = ?",
            (hashlib.sha256(second.encode()).hexdigest(),),
        ).fetchone()
        assert stored is not None
        raw = conn.execute(
            "SELECT 1 FROM sessions WHERE token_hash = ?",
            (second,),
        ).fetchone()
        assert raw is None
        password_hash = conn.execute(
            "SELECT password_hash FROM users WHERE username = 'alice'"
        ).fetchone()[0]
        assert password_hash.startswith("scrypt$")
        assert "studentpass1" not in password_hash
    finally:
        conn.close()


def test_register_without_invite_creates_only_an_account(client) -> None:
    omitted = client.post(
        "/api/auth/register",
        json={
            "username": "solo",
            "password": "studentpass1",
            "display_name": "独自",
        },
    )
    assert omitted.status_code == 201, omitted.text
    body = omitted.json()
    assert "group" not in body
    assert body["user"]["username"] == "solo"
    assert body["user"]["role"] == "student"
    me = client.get("/api/me", headers=bearer(body["token"]))
    assert me.status_code == 200, me.text
    assert me.json()["groups"] == []

    blank = client.post(
        "/api/auth/register",
        json={
            "username": "blank",
            "password": "studentpass1",
            "display_name": "空白",
            "invite_code": "",
        },
    )
    assert blank.status_code == 201, blank.text
    assert "group" not in blank.json()
    blank_me = client.get("/api/me", headers=bearer(blank.json()["token"]))
    assert blank_me.json()["groups"] == []


def test_register_failure_codes(client, admin) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "第一组"},
    )
    invite = created.json()["invite_code"]
    assert_error(
        client.post(
            "/api/auth/register",
            json={
                "username": "alice",
                "password": "short",
                "display_name": "爱丽丝",
                "invite_code": invite,
            },
        ),
        422,
        "password_too_short",
    )
    assert_error(
        client.post(
            "/api/auth/register",
            json={
                "username": "alice",
                "password": "studentpass1",
                "display_name": "爱丽丝",
                "invite_code": "NOPE",
            },
        ),
        422,
        "invalid_invite_code",
    )
    assert_error(
        client.post(
            "/api/auth/register",
            json={
                "username": "alice",
                "password": "studentpass1",
                "display_name": "爱丽丝",
                "invite_code": "ABCD234567",
            },
        ),
        422,
        "invalid_invite_code",
    )
    ok = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "studentpass1",
            "display_name": "爱丽丝",
            "invite_code": invite,
        },
    )
    assert ok.status_code == 201, ok.text
    duplicate = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "studentpass1",
            "display_name": "另一个",
            "invite_code": invite,
        },
    )
    assert_error(duplicate, 422, "username_taken")
    assert_error(
        client.post(
            "/api/auth/register",
            json={
                "username": "bad name",
                "password": "studentpass1",
                "display_name": "甲",
                "invite_code": invite,
            },
        ),
        422,
        "invalid_username",
    )
    extra = client.post(
        "/api/auth/register",
        json={
            "username": "bob",
            "password": "studentpass1",
            "display_name": "鲍勃",
            "invite_code": invite,
            "role": "admin",
        },
    )
    assert_error(extra, 422, "validation_error")


def test_login_failures_logout_and_rate_limit(client, admin, clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    assert_error(client.post("/api/auth/logout"), 401, "unauthorized")
    assert_error(
        client.post("/api/auth/login", json={"username": "admin", "password": "wrong-pass"}),
        401,
        "invalid_credentials",
    )
    assert_error(
        client.post(
            "/api/auth/login",
            json={"username": "admin' OR '1'='1", "password": "wrong-pass"},
        ),
        401,
        "invalid_credentials",
    )
    missing = client.post("/api/auth/login", json={"username": "ghost"})
    assert_error(missing, 422, "validation_error")
    for _ in range(4):
        assert_error(
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "wrong-pass"},
            ),
            401,
            "invalid_credentials",
        )
    assert_error(
        client.post("/api/auth/login", json={"username": "admin", "password": "wrong-pass"}),
        429,
        "rate_limited",
    )
    other = client.post(
        "/api/auth/login",
        json={"username": "someone-else", "password": "wrong-pass"},
    )
    assert_error(other, 401, "invalid_credentials")
    clock.advance(minutes=10)
    assert_error(
        client.post("/api/auth/login", json={"username": "admin", "password": "wrong-pass"}),
        401,
        "invalid_credentials",
    )
    recovered = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert recovered.status_code == 200, recovered.text
    text = "\n".join(
        record.getMessage() for record in caplog.records if record.name.startswith("harness")
    )
    assert ADMIN_PASSWORD not in text
    assert "wrong-pass" not in text
    assert "scrypt$" not in text
    assert recovered.json()["token"] not in text


def test_session_expires_without_sleeping(client, admin, clock) -> None:
    token = admin["token"]
    clock.advance(days=30, seconds=-1)
    assert client.get("/api/me", headers=bearer(token)).status_code == 200
    clock.advance(seconds=1)
    assert_error(client.get("/api/me", headers=bearer(token)), 401, "unauthorized")


def test_patch_me(client, admin) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "第一组"},
    )
    invite = created.json()["invite_code"]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "studentpass1",
            "display_name": "爱丽丝",
            "invite_code": invite,
        },
    )
    token = registered.json()["token"]
    headers = bearer(token)
    renamed = client.patch("/api/me", headers=headers, json={"display_name": "小爱"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["display_name"] == "小爱"
    assert client.get("/api/me", headers=headers).json()["user"]["display_name"] == "小爱"

    github = client.patch("/api/me", headers=headers, json={"github_login": "alice-dev"})
    assert github.json()["github_login"] == "alice-dev"
    cleared = client.patch("/api/me", headers=headers, json={"github_login": None})
    assert cleared.json()["github_login"] is None
    assert_error(
        client.patch("/api/me", headers=headers, json={"github_login": "-bad"}),
        422,
        "invalid_github_login",
    )
    assert_error(client.patch("/api/me", headers=headers, json={}), 422, "validation_error")
    assert_error(
        client.patch("/api/me", headers=headers, json={"password": "newpass123"}),
        422,
        "current_password_required",
    )
    assert_error(
        client.patch(
            "/api/me",
            headers=headers,
            json={"password": "newpass123", "current_password": "nope-nope"},
        ),
        422,
        "invalid_current_password",
    )
    changed = client.patch(
        "/api/me",
        headers=headers,
        json={"password": "short", "current_password": "studentpass1"},
    )
    assert_error(changed, 422, "password_too_short")

    other = client.post(
        "/api/auth/login",
        json={"username": "alice", "password": "studentpass1"},
    )
    other_token = other.json()["token"]
    updated = client.patch(
        "/api/me",
        headers=headers,
        json={"password": "newpass123", "current_password": "studentpass1"},
    )
    assert updated.status_code == 200, updated.text
    assert "password_hash" not in updated.text
    assert client.get("/api/me", headers=headers).status_code == 200
    assert_error(client.get("/api/me", headers=bearer(other_token)), 401, "unauthorized")
    assert_error(
        client.post("/api/auth/login", json={"username": "alice", "password": "studentpass1"}),
        401,
        "invalid_credentials",
    )
    relogin = client.post(
        "/api/auth/login",
        json={"username": "alice", "password": "newpass123"},
    )
    assert relogin.status_code == 200, relogin.text
    assert_error(client.patch("/api/me", json={"display_name": "无人"}), 401, "unauthorized")
    assert_error(
        client.get("/api/me", headers={"Authorization": "Bearer not-a-real-token"}),
        401,
        "unauthorized",
    )


def test_login_rejects_overlong_fields_without_echoing_them(client) -> None:
    username = "a" * 1000
    password = "p" * 200
    rejected = client.post(
        "/api/auth/login",
        json={"username": username, "password": "password1"},
    )
    body = assert_error(rejected, 422, "validation_error")
    assert username not in rejected.text
    assert "username" in body["error"]["message"]
    rejected = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": password},
    )
    body = assert_error(rejected, 422, "validation_error")
    assert password not in rejected.text
    assert "password" in body["error"]["message"]


def test_display_names_reject_controls_but_allow_zwj_emoji(client, admin) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "姓名"},
    )
    assert created.status_code == 201, created.text
    invite = created.json()["invite_code"]
    emoji = "同学\U0001f469\u200d\U0001f4bb"
    accepted = client.post(
        "/api/auth/register",
        json={
            "username": "emoji1",
            "password": "studentpass1",
            "display_name": emoji,
            "invite_code": invite,
        },
    )
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["user"]["display_name"] == emoji
    for bad in ("abc\u202edcba", "\u200b\u200b", "a\x7f b"):
        rejected = client.post(
            "/api/auth/register",
            json={
                "username": "badname1",
                "password": "studentpass1",
                "display_name": bad,
                "invite_code": invite,
            },
        )
        body = assert_error(rejected, 422, "invalid_display_name")
        assert bad not in body["error"]["message"]
