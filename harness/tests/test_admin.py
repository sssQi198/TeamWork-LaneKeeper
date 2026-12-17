"""Admin user management, including immediate session invalidation."""

import hashlib

from tests.conftest import assert_error, bearer

from harness.db.common import open_common


def test_admin_user_management(client, admin) -> None:
    headers = bearer(admin["token"])
    assert_error(client.get("/api/admin/users"), 401, "unauthorized")
    assert_error(
        client.post(
            "/api/admin/users",
            json={
                "username": "teacher1",
                "password": "teacherpass1",
                "display_name": "老师",
                "role": "teacher",
            },
        ),
        401,
        "unauthorized",
    )

    created = client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "username": "Teacher",
            "password": "teacherpass1",
            "display_name": "老师",
            "role": "teacher",
        },
    )
    assert created.status_code == 201, created.text
    teacher = created.json()["user"]
    assert teacher["username"] == "teacher"
    assert teacher["role"] == "teacher"
    assert "password_hash" not in created.text

    logged_in = client.post(
        "/api/auth/login",
        json={"username": "teacher", "password": "teacherpass1"},
    )
    teacher_token = logged_in.json()["token"]
    teacher_headers = bearer(teacher_token)
    assert_error(client.get("/api/admin/users", headers=teacher_headers), 403, "forbidden")
    assert_error(
        client.post(
            "/api/admin/users",
            headers=teacher_headers,
            json={
                "username": "ta1",
                "password": "teacherpass1",
                "display_name": "助教",
                "role": "ta",
            },
        ),
        403,
        "forbidden",
    )

    group = client.post("/api/groups", headers=teacher_headers, json={"name": "一组"})
    assert group.status_code == 201, group.text
    student = client.post(
        "/api/auth/register",
        json={
            "username": "alice",
            "password": "studentpass1",
            "display_name": "爱丽丝",
            "invite_code": group.json()["invite_code"],
        },
    )
    student_headers = bearer(student.json()["token"])
    assert_error(client.get("/api/admin/users", headers=student_headers), 403, "forbidden")
    assert_error(
        client.patch(
            f"/api/admin/users/{teacher['id']}",
            headers=student_headers,
            json={"disabled": True},
        ),
        403,
        "forbidden",
    )

    listing = client.get("/api/admin/users", headers=headers)
    assert listing.status_code == 200, listing.text
    usernames = [item["username"] for item in listing.json()["users"]]
    assert usernames == ["admin", "teacher", "alice"]
    conn = open_common(client.app.state.settings.data_dir)
    try:
        stored = conn.execute(
            "SELECT password_hash FROM users WHERE username = 'teacher'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert stored not in listing.text
    assert "password_hash" not in listing.text
    assert "scrypt$" not in listing.text
    digest = hashlib.sha256(teacher_token.encode()).hexdigest()
    assert digest not in listing.text
    assert teacher_token not in listing.text

    assert_error(
        client.post(
            "/api/admin/users",
            headers=headers,
            json={
                "username": "teacher",
                "password": "teacherpass1",
                "display_name": "重复",
                "role": "ta",
            },
        ),
        422,
        "username_taken",
    )
    assert_error(
        client.post(
            "/api/admin/users",
            headers=headers,
            json={
                "username": "pupil",
                "password": "short",
                "display_name": "学生",
                "role": "student",
            },
        ),
        422,
        "password_too_short",
    )
    assert_error(
        client.post(
            "/api/admin/users",
            headers=headers,
            json={
                "username": "pupil",
                "password": "studentpass1",
                "display_name": "学生",
                "role": "student",
            },
        ),
        422,
        "invalid_role",
    )
    assert_error(
        client.patch("/api/admin/users/9999", headers=headers, json={"disabled": True}),
        404,
        "not_found",
    )
    assert_error(
        client.patch(
            f"/api/admin/users/{admin['user']['id']}",
            headers=headers,
            json={"disabled": True},
        ),
        422,
        "cannot_disable_self",
    )
    assert_error(
        client.patch(
            f"/api/admin/users/{admin['user']['id']}",
            headers=headers,
            json={"role": "teacher"},
        ),
        422,
        "cannot_change_own_role",
    )
    assert_error(
        client.patch(f"/api/admin/users/{teacher['id']}", headers=headers, json={}),
        422,
        "validation_error",
    )

    demoted = client.patch(
        f"/api/admin/users/{teacher['id']}",
        headers=headers,
        json={"role": "ta"},
    )
    assert demoted.json()["user"]["role"] == "ta"
    created_as_ta = client.post(
        "/api/groups",
        headers=teacher_headers,
        json={"name": "第二组"},
    )
    assert created_as_ta.status_code == 201, created_as_ta.text
    assert created_as_ta.json()["members"] == []
    assert created_as_ta.json()["created_by"] == teacher["id"]
    assert client.get("/api/groups", headers=teacher_headers).status_code == 200

    disabled = client.patch(
        f"/api/admin/users/{teacher['id']}",
        headers=headers,
        json={"disabled": True},
    )
    assert disabled.json()["user"]["disabled"] is True
    assert_error(client.get("/api/me", headers=teacher_headers), 401, "account_disabled")
    assert_error(
        client.post("/api/auth/login", json={"username": "teacher", "password": "teacherpass1"}),
        401,
        "account_disabled",
    )

    enabled = client.patch(
        f"/api/admin/users/{teacher['id']}",
        headers=headers,
        json={"disabled": False, "password": "resetpass1"},
    )
    assert enabled.json()["user"]["disabled"] is False
    assert_error(client.get("/api/me", headers=teacher_headers), 401, "unauthorized")
    assert_error(
        client.post("/api/auth/login", json={"username": "teacher", "password": "teacherpass1"}),
        401,
        "invalid_credentials",
    )
    reset = client.post(
        "/api/auth/login",
        json={"username": "teacher", "password": "resetpass1"},
    )
    assert reset.status_code == 200, reset.text


def test_cors_allows_only_configured_origins(tmp_path, clock) -> None:
    from fastapi.testclient import TestClient

    from harness.app import create_app
    from harness.config import Settings

    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        cors_origins="http://localhost:5173",
        _env_file=None,
    )
    with TestClient(create_app(settings, clock=clock.now, scheduler_autostart=False)) as client:
        response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        blocked = client.get("/api/health", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in blocked.headers
