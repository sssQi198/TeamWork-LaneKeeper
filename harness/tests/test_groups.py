"""Group CRUD, invites, membership, and who is allowed to see a code."""

from tests.conftest import assert_error, bearer


def _staff(client, admin, username: str, role: str) -> dict:
    created = client.post(
        "/api/admin/users",
        headers=bearer(admin["token"]),
        json={
            "username": username,
            "password": "teacherpass1",
            "display_name": username,
            "role": role,
        },
    )
    assert created.status_code == 201, created.text
    logged_in = client.post(
        "/api/auth/login",
        json={"username": username, "password": "teacherpass1"},
    )
    assert logged_in.status_code == 200, logged_in.text
    return logged_in.json()


def _register(client, invite: str, username: str) -> dict:
    response = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": "studentpass1",
            "display_name": username,
            "invite_code": invite,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_group_lifecycle(client, admin, settings, clock) -> None:
    headers = bearer(admin["token"])
    assert_error(client.post("/api/groups", json={"name": "无人"}), 401, "unauthorized")
    assert_error(
        client.post("/api/groups", headers=headers, json={"name": "  "}),
        422,
        "invalid_group_name",
    )
    assert_error(client.get("/api/groups"), 401, "unauthorized")

    created = client.post("/api/groups", headers=headers, json={"name": " 第一组 "})
    assert created.status_code == 201, created.text
    group = created.json()
    assert group["name"] == "第一组"
    assert group["archived"] is False
    assert group["daily_token_limit"] is None
    assert group["created_by"] == admin["user"]["id"]
    assert group["members"] == []
    assert group["invite_code"]
    gid = group["id"]
    invite = group["invite_code"]
    directory = settings.data_dir / "groups" / gid
    assert directory.is_dir()
    assert (directory / "files").is_dir()
    assert (directory / "group.db").is_file()

    listing = client.get("/api/groups", headers=headers)
    assert listing.status_code == 200
    assert listing.json()["groups"][0]["invite_code"] == invite

    detail = client.get(f"/api/groups/{gid}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["invite_code"] == invite

    student = _register(client, invite, "alice")
    student_headers = bearer(student["token"])
    own = client.get(f"/api/groups/{gid}", headers=student_headers)
    assert own.status_code == 200, own.text
    assert own.json()["invite_code"] == invite
    assert own.json()["members"][0]["username"] == "alice"
    assert "password_hash" not in own.text
    listed = client.get("/api/groups", headers=student_headers)
    assert [item["id"] for item in listed.json()["groups"]] == [gid]
    assert listed.json()["groups"][0]["invite_code"] == invite

    clock.advance(seconds=1)
    second = client.post("/api/groups", headers=headers, json={"name": "第二组"})
    assert second.status_code == 201, second.text
    other_id = second.json()["id"]
    assert_error(client.get(f"/api/groups/{other_id}", headers=student_headers), 403, "forbidden")
    assert invite not in client.get(f"/api/groups/{other_id}", headers=student_headers).text

    joined = client.post(
        "/api/groups/join",
        headers=student_headers,
        json={"invite_code": second.json()["invite_code"]},
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["invite_code"] == second.json()["invite_code"]
    assert_error(
        client.post(
            "/api/groups/join",
            headers=student_headers,
            json={"invite_code": second.json()["invite_code"]},
        ),
        422,
        "already_member",
    )
    assert_error(
        client.post(
            "/api/groups/join",
            headers=student_headers,
            json={"invite_code": "ZZZZZZZZZZ"},
        ),
        422,
        "invalid_invite_code",
    )
    assert_error(client.post("/api/groups/join", json={"invite_code": invite}), 401, "unauthorized")
    listed = client.get("/api/groups", headers=student_headers).json()["groups"]
    ids = [item["id"] for item in listed]
    assert ids == [gid, other_id]

    renamed = client.patch(
        f"/api/groups/{gid}",
        headers=headers,
        json={"name": "改名", "archived": True},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "改名"
    assert renamed.json()["archived"] is True
    assert_error(
        client.patch(f"/api/groups/{gid}", headers=headers, json={}),
        422,
        "validation_error",
    )
    assert_error(
        client.post(
            "/api/auth/register",
            json={
                "username": "late",
                "password": "studentpass1",
                "display_name": "迟到",
                "invite_code": invite,
            },
        ),
        422,
        "group_archived",
    )
    bob = _register(client, second.json()["invite_code"], "bob")
    assert_error(
        client.post(
            "/api/groups/join",
            headers=bearer(bob["token"]),
            json={"invite_code": invite},
        ),
        422,
        "group_archived",
    )
    assert client.get(f"/api/groups/{gid}", headers=student_headers).status_code == 200

    opened = client.patch(f"/api/groups/{gid}", headers=headers, json={"archived": False})
    assert opened.json()["archived"] is False
    regenerated = client.post(f"/api/groups/{gid}/invite-code/regenerate", headers=headers)
    assert regenerated.status_code == 200, regenerated.text
    new_code = regenerated.json()["invite_code"]
    assert new_code != invite
    assert_error(
        client.post(
            "/api/groups/join",
            headers=bearer(bob["token"]),
            json={"invite_code": invite},
        ),
        422,
        "invalid_invite_code",
    )
    carol = _register(client, new_code, "carol")
    assert carol["group"]["id"] == gid

    removed = client.delete(
        f"/api/groups/{gid}/members/{student['user']['id']}",
        headers=headers,
    )
    assert removed.json() == {"ok": True}
    assert_error(client.get(f"/api/groups/{gid}", headers=student_headers), 403, "forbidden")
    assert_error(
        client.delete(f"/api/groups/{gid}/members/{student['user']['id']}", headers=headers),
        404,
        "not_found",
    )
    assert_error(
        client.delete(f"/api/groups/{gid}/members/9999", headers=headers),
        404,
        "not_found",
    )
    still = client.get("/api/groups", headers=student_headers)
    assert [item["id"] for item in still.json()["groups"]] == [other_id]


def test_staff_roles_and_missing_groups(client, admin) -> None:
    teacher = _staff(client, admin, "teacher1", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    created = client.post(
        "/api/groups",
        headers=bearer(teacher["token"]),
        json={"name": "老师的组"},
    )
    assert created.status_code == 201, created.text
    gid = created.json()["id"]
    invite = created.json()["invite_code"]

    ta_created = client.post(
        "/api/groups",
        headers=bearer(ta["token"]),
        json={"name": "助教组"},
    )
    assert ta_created.status_code == 201, ta_created.text
    assert ta_created.json()["members"] == []
    assert ta_created.json()["created_by"] == ta["user"]["id"]
    ta_view = client.get(f"/api/groups/{gid}", headers=bearer(ta["token"]))
    assert ta_view.status_code == 200, ta_view.text
    assert ta_view.json()["invite_code"] == invite
    ta_list = client.get("/api/groups", headers=bearer(ta["token"]))
    assert gid in [item["id"] for item in ta_list.json()["groups"]]
    assert all(item.get("invite_code") for item in ta_list.json()["groups"])
    renamed_by_ta = client.patch(
        f"/api/groups/{gid}",
        headers=bearer(ta["token"]),
        json={"name": "助教改过"},
    )
    assert renamed_by_ta.status_code == 200, renamed_by_ta.text
    assert renamed_by_ta.json()["name"] == "助教改过"
    regenerated_by_ta = client.post(
        f"/api/groups/{gid}/invite-code/regenerate",
        headers=bearer(ta["token"]),
    )
    assert regenerated_by_ta.status_code == 200, regenerated_by_ta.text
    invite = regenerated_by_ta.json()["invite_code"]

    student = _register(client, invite, "alice")
    assert_error(
        client.patch(
            f"/api/groups/{gid}",
            headers=bearer(student["token"]),
            json={"name": "不行"},
        ),
        403,
        "forbidden",
    )
    assert_error(
        client.delete(
            f"/api/groups/{gid}/members/{student['user']['id']}",
            headers=bearer(student["token"]),
        ),
        403,
        "forbidden",
    )
    removed_by_ta = client.delete(
        f"/api/groups/{gid}/members/{student['user']['id']}",
        headers=bearer(ta["token"]),
    )
    assert removed_by_ta.status_code == 200, removed_by_ta.text
    assert removed_by_ta.json() == {"ok": True}
    assert_error(
        client.get("/api/groups/abcdefghijklmnop", headers=bearer(teacher["token"])),
        404,
        "not_found",
    )
    assert_error(client.get("/api/groups/abcdefghijklmnop"), 401, "unauthorized")
    assert_error(
        client.get("/api/groups/" + "." * 16, headers=bearer(teacher["token"])),
        404,
        "not_found",
    )
    assert_error(
        client.patch(
            "/api/groups/abcdefghijklmnop",
            headers=bearer(admin["token"]),
            json={"name": "无"},
        ),
        404,
        "not_found",
    )
    assert_error(
        client.post(
            "/api/groups/abcdefghijklmnop/invite-code/regenerate",
            headers=bearer(admin["token"]),
        ),
        404,
        "not_found",
    )

    teacher_me = client.get("/api/me", headers=bearer(teacher["token"]))
    assert teacher_me.json()["groups"] == []
    assert_error(
        client.post(
            "/api/groups/join",
            headers=bearer(teacher["token"]),
            json={"invite_code": invite},
        ),
        403,
        "forbidden",
    )
    still = client.get(f"/api/groups/{gid}", headers=bearer(teacher["token"]))
    assert still.status_code == 200, still.text
    assert all(member["username"] != "teacher1" for member in still.json()["members"])


def test_promotion_removes_memberships_and_names_reject_hidden_characters(client, admin) -> None:
    headers = bearer(admin["token"])
    created = client.post("/api/groups", headers=headers, json={"name": "成员资格"})
    assert created.status_code == 201, created.text
    invite = created.json()["invite_code"]
    gid = created.json()["id"]
    student = _register(client, invite, "member1")
    assert [member["username"] for member in created.json()["members"]] == []
    listed = client.get(f"/api/groups/{gid}", headers=headers)
    assert [member["username"] for member in listed.json()["members"]] == ["member1"]

    promoted = client.patch(
        f"/api/admin/users/{student['user']['id']}",
        headers=headers,
        json={"role": "teacher"},
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["user"]["role"] == "teacher"
    after = client.get(f"/api/groups/{gid}", headers=headers)
    assert after.json()["members"] == []
    readable = client.get(f"/api/groups/{gid}", headers=bearer(student["token"]))
    assert readable.status_code == 200, readable.text
    assert_error(
        client.post(
            "/api/groups/join",
            headers=bearer(student["token"]),
            json={"invite_code": invite},
        ),
        403,
        "forbidden",
    )

    emoji = "同学\U0001f469\u200d\U0001f4bb"
    renamed = client.patch(
        f"/api/groups/{gid}",
        headers=headers,
        json={"name": emoji},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == emoji
    for bad in ("abc\u202edcba", "\u200b\u200b", "a\x7f b"):
        rejected = client.post("/api/groups", headers=headers, json={"name": bad})
        body = assert_error(rejected, 422, "invalid_group_name")
        assert bad not in body["error"]["message"]


def _register_only(client, username: str) -> dict:
    response = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": "studentpass1",
            "display_name": username,
        },
    )
    assert response.status_code == 201, response.text
    assert "group" not in response.json()
    return response.json()


def test_student_creates_group_and_peer_joins_with_invite(client) -> None:
    alice = _register_only(client, "alice")
    alice_headers = bearer(alice["token"])
    created = client.post("/api/groups", headers=alice_headers, json={"name": "学生组"})
    assert created.status_code == 201, created.text
    group = created.json()
    gid = group["id"]
    invite = group["invite_code"]
    assert group["created_by"] == alice["user"]["id"]
    assert [member["user_id"] for member in group["members"]] == [alice["user"]["id"]]

    detail = client.get(f"/api/groups/{gid}", headers=alice_headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["invite_code"] == invite
    listed = client.get("/api/groups", headers=alice_headers)
    assert listed.json()["groups"][0]["invite_code"] == invite
    me = client.get("/api/me", headers=alice_headers)
    assert me.json()["groups"][0]["invite_code"] == invite

    bob = _register_only(client, "bob")
    bob_headers = bearer(bob["token"])
    assert_error(client.get(f"/api/groups/{gid}", headers=bob_headers), 403, "forbidden")
    joined = client.post(
        "/api/groups/join",
        headers=bob_headers,
        json={"invite_code": invite},
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["invite_code"] == invite
    assert {member["username"] for member in joined.json()["members"]} == {"alice", "bob"}

    assert_error(
        client.delete(
            f"/api/groups/{gid}/members/{bob['user']['id']}",
            headers=alice_headers,
        ),
        403,
        "forbidden",
    )
    assert_error(
        client.patch(f"/api/groups/{gid}", headers=alice_headers, json={"name": "不行"}),
        403,
        "forbidden",
    )
    assert_error(
        client.patch(f"/api/groups/{gid}", headers=alice_headers, json={"archived": True}),
        403,
        "forbidden",
    )
    still = client.get(f"/api/groups/{gid}", headers=bob_headers)
    assert {member["username"] for member in still.json()["members"]} == {"alice", "bob"}
    assert still.json()["archived"] is False

    regenerated = client.post(
        f"/api/groups/{gid}/invite-code/regenerate",
        headers=alice_headers,
    )
    assert regenerated.status_code == 200, regenerated.text
    assert regenerated.json()["invite_code"] != invite
    carol = _register_only(client, "carol")
    assert_error(
        client.post(
            f"/api/groups/{gid}/invite-code/regenerate",
            headers=bearer(carol["token"]),
        ),
        403,
        "forbidden",
    )


def test_student_leave_and_last_member_archives(client, admin, settings) -> None:
    alice = _register_only(client, "alice")
    alice_headers = bearer(alice["token"])
    created = client.post("/api/groups", headers=alice_headers, json={"name": "要退出"})
    assert created.status_code == 201, created.text
    gid = created.json()["id"]
    invite = created.json()["invite_code"]
    bob = _register_only(client, "bob")
    bob_headers = bearer(bob["token"])
    joined = client.post("/api/groups/join", headers=bob_headers, json={"invite_code": invite})
    assert joined.status_code == 200, joined.text

    assert_error(
        client.post(f"/api/groups/{gid}/leave", headers=bearer(admin["token"])),
        403,
        "forbidden",
    )
    assert_error(
        client.post("/api/groups/abcdefghijklmnop/leave", headers=alice_headers),
        404,
        "not_found",
    )
    left = client.post(f"/api/groups/{gid}/leave", headers=alice_headers)
    assert left.status_code == 200, left.text
    assert left.json() == {"ok": True}
    assert_error(client.get(f"/api/groups/{gid}", headers=alice_headers), 403, "forbidden")
    remaining = client.get(f"/api/groups/{gid}", headers=bob_headers)
    assert remaining.status_code == 200, remaining.text
    assert remaining.json()["archived"] is False
    assert [member["username"] for member in remaining.json()["members"]] == ["bob"]

    directory = settings.data_dir / "groups" / gid
    last = client.post(f"/api/groups/{gid}/leave", headers=bob_headers)
    assert last.status_code == 200, last.text
    assert last.json() == {"ok": True}
    archived = client.get(f"/api/groups/{gid}", headers=bearer(admin["token"]))
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived"] is True
    assert archived.json()["members"] == []
    assert directory.is_dir()
    assert (directory / "group.db").is_file()
    assert (directory / "files").is_dir()
    assert_error(
        client.post("/api/groups/join", headers=alice_headers, json={"invite_code": invite}),
        422,
        "group_archived",
    )
    carol = _register_only(client, "carol")
    assert_error(
        client.post(
            "/api/groups/join",
            headers=bearer(carol["token"]),
            json={"invite_code": invite},
        ),
        422,
        "group_archived",
    )


def test_ta_creates_group_and_removes_student(client, admin) -> None:
    ta = _staff(client, admin, "ta1", "ta")
    created = client.post(
        "/api/groups",
        headers=bearer(ta["token"]),
        json={"name": "助教的组"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["members"] == []
    assert created.json()["created_by"] == ta["user"]["id"]
    assert created.json()["invite_code"]
    student = _register(client, created.json()["invite_code"], "alice")
    removed = client.delete(
        f"/api/groups/{created.json()['id']}/members/{student['user']['id']}",
        headers=bearer(ta["token"]),
    )
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"ok": True}
    detail = client.get(
        f"/api/groups/{created.json()['id']}",
        headers=bearer(ta["token"]),
    )
    assert detail.json()["members"] == []
    assert_error(
        client.get(
            f"/api/groups/{created.json()['id']}",
            headers=bearer(student["token"]),
        ),
        403,
        "forbidden",
    )


def test_staff_creator_is_not_a_member(client, admin) -> None:
    created = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": "管理组"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["members"] == []
    assert created.json()["created_by"] == admin["user"]["id"]
    for username, role in (("teacher1", "teacher"), ("ta1", "ta")):
        staff = _staff(client, admin, username, role)
        made = client.post(
            "/api/groups",
            headers=bearer(staff["token"]),
            json={"name": username},
        )
        assert made.status_code == 201, made.text
        assert made.json()["members"] == []
        assert made.json()["created_by"] == staff["user"]["id"]
        detail = client.get(
            f"/api/groups/{made.json()['id']}",
            headers=bearer(staff["token"]),
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["members"] == []
        assert detail.json()["invite_code"]
