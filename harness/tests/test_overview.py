"""Teacher overview, token caps, usage, export, and group deletion."""

import shutil
import sqlite3
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from tests.conftest import assert_error, bearer
from tests.test_messages import _group, _register, _send, _staff
from tests.test_tasks import _create

from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.services import tasks as task_service
from harness.services.reports import insert_report
from harness.services.usage import read_budget

_CHAT = "CHAT-BODY-9f3c2a"
_FILE = "FILE-BODY-9f3c2a"
_REPORT = "REPORT-BODY-9f3c2a"
_MINUTES = "MINUTES-BODY-9f3c2a"
_TITLE = "任务标题不应出现在总览"
_OVERVIEW_KEYS = {
    "id",
    "name",
    "archived",
    "member_count",
    "tasks",
    "overdue_count",
    "last_activity_at",
    "latest_weekly_report",
    "github",
    "daily_token_limit",
    "usage_today",
    "usage_total",
}
_EMPTY_GITHUB = {"repo": None, "latest_event_at": None, "recent_events": []}
_RECORD_KEYS = {
    "id",
    "group_id",
    "kind",
    "model",
    "prompt_tokens",
    "completion_tokens",
    "created_at",
}


def test_staff_see_counts_without_chat_or_files(client, app, admin, clock) -> None:
    group = _group(client, admin, "甲组")
    clock.advance(seconds=1)
    other = _group(client, admin, "乙组")
    teacher = _staff(client, admin, "teacher", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    _register(client, group["invite_code"], "bob", "鲍勃")
    gid = group["id"]
    _create(
        app,
        gid,
        title=_TITLE,
        status="todo",
        due_at=datetime(2025, 12, 1, tzinfo=UTC),
    )
    _create(app, gid, title="进行中的任务", status="doing")
    _create(
        app,
        gid,
        title="已完成的任务",
        status="done",
        due_at=datetime(2025, 12, 1, tzinfo=UTC),
    )
    _create(
        app,
        gid,
        title="还没到期",
        status="todo",
        due_at=datetime(2026, 2, 1, tzinfo=UTC),
    )
    weekly_id = _plant_reports(app, gid)
    _plant_usage(app, gid, other["id"])

    clock.advance(hours=2)
    sent = _send(client, alice["token"], gid, _CHAT)
    assert sent.status_code == 201, sent.text
    clock.advance(hours=1)
    uploaded = _upload_text(client, alice["token"], gid, "笔记.txt", _FILE.encode())
    assert uploaded.status_code == 201, uploaded.text

    archived = client.patch(
        f"/api/groups/{gid}",
        headers=bearer(teacher["token"]),
        json={"archived": True},
    )
    assert archived.status_code == 200, archived.text

    assert_error(client.get("/api/overview"), 401, "unauthorized")
    assert_error(
        client.get("/api/overview", headers=bearer(alice["token"])),
        403,
        "forbidden",
    )

    teacher_response = client.get("/api/overview", headers=bearer(teacher["token"]))
    assert teacher_response.status_code == 200, teacher_response.text
    ta_response = client.get("/api/overview", headers=bearer(ta["token"]))
    admin_response = client.get("/api/overview", headers=bearer(admin["token"]))
    assert ta_response.json() == teacher_response.json()
    assert admin_response.json() == teacher_response.json()
    text = teacher_response.text
    for secret in (_CHAT, _FILE, _REPORT, _MINUTES, _TITLE, "笔记.txt", "上传了文件"):
        assert secret not in text
    assert group["invite_code"] not in text
    assert other["invite_code"] not in text
    assert "password_hash" not in text
    assert "token_hash" not in text
    assert f"/api/groups/{gid}/files" not in text

    payload = teacher_response.json()
    assert [item["id"] for item in payload["groups"]] == [gid, other["id"]]
    item = payload["groups"][0]
    assert set(item) == _OVERVIEW_KEYS
    assert set(item["tasks"]) == {"todo", "doing", "done"}
    assert item["name"] == "甲组"
    assert item["archived"] is True
    assert item["member_count"] == 2
    assert item["tasks"] == {"todo": 2, "doing": 1, "done": 1}
    assert item["overdue_count"] == 1
    assert item["last_activity_at"] == uploaded.json()["created_at"]
    assert item["latest_weekly_report"] == {
        "id": weekly_id,
        "created_at": "2026-01-01T00:10:00Z",
    }
    assert item["github"] == _EMPTY_GITHUB
    assert item["daily_token_limit"] is None
    assert item["usage_today"] == 15
    assert item["usage_total"] == 115

    empty = payload["groups"][1]
    assert set(empty) == _OVERVIEW_KEYS
    assert empty["name"] == "乙组"
    assert empty["archived"] is False
    assert empty["member_count"] == 0
    assert empty["tasks"] == {"todo": 0, "doing": 0, "done": 0}
    assert empty["overdue_count"] == 0
    assert empty["last_activity_at"] is None
    assert empty["latest_weekly_report"] is None
    assert empty["github"] == _EMPTY_GITHUB
    assert empty["usage_today"] == 4
    assert empty["usage_total"] == 4


def test_only_admin_can_change_the_daily_token_limit(client, app, admin) -> None:
    group = _group(client, admin, "限额组")
    gid = group["id"]
    teacher = _staff(client, admin, "teacher", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    student = _register(client, group["invite_code"], "alice", "爱丽丝")
    path = f"/api/admin/groups/{gid}"
    for token in (teacher["token"], ta["token"], student["token"]):
        assert_error(
            client.patch(path, headers=bearer(token), json={"daily_token_limit": 10}),
            403,
            "forbidden",
        )
    assert_error(client.patch(path, json={"daily_token_limit": 10}), 401, "unauthorized")
    current = client.get(f"/api/groups/{gid}", headers=bearer(admin["token"]))
    assert current.json()["daily_token_limit"] is None

    updated = client.patch(path, headers=bearer(admin["token"]), json={"daily_token_limit": 500})
    assert updated.status_code == 200, updated.text
    assert updated.json()["daily_token_limit"] == 500
    assert "password_hash" not in updated.text
    assert_error(
        client.patch(path, headers=bearer(teacher["token"]), json={"daily_token_limit": 10}),
        403,
        "forbidden",
    )
    again = client.get(f"/api/groups/{gid}", headers=bearer(admin["token"]))
    assert again.json()["daily_token_limit"] == 500
    budget = read_budget(
        app.state.settings.data_dir,
        gid,
        app.state.settings,
        app.state.clock,
    )
    assert budget.limit == 500
    overview = client.get("/api/overview", headers=bearer(teacher["token"]))
    assert overview.json()["groups"][0]["daily_token_limit"] == 500

    cleared = client.patch(path, headers=bearer(admin["token"]), json={"daily_token_limit": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["daily_token_limit"] is None
    budget = read_budget(
        app.state.settings.data_dir,
        gid,
        app.state.settings,
        app.state.clock,
    )
    assert budget.limit == 200_000

    rejected = client.patch(path, headers=bearer(admin["token"]), json={"daily_token_limit": 0})
    assert_error(rejected, 422, "validation_error")
    assert rejected.json()["error"]["message"] == "每日 token 上限必须是正整数或 null"
    for bad in (-1, 2_000_000_001):
        assert_error(
            client.patch(path, headers=bearer(admin["token"]), json={"daily_token_limit": bad}),
            422,
            "validation_error",
        )
    assert_error(
        client.patch(path, headers=bearer(admin["token"]), json={}),
        422,
        "validation_error",
    )
    assert_error(
        client.patch(
            path,
            headers=bearer(admin["token"]),
            json={"daily_token_limit": 5, "name": "改名"},
        ),
        422,
        "validation_error",
    )
    stayed = client.get(f"/api/groups/{gid}", headers=bearer(admin["token"]))
    assert stayed.json()["daily_token_limit"] is None
    assert_error(
        client.patch(
            "/api/admin/groups/abcdefghijklmnop",
            headers=bearer(admin["token"]),
            json={"daily_token_limit": 5},
        ),
        404,
        "not_found",
    )


def test_admin_reads_usage_records(client, app, admin) -> None:
    group = _group(client, admin, "甲组")
    other = _group(client, admin, "乙组")
    teacher = _staff(client, admin, "teacher", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    student = _register(client, group["invite_code"], "alice", "爱丽丝")
    _insert_usage(app, group["id"], "2026-01-01T01:00:00Z", 10, 0)
    _insert_usage(app, group["id"], "2026-01-01T02:00:00Z", 20, 0)
    _insert_usage(app, group["id"], "2025-12-31T23:00:00Z", 40, 60)
    _insert_usage(app, other["id"], "2026-01-01T01:30:00Z", 7, 0)

    for token in (teacher["token"], ta["token"], student["token"]):
        assert_error(
            client.get(
                f"/api/admin/usage?group_id={group['id']}",
                headers=bearer(token),
            ),
            403,
            "forbidden",
        )
    listed = client.get(
        f"/api/admin/usage?group_id={group['id']}",
        headers=bearer(admin["token"]),
    )
    assert listed.status_code == 200, listed.text
    assert "password_hash" not in listed.text
    assert "scrypt$" not in listed.text
    body = listed.json()
    assert [row["prompt_tokens"] for row in body["records"]] == [20, 10, 40]
    assert all(set(row) == _RECORD_KEYS for row in body["records"])
    assert {row["group_id"] for row in body["records"]} == {group["id"]}
    assert body["records"][0]["kind"] == "reply"
    assert body["records"][0]["model"] == "scripted"
    assert body["usage_today"] == 30
    assert body["usage_total"] == 130

    other_only = client.get(
        f"/api/admin/usage?group_id={other['id']}",
        headers=bearer(admin["token"]),
    )
    assert [row["prompt_tokens"] for row in other_only.json()["records"]] == [7]
    assert other_only.json()["usage_today"] == 7
    assert other_only.json()["usage_total"] == 7

    everyone = client.get("/api/admin/usage", headers=bearer(admin["token"]))
    assert everyone.status_code == 200, everyone.text
    assert [row["prompt_tokens"] for row in everyone.json()["records"]] == [20, 7, 10, 40]
    assert everyone.json()["usage_today"] == 37
    assert everyone.json()["usage_total"] == 137
    assert_error(
        client.get(
            "/api/admin/usage?group_id=abcdefghijklmnop",
            headers=bearer(admin["token"]),
        ),
        404,
        "not_found",
    )
    assert_error(
        client.get("/api/admin/usage?group_id=", headers=bearer(admin["token"])),
        422,
        "validation_error",
    )


def test_export_zip_is_a_backup_without_secrets(client, app, admin, tmp_path) -> None:
    group = _group(client, admin, "导出组")
    teacher = _staff(client, admin, "teacher", "teacher")
    student = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    uploaded = _upload_text(client, student["token"], gid, "笔记.txt", _FILE.encode())
    assert uploaded.status_code == 201, uploaded.text
    files_dir = app.state.settings.data_dir / "groups" / gid / "files"
    stored = [
        path
        for path in files_dir.iterdir()
        if path.is_file() and not path.name.startswith(".")
    ]
    assert len(stored) == 1
    (files_dir / ".partial.txt").write_bytes(b"PARTIAL-SECRET")
    path = f"/api/admin/groups/{gid}/export"
    assert_error(client.get(path, headers=bearer(teacher["token"])), 403, "forbidden")
    assert_error(client.get(path, headers=bearer(student["token"])), 403, "forbidden")

    settings = app.state.settings
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, gid)
        try:
            group_db.execute("PRAGMA wal_autocheckpoint = 0")
            task_service.create_task(
                group_db,
                common,
                app.state.clock,
                group_id=gid,
                actor_kind="assistant",
                actor_user_id=None,
                title="导出可见任务",
            )
            wal = files_dir.parent / "group.db-wal"
            assert wal.is_file() and wal.stat().st_size > 0
            raw = tmp_path / "raw-group.db"
            shutil.copyfile(files_dir.parent / "group.db", raw)
            assert "导出可见任务" not in _titles(raw)
            exported = client.get(path, headers=bearer(admin["token"]))
        finally:
            group_db.close()
    finally:
        common.close()

    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("application/zip")
    disposition = exported.headers["content-disposition"]
    assert "attachment" in disposition
    assert gid in disposition
    assert b"password_hash" not in exported.content
    assert b"token_hash" not in exported.content
    assert b"scrypt$" not in exported.content
    assert b"PARTIAL-SECRET" not in exported.content
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        names = archive.namelist()
        assert "group.db" in names
        assert "common.db" not in names
        assert f"files/{stored[0].name}" in names
        assert all(not name.startswith("files/.") for name in names)
        assert archive.read(f"files/{stored[0].name}") == _FILE.encode()
        snapshot = archive.read("group.db")
    assert b"password_hash" not in snapshot
    db_path = tmp_path / "exported.db"
    db_path.write_bytes(snapshot)
    assert "导出可见任务" in _titles(db_path)
    assert_error(
        client.get("/api/admin/groups/abcdefghijklmnop/export", headers=bearer(admin["token"])),
        404,
        "not_found",
    )


def test_admin_delete_removes_the_group(client, app, admin) -> None:
    group = _group(client, admin, "将删除")
    other = _group(client, admin, "留下")
    teacher = _staff(client, admin, "teacher", "teacher")
    ta = _staff(client, admin, "ta1", "ta")
    student = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    _insert_usage(app, gid, "2026-01-01T01:00:00Z", 3, 4)
    directory = app.state.settings.data_dir / "groups" / gid
    assert directory.is_dir()
    for token in (teacher["token"], ta["token"], student["token"]):
        assert_error(
            client.delete(f"/api/admin/groups/{other['id']}", headers=bearer(token)),
            403,
            "forbidden",
        )
    assert (app.state.settings.data_dir / "groups" / other["id"]).is_dir()

    deleted = client.delete(f"/api/admin/groups/{gid}", headers=bearer(admin["token"]))
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"ok": True}
    assert "password_hash" not in deleted.text
    assert not directory.exists()
    assert_error(
        client.get(f"/api/groups/{gid}", headers=bearer(student["token"])),
        404,
        "not_found",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/tasks", headers=bearer(student["token"])),
        404,
        "not_found",
    )
    assert_error(
        client.get(f"/api/groups/{gid}/messages", headers=bearer(student["token"])),
        404,
        "not_found",
    )
    listing = client.get("/api/groups", headers=bearer(student["token"]))
    assert listing.status_code == 200, listing.text
    assert listing.json()["groups"] == []
    overview = client.get("/api/overview", headers=bearer(teacher["token"]))
    assert [item["id"] for item in overview.json()["groups"]] == [other["id"]]
    still = client.get(f"/api/groups/{other['id']}", headers=bearer(admin["token"]))
    assert still.status_code == 200, still.text
    assert_error(
        client.get(f"/api/admin/groups/{gid}/export", headers=bearer(admin["token"])),
        404,
        "not_found",
    )
    assert_error(
        client.get(f"/api/admin/usage?group_id={gid}", headers=bearer(admin["token"])),
        404,
        "not_found",
    )
    common = open_common(app.state.settings.data_dir)
    try:
        groups = common.execute("SELECT COUNT(*) FROM groups WHERE id = ?", (gid,)).fetchone()[0]
        members = common.execute(
            "SELECT COUNT(*) FROM memberships WHERE group_id = ?",
            (gid,),
        ).fetchone()[0]
        usage = common.execute(
            "SELECT COUNT(*) FROM usage_log WHERE group_id = ?",
            (gid,),
        ).fetchone()[0]
        assert groups == 0
        assert members == 0
        assert usage == 0
    finally:
        common.close()


def _plant_reports(app, gid: str) -> int:
    def run(group_db, _common) -> int:
        insert_report(
            group_db,
            kind="weekly",
            period_start="2025-12-25T00:00:00Z",
            period_end="2026-01-01T00:00:00Z",
            content=f"第一份周报{_REPORT}",
            created_by_kind="assistant",
            created_by_user_id=None,
            created_at="2026-01-01T00:00:00Z",
        )
        latest = insert_report(
            group_db,
            kind="weekly",
            period_start="2026-01-01T00:00:00Z",
            period_end="2026-01-08T00:00:00Z",
            content=f"第二份周报{_REPORT}",
            created_by_kind="assistant",
            created_by_user_id=None,
            created_at="2026-01-01T00:10:00Z",
        )
        insert_report(
            group_db,
            kind="minutes",
            period_start="2026-01-01T00:00:00Z",
            period_end="2026-01-01T01:00:00Z",
            content=_MINUTES,
            created_by_kind="assistant",
            created_by_user_id=None,
            created_at="2026-01-01T00:20:00Z",
        )
        return int(latest["id"])

    return _with_group(app, gid, run)


def _plant_usage(app, gid: str, other_id: str) -> None:
    def run(_group_db, common) -> None:
        _write_usage(common, gid, "2026-01-01T01:00:00Z", 10, 5)
        _write_usage(common, gid, "2025-12-31T12:00:00Z", 40, 60)
        _write_usage(common, other_id, "2026-01-01T01:00:00Z", 4, 0)

    _with_group(app, gid, run)


def _insert_usage(app, gid: str, created_at: str, prompt: int, completion: int) -> None:
    common = open_common(app.state.settings.data_dir)
    try:
        _write_usage(common, gid, created_at, prompt, completion)
    finally:
        common.close()


def _write_usage(
    common: sqlite3.Connection,
    gid: str,
    created_at: str,
    prompt: int,
    completion: int,
) -> None:
    common.execute(
        """
        INSERT INTO usage_log (
            group_id, kind, model, prompt_tokens, completion_tokens, created_at
        ) VALUES (?, 'reply', 'scripted', ?, ?, ?)
        """,
        (gid, prompt, completion, created_at),
    )


def _with_group(app, gid: str, fn):
    common = open_common(app.state.settings.data_dir)
    try:
        group_db = open_group_db(app.state.settings.data_dir, common, gid)
        try:
            return fn(group_db, common)
        finally:
            group_db.close()
    finally:
        common.close()


def _upload_text(client: TestClient, token: str, gid: str, filename: str, payload: bytes):
    return client.post(
        f"/api/groups/{gid}/files",
        headers=bearer(token),
        files={"file": (filename, payload, "text/plain")},
    )


def _titles(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        try:
            rows = conn.execute("SELECT title FROM tasks").fetchall()
        except sqlite3.OperationalError:
            return []
        return [row[0] for row in rows]
    finally:
        conn.close()
