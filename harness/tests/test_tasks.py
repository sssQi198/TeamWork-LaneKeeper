"""Task board permissions, activity, validation, and group-scoped events."""

import json
import threading
from datetime import datetime

import pytest
from tests.conftest import assert_error, bearer
from tests.test_messages import _group, _register, _staff
from tests.test_realtime import _ready

from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.errors import ApiError
from harness.services import tasks as task_service

TASK_FIELDS = {
    "id",
    "title",
    "description",
    "status",
    "assignee_id",
    "due_at",
    "created_by",
    "created_at",
    "updated_at",
    "completed_at",
}
ACTIVITY_FIELDS = {"id", "task_id", "actor", "action", "detail", "created_at"}


def _allow_edit(app) -> None:
    app.state.settings.allow_member_task_edit = True


def _with_group(app, group_id: str, fn):
    settings = app.state.settings
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            return fn(group_db, common)
        finally:
            group_db.close()
    finally:
        common.close()


def _create(app, group_id: str, **kwargs) -> dict:
    actor_kind = kwargs.pop("actor_kind", "assistant")
    actor_user_id = kwargs.pop("actor_user_id", None)
    title = kwargs.pop("title", "整理需求")

    def run(group_db, common):
        return task_service.create_task(
            group_db,
            common,
            app.state.clock,
            group_id=group_id,
            actor_kind=actor_kind,
            actor_user_id=actor_user_id,
            title=title,
            **kwargs,
        )

    return _with_group(app, group_id, run).task


