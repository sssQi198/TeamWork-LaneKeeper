"""Group chat HTTP API: shape, paging, mentions, and who is allowed to read."""

from fastapi.testclient import TestClient
from tests.conftest import assert_error, bearer

from harness.app import create_app
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.services.accounts import create_user


def _group(client: TestClient, admin: dict, name: str = "第一组") -> dict:
    response = client.post(
        "/api/groups",
        headers=bearer(admin["token"]),
        json={"name": name},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _register(
    client: TestClient,
    invite: str,
    username: str,
    display_name: str | None = None,
) -> dict:
    response = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": "studentpass1",
            "display_name": display_name or username,
            "invite_code": invite,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _staff(client: TestClient, admin: dict, username: str, role: str) -> dict:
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


def _send(
    client: TestClient,
    token: str,
    gid: str,
    content: str,
    mentions: list[int] | None = None,
    mention_assistant: bool = False,
):
    return client.post(
        f"/api/groups/{gid}/messages",
        headers=bearer(token),
        json={
            "content": content,
            "mentions": [] if mentions is None else mentions,
            "mention_assistant": mention_assistant,
        },
    )


def test_member_can_post_and_read_messages(client, admin, clock) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    headers = bearer(alice["token"])
    empty = client.get(f"/api/groups/{gid}/messages", headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"messages": []}

    clock.advance(hours=2)
    posted = _send(client, alice["token"], gid, "  你好\n世界  ")
    assert posted.status_code == 201, posted.text
    body = posted.json()
    assert set(body) == {
        "id",
        "sender",
        "content",
        "mentions",
        "mention_assistant",
        "created_at",
    }
    assert set(body["sender"]) == {"kind", "user_id", "display_name"}
    assert body["sender"] == {
        "kind": "user",
        "user_id": alice["user"]["id"],
        "display_name": "爱丽丝",
    }
    assert body["content"] == "你好\n世界"
    assert body["mentions"] == []
    assert body["mention_assistant"] is False
    assert body["created_at"] == "2026-01-01T02:00:00Z"
    assert "password_hash" not in posted.text
    assert alice["token"] not in posted.text

    listed = client.get(f"/api/groups/{gid}/messages", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json()["messages"] == [body]


def test_messages_do_not_cross_groups(client, admin) -> None:
    first = _group(client, admin, "甲组")
    second = _group(client, admin, "乙组")
    alice = _register(client, first["invite_code"], "alice")
    joined = client.post(
        "/api/groups/join",
        headers=bearer(alice["token"]),
        json={"invite_code": second["invite_code"]},
    )
    assert joined.status_code == 200, joined.text
    assert _send(client, alice["token"], first["id"], "只在甲组").status_code == 201
    assert _send(client, alice["token"], second["id"], "只在乙组").status_code == 201
    left = client.get(f"/api/groups/{first['id']}/messages", headers=bearer(alice["token"]))
    right = client.get(f"/api/groups/{second['id']}/messages", headers=bearer(alice["token"]))
    assert [item["content"] for item in left.json()["messages"]] == ["只在甲组"]
    assert [item["content"] for item in right.json()["messages"]] == ["只在乙组"]


def test_staff_and_outsiders_cannot_read_or_send(client, admin, settings) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    other = _group(client, admin, "另一组")
    outsider = _register(client, other["invite_code"], "outsider")
    secret = _send(client, alice["token"], group["id"], "小组秘密")
    assert secret.status_code == 201, secret.text
    gid = group["id"]

    assert_error(client.get(f"/api/groups/{gid}/messages"), 401, "unauthorized")
    assert_error(
        client.get(f"/api/groups/{gid}/messages", headers=bearer(outsider["token"])),
        403,
        "forbidden",
    )
    assert_error(
        _send(client, outsider["token"], gid, "不该发出去"),
        403,
        "forbidden",
    )
    assert_error(
        client.get("/api/groups/zzzzzzzzzzzzzzzz/messages", headers=bearer(alice["token"])),
        404,
        "not_found",
    )

    teacher = _staff(client, admin, "teacher1", "teacher")
    common = open_common(settings.data_dir)
    try:
        common.execute(
            "INSERT INTO memberships (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (gid, teacher["user"]["id"], "2026-01-01T00:00:00Z"),
        )
    finally:
        common.close()

    staff_tokens = (
        admin["token"],
        teacher["token"],
        _staff(client, admin, "ta1", "ta")["token"],
    )
    for token in staff_tokens:
        denied = client.get(f"/api/groups/{gid}/messages", headers=bearer(token))
        body = assert_error(denied, 403, "forbidden")
        assert "messages" not in body
        assert "小组秘密" not in denied.text
        denied_post = _send(client, token, gid, "教职不该发")
        assert_error(denied_post, 403, "forbidden")


def test_pagination_limit_and_cursors(client, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    headers = bearer(alice["token"])
    for index in range(1, 56):
        response = _send(client, alice["token"], gid, f"m{index}")
        assert response.status_code == 201, response.text

    listed = client.get(f"/api/groups/{gid}/messages", headers=headers)
    assert listed.status_code == 200, listed.text
    messages = listed.json()["messages"]
    assert [item["content"] for item in messages] == [f"m{index}" for index in range(6, 56)]
    assert [item["id"] for item in messages] == list(range(6, 56))

    older = client.get(
        f"/api/groups/{gid}/messages",
        headers=headers,
        params={"before_id": messages[0]["id"], "limit": 10},
    )
    assert older.status_code == 200, older.text
    older_messages = older.json()["messages"]
    assert [item["content"] for item in older_messages] == [f"m{index}" for index in range(1, 6)]

    newer = client.get(
        f"/api/groups/{gid}/messages",
        headers=headers,
        params={"after_id": 50, "limit": 3},
    )
    assert [item["content"] for item in newer.json()["messages"]] == ["m51", "m52", "m53"]

    from_start = client.get(
        f"/api/groups/{gid}/messages",
        headers=headers,
        params={"after_id": 0, "limit": 2},
    )
    assert [item["content"] for item in from_start.json()["messages"]] == ["m1", "m2"]

    everything = client.get(
        f"/api/groups/{gid}/messages",
        headers=headers,
        params={"limit": 200},
    )
    assert len(everything.json()["messages"]) == 55

    caught_up = client.get(
        f"/api/groups/{gid}/messages",
        headers=headers,
        params={"after_id": 55},
    )
    assert caught_up.json()["messages"] == []

    assert_error(
        client.get(
            f"/api/groups/{gid}/messages",
            headers=headers,
            params={"before_id": 10, "after_id": 0},
        ),
        422,
        "conflicting_cursors",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/messages", headers=headers, params={"limit": 201}),
        422,
        "validation_error",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/messages", headers=headers, params={"limit": 0}),
        422,
        "validation_error",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/messages", headers=headers, params={"before_id": 0}),
        422,
        "validation_error",
    )


def test_mentions_and_content_rules(client, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    bob = _register(client, group["invite_code"], "bob", "鲍勃")
    other = _group(client, admin, "另一组")
    carol = _register(client, other["invite_code"], "carol")
    teacher = _staff(client, admin, "teacher1", "teacher")
    gid = group["id"]
    alice_id = alice["user"]["id"]
    bob_id = bob["user"]["id"]

    mentioned = _send(
        client,
        alice["token"],
        gid,
        "bob 看一下",
        mentions=[bob_id, bob_id, alice_id],
    )
    assert mentioned.status_code == 201, mentioned.text
    assert mentioned.json()["mentions"] == [bob_id, alice_id]
    assert mentioned.json()["mention_assistant"] is False

    hinted = _send(client, alice["token"], gid, "请 @助手 看一下", mention_assistant=False)
    assert hinted.status_code == 201, hinted.text
    assert hinted.json()["mention_assistant"] is True

    explicit = _send(client, alice["token"], gid, "不用写名字", mention_assistant=True)
    assert explicit.json()["mention_assistant"] is True

    plain = _send(client, alice["token"], gid, "助手这个词本身不算")
    assert plain.json()["mention_assistant"] is False

    padded = _send(client, alice["token"], gid, " " + ("啊" * 4000))
    assert padded.status_code == 201, padded.text
    assert len(padded.json()["content"]) == 4000

    assert_error(_send(client, alice["token"], gid, "   "), 422, "invalid_content")
    assert_error(_send(client, alice["token"], gid, "啊" * 4001), 422, "invalid_content")
    assert_error(_send(client, alice["token"], gid, "a\x00b"), 422, "invalid_content")
    assert_error(
        _send(client, alice["token"], gid, "不行", mentions=[carol["user"]["id"]]),
        422,
        "invalid_mention",
    )
    assert_error(
        _send(client, alice["token"], gid, "不行", mentions=[teacher["user"]["id"]]),
        422,
        "invalid_mention",
    )
    assert_error(
        _send(client, alice["token"], gid, "不行", mentions=[99999]),
        422,
        "invalid_mention",
    )
    listed = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
    assert "不行" not in listed.text

    missing = client.post(
        f"/api/groups/{gid}/messages",
        headers=bearer(alice["token"]),
        json={"content": "缺字段"},
    )
    assert_error(missing, 422, "validation_error")
    extra = client.post(
        f"/api/groups/{gid}/messages",
        headers=bearer(alice["token"]),
        json={"content": "多了", "mentions": [], "mention_assistant": False, "extra": 1},
    )
    assert_error(extra, 422, "validation_error")


def test_assistant_name_match_is_literal(tmp_path, clock) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        assistant_name="助.手",
        _env_file=None,
    )
    app = create_app(settings, clock=clock.now, scheduler_autostart=False)
    with TestClient(app) as client:
        conn = open_common(settings.data_dir)
        try:
            create_user(
                conn,
                clock.now,
                username="admin",
                password="adminpass1",
                display_name="管理员",
                role="admin",
                allow_student=False,
            )
        finally:
            conn.close()
        admin = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "adminpass1"},
        )
        assert admin.status_code == 200, admin.text
        group = _group(client, admin.json())
        alice = _register(client, group["invite_code"], "alice")
        hit = _send(client, alice["token"], group["id"], "呼叫 @助.手")
        miss = _send(client, alice["token"], group["id"], "呼叫 @助手 和 @助X手")
        assert hit.status_code == 201, hit.text
        assert hit.json()["mention_assistant"] is True
        assert miss.json()["mention_assistant"] is False


def test_stored_assistant_and_system_rows_read_back(client, admin, settings) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, gid)
        try:
            group_db.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('assistant', NULL, '我在', '[]', 0, '2026-01-01T00:00:00Z')
                """
            )
            group_db.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('system', NULL, '系统通知', '[]', 0, '2026-01-01T00:00:00Z')
                """
            )
        finally:
            group_db.close()
    finally:
        common.close()
    listed = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
    assert listed.status_code == 200, listed.text
    messages = listed.json()["messages"]
    assert messages[0]["sender"] == {"kind": "assistant", "user_id": None, "display_name": "助手"}
    assert messages[1]["sender"] == {"kind": "system", "user_id": None, "display_name": "系统"}
    assert [item["content"] for item in messages] == ["我在", "系统通知"]


def test_dev_page_is_one_html_file(client) -> None:
    response = client.get("/dev")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "登录" in body
    assert "/api/auth/login" in body
    assert "/ws/groups/" in body
    assert "message.created" in body
    assert "task.created" in body
    assert "task.updated" in body
    assert "task.deleted" in body
    assert "待办" in body
    assert "进行中" in body
    assert "已完成" in body
    assert "任务由助手发布" in body
    assert "不能直接新建或删除" in body
    assert "新建任务" not in body
    assert "DELETE" not in body
    for needle in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write"):
        assert needle not in body
    assert "script src" not in body.lower()
    assert "cdn" not in body.lower()