def _activity(app, group_id: str, task_id: int) -> list[dict]:
    def run(group_db, _common):
        rows = group_db.execute(
            """
            SELECT action, detail, actor_kind, actor_user_id, created_at
            FROM task_activity
            WHERE task_id = ?
            ORDER BY id
            """,
            (task_id,),
        ).fetchall()
        return [
            {
                "action": row["action"],
                "detail": json.loads(row["detail"]),
                "actor_kind": row["actor_kind"],
                "actor_user_id": row["actor_user_id"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    return _with_group(app, group_id, run)


def _expect(sockets, event_name: str, payload: dict) -> None:
    for socket in sockets:
        assert socket.receive_json() == {"type": event_name, "data": payload}


def _quiet(socket) -> None:
    socket.send_json({"type": "ping"})
    assert socket.receive_json() == {"type": "pong"}


def _plant_membership(app, group_id: str, user_id: int) -> None:
    common = open_common(app.state.settings.data_dir)
    try:
        common.execute(
            "INSERT INTO memberships (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (group_id, user_id, "2026-01-01T00:00:00Z"),
        )
    finally:
        common.close()


def test_member_can_change_status_but_not_edit_by_default(client, app, admin, clock) -> None:
    group = _group(client, admin)
    other = _group(client, admin, "另一组")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    outsider = _register(client, other["invite_code"], "outsider")
    gid = group["id"]
    headers = bearer(alice["token"])
    created = _create(app, gid, title="整理需求")
    assert created["created_by"] == {"kind": "assistant", "user_id": None}
    assert created["created_at"] == "2026-01-01T00:00:00Z"
    assert set(created) == TASK_FIELDS
    assert "studentpass1" not in json.dumps(created)
    assert alice["token"] not in json.dumps(created)

    listed = client.get(f"/api/groups/{gid}/tasks", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"tasks": [created]}
    detail = client.get(f"/api/groups/{gid}/tasks/{created['id']}", headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert set(body) == TASK_FIELDS | {"activity"}
    assert set(body["activity"][0]) == ACTIVITY_FIELDS
    assert body["activity"][0]["action"] == "created"
    assert body["activity"][0]["actor"] == {"kind": "assistant", "user_id": None}

    assert_error(client.get(f"/api/groups/{gid}/tasks"), 401, "unauthorized")
    assert_error(
        client.get(f"/api/groups/{gid}/tasks", headers=bearer(outsider["token"])),
        403,
        "forbidden",
    )
    missing = assert_error(
        client.post(
            "/api/groups/zzzzzzzzzzzzzzzz/tasks",
            headers=headers,
            json={"title": "不该出现"},
        ),
        404,
        "not_found",
    )
    assert missing["error"]["message"] == "小组不存在"
    denied = assert_error(
        client.post(
            f"/api/groups/{gid}/tasks",
            headers=bearer(outsider["token"]),
            json={"title": "越权"},
        ),
        403,
        "forbidden",
    )
    assert denied["error"]["code"] != "member_task_edit_disabled"

    with (
        client.websocket_connect(f"/ws/groups/{gid}") as alice_ws,
        client.websocket_connect(f"/ws/groups/{other['id']}") as outsider_ws,
    ):
        _ready(alice_ws, alice["token"])
        _ready(outsider_ws, outsider["token"])
        for method, path, payload in (
            ("post", f"/api/groups/{gid}/tasks", {"title": "新建"}),
            ("patch", f"/api/groups/{gid}/tasks/{created['id']}", {"title": "改标题"}),
            ("delete", f"/api/groups/{gid}/tasks/{created['id']}", None),
        ):
            response = client.request(method, path, headers=headers, json=payload)
            blocked = assert_error(response, 403, "member_task_edit_disabled")
            assert "不存在" not in blocked["error"]["message"]
            _quiet(alice_ws)
            _quiet(outsider_ws)

        clock.advance(hours=1)
        doing = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "doing"},
        )
        assert doing.status_code == 200, doing.text
        assert doing.json()["status"] == "doing"
        assert doing.json()["completed_at"] is None
        assert doing.json()["updated_at"] == "2026-01-01T01:00:00Z"
        _expect((alice_ws,), "task.updated", doing.json())
        _quiet(outsider_ws)

        again = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "doing"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["updated_at"] == "2026-01-01T01:00:00Z"
        _quiet(alice_ws)
        _quiet(outsider_ws)

        clock.advance(hours=1)
        done = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "done"},
        )
        assert done.status_code == 200, done.text
        assert done.json()["completed_at"] == "2026-01-01T02:00:00Z"
        _expect((alice_ws,), "task.updated", done.json())
        _quiet(outsider_ws)

        clock.advance(hours=1)
        reopened = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "todo"},
        )
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["completed_at"] is None
        assert reopened.json()["updated_at"] == "2026-01-01T03:00:00Z"
        _expect((alice_ws,), "task.updated", reopened.json())
        _quiet(outsider_ws)

        clock.advance(hours=1)
        redone = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "done"},
        )
        assert redone.status_code == 200, redone.text
        assert redone.json()["completed_at"] == "2026-01-01T04:00:00Z"
        _expect((alice_ws,), "task.updated", redone.json())
        _quiet(outsider_ws)

        invalid = client.patch(
            f"/api/groups/{gid}/tasks/{created['id']}/status",
            headers=headers,
            json={"status": "later"},
        )
        assert_error(invalid, 422, "invalid_status")
        _quiet(alice_ws)
        _quiet(outsider_ws)

    detail = client.get(f"/api/groups/{gid}/tasks/{created['id']}", headers=headers)
    activity = detail.json()["activity"]
    assert [item["action"] for item in activity] == [
        "created",
        "status_changed",
        "status_changed",
        "status_changed",
        "status_changed",
    ]
    assert [item["created_at"] for item in activity] == [
        "2026-01-01T00:00:00Z",
        "2026-01-01T01:00:00Z",
        "2026-01-01T02:00:00Z",
        "2026-01-01T03:00:00Z",
        "2026-01-01T04:00:00Z",
    ]
    assert activity[1]["actor"] == {"kind": "user", "user_id": alice["user"]["id"]}
    assert activity[1]["detail"] == {"status": {"from": "todo", "to": "doing"}}
    assert activity[2]["detail"]["completed_at"] == {
        "from": None,
        "to": "2026-01-01T02:00:00Z",
    }
    assert activity[3]["detail"]["completed_at"] == {
        "from": "2026-01-01T02:00:00Z",
        "to": None,
    }
    assert activity[4]["detail"]["completed_at"]["to"] == "2026-01-01T04:00:00Z"
    assert "password" not in json.dumps(activity)
    missing_task = assert_error(
        client.get(f"/api/groups/{gid}/tasks/0", headers=headers),
        404,
        "not_found",
    )
    assert missing_task["error"]["message"] == "任务不存在"


def test_enabled_member_edits_record_activity_and_events(client, app, admin, clock) -> None:
    _allow_edit(app)
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    bob = _register(client, group["invite_code"], "bob", "鲍勃")
    carol = _register(client, other["invite_code"], "carol")
    gid = group["id"]
    headers = bearer(alice["token"])
    alice_id = alice["user"]["id"]
    bob_id = bob["user"]["id"]

    missing = assert_error(
        client.post(
            "/api/groups/zzzzzzzzzzzzzzzz/tasks",
            headers=headers,
            json={"title": "不存在的组"},
        ),
        404,
        "not_found",
    )
    assert missing["error"]["message"] == "小组不存在"

    with (
        client.websocket_connect(f"/ws/groups/{gid}") as alice_ws,
        client.websocket_connect(f"/ws/groups/{gid}") as bob_ws,
        client.websocket_connect(f"/ws/groups/{other['id']}") as carol_ws,
    ):
        _ready(alice_ws, alice["token"])
        _ready(bob_ws, bob["token"])
        _ready(carol_ws, carol["token"])
        group_sockets = (alice_ws, bob_ws)

        created = client.post(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            json={"title": "  写报告  ", "description": "  "},
        )
        assert created.status_code == 201, created.text
        task = created.json()
        assert set(task) == TASK_FIELDS
        assert task["title"] == "写报告"
        assert task["description"] == ""
        assert task["status"] == "todo"
        assert task["assignee_id"] is None
        assert task["due_at"] is None
        assert task["completed_at"] is None
        assert task["created_by"] == {"kind": "user", "user_id": alice_id}
        assert "activity" not in task
        assert alice["token"] not in created.text
        assert "studentpass1" not in created.text
        _expect(group_sockets, "task.created", task)
        _quiet(carol_ws)

        finished = client.post(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            json={"title": "已完成的", "status": "done"},
        )
        assert finished.status_code == 201, finished.text
        done_task = finished.json()
        assert done_task["status"] == "done"
        assert done_task["completed_at"] == done_task["created_at"]
        _expect(group_sockets, "task.created", done_task)
        _quiet(carol_ws)

        listed = client.get(f"/api/groups/{gid}/tasks", headers=headers)
        assert [item["id"] for item in listed.json()["tasks"]] == [task["id"], done_task["id"]]
        only_todo = client.get(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            params={"status": "todo"},
        )
        assert [item["id"] for item in only_todo.json()["tasks"]] == [task["id"]]
        only_done = client.get(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            params={"status": "done"},
        )
        assert [item["id"] for item in only_done.json()["tasks"]] == [done_task["id"]]
        assert client.get(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            params={"status": "doing"},
        ).json() == {"tasks": []}

        clock.advance(minutes=1)
        patched = client.patch(
            f"/api/groups/{gid}/tasks/{task['id']}",
            headers=headers,
            json={
                "title": "新标题",
                "description": "  说明\n第二行  ",
                "assignee_id": bob_id,
                "due_at": "2026-12-02T18:00:00+08:00",
            },
        )
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["title"] == "新标题"
        assert updated["description"] == "说明\n第二行"
        assert updated["assignee_id"] == bob_id
        assert updated["due_at"] == "2026-12-02T10:00:00Z"
        _expect(group_sockets, "task.updated", updated)
        _quiet(carol_ws)

        clock.advance(minutes=1)
        cleared = client.patch(
            f"/api/groups/{gid}/tasks/{task['id']}",
            headers=headers,
            json={"assignee_id": None, "due_at": None},
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["assignee_id"] is None
        assert cleared.json()["due_at"] is None
        _expect(group_sockets, "task.updated", cleared.json())
        _quiet(carol_ws)

        clock.advance(minutes=1)
        status = client.patch(
            f"/api/groups/{gid}/tasks/{task['id']}/status",
            headers=headers,
            json={"status": "done"},
        )
        assert status.status_code == 200, status.text
        assert status.json()["status"] == "done"
        assert status.json()["completed_at"] == "2026-01-01T00:03:00Z"
        _expect(group_sockets, "task.updated", status.json())
        _quiet(carol_ws)

        detail = client.get(f"/api/groups/{gid}/tasks/{task['id']}", headers=headers)
        assert detail.status_code == 200, detail.text
        activity = detail.json()["activity"]
        assert [item["action"] for item in activity] == [
            "created",
            "updated",
            "updated",
            "status_changed",
        ]
        assert activity[0]["created_at"] < activity[1]["created_at"] < activity[2]["created_at"]
        assert activity[2]["created_at"] < activity[3]["created_at"]
        assert activity[0]["detail"]["title"] == "写报告"
        assert activity[1]["detail"]["title"] == {"from": "写报告", "to": "新标题"}
        assert activity[1]["detail"]["assignee_id"] == {"from": None, "to": bob_id}
        assert activity[1]["detail"]["due_at"]["to"] == "2026-12-02T10:00:00Z"
        assert activity[2]["detail"]["assignee_id"] == {"from": bob_id, "to": None}
        assert activity[2]["detail"]["due_at"] == {
            "from": "2026-12-02T10:00:00Z",
            "to": None,
        }
        assert activity[3]["detail"]["status"] == {"from": "todo", "to": "done"}
        assert "password" not in json.dumps(activity)
        assert alice["token"] not in detail.text

        clock.advance(minutes=1)
        removed = client.delete(f"/api/groups/{gid}/tasks/{task['id']}", headers=headers)
        assert removed.status_code == 200, removed.text
        assert removed.json()["id"] == task["id"]
        assert removed.json()["title"] == "新标题"
        assert set(removed.json()) == TASK_FIELDS
        _expect(group_sockets, "task.deleted", removed.json())
        _quiet(carol_ws)

        same = client.patch(
            f"/api/groups/{gid}/tasks/{done_task['id']}/status",
            headers=headers,
            json={"status": "done"},
        )
        assert same.status_code == 200, same.text
        assert same.json()["updated_at"] == done_task["updated_at"]
        _quiet(alice_ws)
        _quiet(bob_ws)
        _quiet(carol_ws)

    gone = assert_error(
        client.get(f"/api/groups/{gid}/tasks/{task['id']}", headers=headers),
        404,
        "not_found",
    )
    assert gone["error"]["message"] == "任务不存在"
    remaining = client.get(f"/api/groups/{gid}/tasks", headers=headers)
    assert [item["id"] for item in remaining.json()["tasks"]] == [done_task["id"]]
    stored = _activity(app, gid, task["id"])
    assert [item["action"] for item in stored] == [
        "created",
        "updated",
        "updated",
        "status_changed",
        "deleted",
    ]
    assert stored[-1]["detail"] == {"id": task["id"], "status": "done", "title": "新标题"}
    assert stored[-1]["actor_kind"] == "user"
    assert stored[-1]["actor_user_id"] == alice_id
    other_list = client.get(f"/api/groups/{other['id']}/tasks", headers=bearer(carol["token"]))
    assert other_list.json() == {"tasks": []}


def test_staff_can_read_but_cannot_change_tasks(client, app, admin) -> None:
    _allow_edit(app)
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    created = client.post(
        f"/api/groups/{gid}/tasks",
        headers=bearer(alice["token"]),
        json={"title": "给老师看", "description": "进度"},
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["id"]
    teacher = _staff(client, admin, "teacher1", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    _plant_membership(app, gid, teacher["user"]["id"])

    for token in (admin["token"], teacher["token"], ta["token"]):
        headers = bearer(token)
        listed = client.get(f"/api/groups/{gid}/tasks", headers=headers)
        assert listed.status_code == 200, listed.text
        assert listed.json()["tasks"][0]["title"] == "给老师看"
        detail = client.get(f"/api/groups/{gid}/tasks/{task_id}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["activity"][0]["action"] == "created"
        assert "password_hash" not in detail.text
        writes = (
            client.post(f"/api/groups/{gid}/tasks", headers=headers, json={"title": "教职新建"}),
            client.patch(
                f"/api/groups/{gid}/tasks/{task_id}",
                headers=headers,
                json={"title": "教职修改"},
            ),
            client.patch(
                f"/api/groups/{gid}/tasks/{task_id}/status",
                headers=headers,
                json={"status": "doing"},
            ),
            client.delete(f"/api/groups/{gid}/tasks/{task_id}", headers=headers),
        )
        for response in writes:
            blocked = assert_error(response, 403, "forbidden")
            assert blocked["error"]["code"] != "member_task_edit_disabled"

    untouched = client.get(
        f"/api/groups/{gid}/tasks/{task_id}",
        headers=bearer(alice["token"]),
    )
    assert untouched.json()["title"] == "给老师看"
    assert untouched.json()["status"] == "todo"
    assert [item["action"] for item in untouched.json()["activity"]] == ["created"]


def test_assignee_must_be_a_student_in_the_group(client, app, admin) -> None:
    _allow_edit(app)
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    alice = _register(client, group["invite_code"], "alice")
    bob = _register(client, group["invite_code"], "bob")
    carol = _register(client, other["invite_code"], "carol")
    teacher = _staff(client, admin, "teacher1", "teacher")
    gid = group["id"]
    headers = bearer(alice["token"])
    _plant_membership(app, gid, teacher["user"]["id"])

    created = client.post(
        f"/api/groups/{gid}/tasks",
        headers=headers,
        json={"title": "分配", "assignee_id": bob["user"]["id"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["assignee_id"] == bob["user"]["id"]
    task_id = created.json()["id"]

    for assignee in (carol["user"]["id"], teacher["user"]["id"], 0, -1, 99999):
        response = client.post(
            f"/api/groups/{gid}/tasks",
            headers=headers,
            json={"title": "坏负责人", "assignee_id": assignee},
        )
        assert_error(response, 422, "invalid_assignee")

    boolean = client.post(
        f"/api/groups/{gid}/tasks",
        headers=headers,
        json={"title": "布尔", "assignee_id": True},
    )
    assert boolean.status_code == 422, boolean.text
    assert boolean.json()["error"]["code"] in {"validation_error", "invalid_assignee"}

    removed = client.delete(
        f"/api/groups/{gid}/members/{bob['user']['id']}",
        headers=bearer(admin["token"]),
    )
    assert removed.status_code == 200, removed.text
    rejected = client.patch(
        f"/api/groups/{gid}/tasks/{task_id}",
        headers=headers,
        json={"assignee_id": bob["user"]["id"]},
    )
    assert_error(rejected, 422, "invalid_assignee")
    current = client.get(f"/api/groups/{gid}/tasks/{task_id}", headers=headers)
    assert current.json()["assignee_id"] == bob["user"]["id"]
    assert [item["action"] for item in current.json()["activity"]] == ["created"]

    cleared = client.patch(
        f"/api/groups/{gid}/tasks/{task_id}",
        headers=headers,
        json={"assignee_id": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["assignee_id"] is None
    assigned = client.patch(
        f"/api/groups/{gid}/tasks/{task_id}",
        headers=headers,
        json={"assignee_id": alice["user"]["id"]},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["assignee_id"] == alice["user"]["id"]


def test_title_description_due_at_and_status_validation(client, app, admin) -> None:
    _allow_edit(app)
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    headers = bearer(alice["token"])
    url = f"/api/groups/{gid}/tasks"

    def post(body: dict):
        return client.post(url, headers=headers, json=body)

    for title in ("", "   ", "a\nb", "好\u202e的", "题" * 201):
        response = post({"title": title})
        blocked = assert_error(response, 422, "invalid_title")
        assert title.strip() not in blocked["error"]["message"] or title.strip() == ""
        assert "\u202e" not in response.text

    padded = post({"title": " " + ("题" * 200) + " "})
    assert padded.status_code == 201, padded.text
    assert padded.json()["title"] == "题" * 200

    described = post({"title": "有说明", "description": "  一行\n二行  "})
    assert described.status_code == 201, described.text
    assert described.json()["description"] == "一行\n二行"
    blank = post({"title": "空白说明", "description": " \n "})
    assert blank.status_code == 201, blank.text
    assert blank.json()["description"] == ""
    long_text = "说" * 4000
    long_ok = post({"title": "长说明", "description": long_text})
    assert long_ok.status_code == 201, long_ok.text
    assert long_ok.json()["description"] == long_text
    too_long = post({"title": "超长", "description": "说" * 4001})
    assert_error(too_long, 422, "invalid_description")
    assert len(too_long.text) < 800
    nul = post({"title": "空字符", "description": "a\x00b"})
    assert_error(nul, 422, "invalid_description")

    naive = post({"title": "没时区", "due_at": "2026-06-01T12:00:00"})
    assert_error(naive, 422, "validation_error")
    assert "2026-06-01T12:00:00" not in naive.text
    offset = post({"title": "有时区", "due_at": "2026-06-01T20:00:00+08:00"})
    assert offset.status_code == 201, offset.text
    assert offset.json()["due_at"] == "2026-06-01T12:00:00Z"
    fraction = post({"title": "小数秒", "due_at": "2026-06-01T12:00:00.900Z"})
    assert fraction.status_code == 201, fraction.text
    assert fraction.json()["due_at"] == "2026-06-01T12:00:00Z"

    assert_error(post({"title": "多余", "note": "x"}), 422, "validation_error")
    assert_error(
        client.patch(
            f"{url}/{padded.json()['id']}",
            headers=headers,
            json={"status": "done"},
        ),
        422,
        "validation_error",
    )
    assert_error(
        client.patch(f"{url}/{padded.json()['id']}", headers=headers, json={}),
        422,
        "validation_error",
    )
    assert_error(post({"title": "坏状态", "status": "later"}), 422, "invalid_status")
    assert_error(
        client.get(url, headers=headers, params={"status": "nope"}),
        422,
        "invalid_status",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/tasks/abc", headers=headers),
        422,
        "validation_error",
    )
    assert client.get(url, headers=headers, params={"status": "todo"}).json()["tasks"]


def test_tasks_do_not_leak_across_groups(client, app, admin) -> None:
    _allow_edit(app)
    first = _group(client, admin, "甲组")
    second = _group(client, admin, "乙组")
    alice = _register(client, first["invite_code"], "alice")
    carol = _register(client, second["invite_code"], "carol")
    joined = client.post(
        "/api/groups/join",
        headers=bearer(alice["token"]),
        json={"invite_code": second["invite_code"]},
    )
    assert joined.status_code == 200, joined.text
    left = client.post(
        f"/api/groups/{first['id']}/tasks",
        headers=bearer(alice["token"]),
        json={"title": "只在甲组"},
    )
    right = client.post(
        f"/api/groups/{second['id']}/tasks",
        headers=bearer(carol["token"]),
        json={"title": "只在乙组"},
    )
    assert left.status_code == 201, left.text
    assert right.status_code == 201, right.text
    assert left.json()["id"] == right.json()["id"]
    alice_headers = bearer(alice["token"])
    left_list = client.get(f"/api/groups/{first['id']}/tasks", headers=alice_headers)
    right_list = client.get(f"/api/groups/{second['id']}/tasks", headers=alice_headers)
    assert [item["title"] for item in left_list.json()["tasks"]] == ["只在甲组"]
    assert [item["title"] for item in right_list.json()["tasks"]] == ["只在乙组"]
    renamed = client.patch(
        f"/api/groups/{first['id']}/tasks/{left.json()['id']}",
        headers=alice_headers,
        json={"title": "甲组改过"},
    )
    assert renamed.status_code == 200, renamed.text
    other = client.get(
        f"/api/groups/{second['id']}/tasks/{right.json()['id']}",
        headers=bearer(carol["token"]),
    )
    assert other.json()["title"] == "只在乙组"
    denied = client.get(
        f"/api/groups/{first['id']}/tasks",
        headers=bearer(carol["token"]),
    )
    body = assert_error(denied, 403, "forbidden")
    assert "只在甲组" not in denied.text
    assert "甲组改过" not in denied.text
    assert "tasks" not in body


def test_assistant_uses_the_task_service(client, app, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    created = _create(
        app,
        gid,
        title="  助手拆分  ",
        description="  细节  ",
        assignee_id=alice["user"]["id"],
        status="done",
    )
    assert created["created_by"] == {"kind": "assistant", "user_id": None}
    assert created["title"] == "助手拆分"
    assert created["description"] == "细节"
    assert created["status"] == "done"
    assert created["completed_at"] == created["created_at"] == "2026-01-01T00:00:00Z"
    assert created["assignee_id"] == alice["user"]["id"]

    def run(group_db, common):
        return task_service.update_task(
            group_db,
            common,
            app.state.clock,
            group_id=gid,
            task_id=created["id"],
            actor_kind="assistant",
            actor_user_id=None,
            title="改过的标题",
            status="doing",
        )

    saved = _with_group(app, gid, run)
    assert saved.changed is True
    assert saved.task["title"] == "改过的标题"
    assert saved.task["status"] == "doing"
    assert saved.task["completed_at"] is None
    rows = _activity(app, gid, created["id"])
    assert [item["action"] for item in rows] == ["created", "updated"]
    assert rows[1]["actor_kind"] == "assistant"
    assert rows[1]["actor_user_id"] is None
    assert rows[1]["detail"]["title"] == {"from": "助手拆分", "to": "改过的标题"}
    assert rows[1]["detail"]["status"] == {"from": "done", "to": "doing"}
    assert rows[1]["detail"]["completed_at"]["to"] is None

    def same(group_db, common):
        return task_service.set_task_status(
            group_db,
            common,
            app.state.clock,
            group_id=gid,
            task_id=created["id"],
            actor_kind="assistant",
            actor_user_id=None,
            status="doing",
        )

    unchanged = _with_group(app, gid, same)
    assert unchanged.changed is False
    assert len(_activity(app, gid, created["id"])) == 2
    listed = client.get(
        f"/api/groups/{gid}/tasks/{created['id']}",
        headers=bearer(alice["token"]),
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["title"] == "改过的标题"
    assert "activity" in listed.json()

    with pytest.raises(ApiError) as assistant_with_user:
        _create(app, gid, actor_kind="assistant", actor_user_id=alice["user"]["id"], title="坏")
    assert assistant_with_user.value.code == "invalid_actor"
    with pytest.raises(ApiError) as user_without_id:
        _create(app, gid, actor_kind="user", actor_user_id=None, title="坏")
    assert user_without_id.value.code == "invalid_actor"
    with pytest.raises(ApiError) as naive:
        _create(app, gid, title="坏时间", due_at=datetime(2026, 6, 1, 12, 0, 0))
    assert naive.value.code == "invalid_due_at"


def test_concurrent_status_updates_record_one_transition(client, app, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    gid = group["id"]
    alice_id = alice["user"]["id"]
    created = _create(app, gid, actor_kind="user", actor_user_id=alice_id, title="并发")
    errors: list[BaseException] = []

    def set_done() -> None:
        def run(group_db, common):
            return task_service.set_task_status(
                group_db,
                common,
                app.state.clock,
                group_id=gid,
                task_id=created["id"],
                actor_kind="user",
                actor_user_id=alice_id,
                status="done",
            )

        try:
            _with_group(app, gid, run)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=set_done) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
        assert not thread.is_alive()
    assert not errors, errors
    stored = _activity(app, gid, created["id"])
    assert [item["action"] for item in stored] == ["created", "status_changed"]
    assert stored[1]["detail"]["status"] == {"from": "todo", "to": "done"}
    def load(group_db, _common):
        return task_service.get_task(group_db, created["id"])

    final = _with_group(app, gid, load)
    assert final["status"] == "done"
    assert final["completed_at"] == "2026-01-01T00:00:00Z"
