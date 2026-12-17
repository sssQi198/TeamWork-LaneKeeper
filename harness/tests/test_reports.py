"""On-demand reports, chunked summaries, and the create_report tool."""

import logging
from contextlib import contextmanager

from fastapi.testclient import TestClient
from tests.conftest import ADMIN_PASSWORD, MutableClock, assert_error, bearer
from tests.scripted_model import ScriptedModel, Step
from tests.test_assistant import _insert_usage, _usage
from tests.test_messages import _group, _register, _send, _staff
from tests.test_realtime import _ready

from harness.app import create_app
from harness.assistant.texts import (
    REPORT_FAILURE_TEXT,
    REPORT_NOT_CONFIGURED_TEXT,
    REPORT_QUOTA_TEXT,
)
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.services.accounts import create_user
from harness.services.tasks import create_task


def test_report_requests_are_validated(client, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    headers = bearer(alice["token"])
    gid = group["id"]
    listed = client.get(f"/api/groups/{gid}/reports", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"reports": []}
    assert_error(
        client.post(
            f"/api/groups/{gid}/reports",
            headers=headers,
            json={
                "kind": "minutes",
                "period_start": "2026-01-01T00:00:00Z",
                "period_end": "2026-01-02T00:00:00Z",
            },
        ),
        422,
        "model_not_configured",
    )
    assert REPORT_NOT_CONFIGURED_TEXT in client.post(
        f"/api/groups/{gid}/reports",
        headers=headers,
        json={
            "kind": "minutes",
            "period_start": "2026-01-01T00:00:00Z",
            "period_end": "2026-01-02T00:00:00Z",
        },
    ).text
    assert_error(
        client.post(
            f"/api/groups/{gid}/reports",
            headers=headers,
            json={
                "kind": "essay",
                "period_start": "2026-01-01T00:00:00Z",
                "period_end": "2026-01-02T00:00:00Z",
            },
        ),
        422,
        "invalid_report_kind",
    )
    assert_error(
        client.post(
            f"/api/groups/{gid}/reports",
            headers=headers,
            json={
                "kind": "minutes",
                "period_start": "2026-01-02T00:00:00Z",
                "period_end": "2026-01-01T00:00:00Z",
            },
        ),
        422,
        "invalid_period",
    )
    assert_error(
        client.post(
            f"/api/groups/{gid}/reports",
            headers=headers,
            json={
                "kind": "minutes",
                "period_start": "2026-01-01T00:00:00",
                "period_end": "2026-01-02T00:00:00Z",
            },
        ),
        422,
        "validation_error",
    )
    assert_error(
        client.post(
            f"/api/groups/{gid}/reports",
            headers=headers,
            json={
                "kind": "progress",
                "period_start": "2026-01-01T00:00:00Z",
                "period_end": "2026-06-01T00:00:00Z",
            },
        ),
        422,
        "invalid_period",
    )
    assert client.get(f"/api/groups/{gid}/reports", headers=headers).json() == {"reports": []}


def test_members_can_generate_reports_and_staff_cannot(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel([Step(text="会议纪要"), Step(text="进度总结")])
    with _boot(tmp_path, clock, model) as (client, app, settings):
        del app
        admin = _admin(client, settings, clock)
        group = _group(client, admin, "甲组")
        other = _group(client, admin, "乙组")
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        carol = _register(client, other["invite_code"], "carol", "卡萝")
        teacher = _staff(client, admin, "teacher", "teacher")
        ta = _staff(client, admin, "assistant", "ta")
        gid = group["id"]
        _seed_task(settings, clock, other["id"], carol["user"]["id"], "乙组秘密任务")
        assert _send(client, alice["token"], gid, "甲组讨论了接口").status_code == 201
        _seed_task(settings, clock, gid, alice["user"]["id"], "写接口说明")
        with client.websocket_connect(f"/ws/groups/{gid}") as ws:
            _ready(ws, alice["token"])
            created = client.post(
                f"/api/groups/{gid}/reports",
                headers=bearer(alice["token"]),
                json={
                    "kind": "minutes",
                    "period_start": "2026-01-01T08:00:00+08:00",
                    "period_end": "2026-01-02T08:00:00+08:00",
                },
            )
            assert created.status_code == 201, created.text
            event = ws.receive_json()
        report = created.json()
        assert event["type"] == "report.created"
        assert event["data"]["id"] == report["id"]
        assert set(report) == {
            "id",
            "kind",
            "period_start",
            "period_end",
            "content",
            "created_by",
            "created_at",
        }
        assert report["kind"] == "minutes"
        assert report["content"] == "会议纪要"
        assert report["period_start"] == "2026-01-01T00:00:00Z"
        assert report["period_end"] == "2026-01-02T00:00:00Z"
        assert report["created_by"] == {"kind": "user", "user_id": alice["user"]["id"]}
        assert "写接口说明" in model.calls[0].input_text
        assert "甲组讨论了接口" in model.calls[0].input_text
        assert "乙组秘密任务" not in model.calls[0].input_text
        assert "乙组" not in model.calls[0].input_text
        listed = client.get(f"/api/groups/{gid}/reports", headers=bearer(teacher["token"]))
        assert listed.status_code == 200, listed.text
        assert listed.json() == {"reports": [report]}
        detail = client.get(
            f"/api/groups/{gid}/reports/{report['id']}",
            headers=bearer(ta["token"]),
        )
        assert detail.status_code == 200, detail.text
        assert detail.json() == report
        assert_error(
            client.post(
                f"/api/groups/{gid}/reports",
                headers=bearer(teacher["token"]),
                json=_period("minutes"),
            ),
            403,
            "forbidden",
        )
        assert_error(
            client.post(
                f"/api/groups/{gid}/reports",
                headers=bearer(ta["token"]),
                json=_period("weekly"),
            ),
            403,
            "forbidden",
        )
        assert_error(
            client.post(
                f"/api/groups/{gid}/reports",
                headers=bearer(admin["token"]),
                json=_period("progress"),
            ),
            403,
            "forbidden",
        )
        assert_error(
            client.get(f"/api/groups/{gid}/reports", headers=bearer(carol["token"])),
            403,
            "forbidden",
        )
        assert_error(
            client.get(
                f"/api/groups/{gid}/reports/999",
                headers=bearer(alice["token"]),
            ),
            404,
            "not_found",
        )
        progress = client.post(
            f"/api/groups/{gid}/reports",
            headers=bearer(alice["token"]),
            json=_period("progress"),
        )
        assert progress.status_code == 201, progress.text
        assert progress.json()["content"] == "进度总结"
        assert "会议纪要" in model.calls[1].input_text
        assert "乙组秘密任务" not in model.calls[1].input_text


def test_duplicate_weekly_period_is_rejected_without_a_second_model_call(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel([Step(text="唯一周报")])
    with _boot(tmp_path, clock, model) as (client, app, _settings):
        del app
        admin = _admin(client, _settings, clock)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        body = {
            "kind": "weekly",
            "period_start": "2025-12-29T00:00:00Z",
            "period_end": "2026-01-05T00:00:00Z",
        }
        created = client.post(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
            json=body,
        )
        assert created.status_code == 201, created.text
        assert_error(
            client.post(
                f"/api/groups/{group['id']}/reports",
                headers=bearer(alice["token"]),
                json=body,
            ),
            422,
            "weekly_report_exists",
        )
        assert len(model.calls) == 1
        listed = client.get(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
        )
        assert [item["content"] for item in listed.json()["reports"]] == ["唯一周报"]


def test_long_chats_are_summarized_in_chunks_then_merged(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel(
        [
            Step(text="段一"),
            Step(text="段二"),
            Step(text="段三"),
            Step(text="合并正文"),
        ]
    )
    with _boot(tmp_path, clock, model, report_chunk_messages=2) as (client, app, settings):
        del app
        admin = _admin(client, settings, clock)
        group = _group(client, admin, "甲组")
        other = _group(client, admin, "乙组")
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        carol = _register(client, other["invite_code"], "carol", "卡萝")
        gid = group["id"]
        for text in ("消息甲", "消息乙", "消息丙", "消息丁", "消息戊"):
            assert _send(client, alice["token"], gid, text).status_code == 201
        assert _send(client, carol["token"], other["id"], "乙组独有内容").status_code == 201
        _seed_task(settings, clock, gid, alice["user"]["id"], "写周报材料")
        _seed_task(settings, clock, other["id"], carol["user"]["id"], "乙组秘密任务")
        created = client.post(
            f"/api/groups/{gid}/reports",
            headers=bearer(alice["token"]),
            json=_period("minutes"),
        )
        assert created.status_code == 201, created.text
        assert created.json()["content"] == "合并正文"
        assert len(model.calls) == 4
        first, second, third, merged = (call.input_text for call in model.calls)
        assert "消息甲" in first and "消息乙" in first
        assert "消息丙" not in first
        assert "消息丙" in second and "消息丁" in second
        assert "消息甲" not in second
        assert "消息戊" in third
        assert "消息甲" not in third and "消息丙" not in third
        assert "段一" in merged and "段二" in merged and "段三" in merged
        assert "写周报材料" in merged
        assert "乙组独有内容" not in merged
        assert "乙组秘密任务" not in merged
        assert all("乙组独有内容" not in call.input_text for call in model.calls)
        assert [row["kind"] for row in _usage(settings, gid)] == [
            "report",
            "report",
            "report",
            "report",
        ]
        assert _usage(settings, other["id"]) == []


def test_report_text_and_logs_do_not_contain_secrets(tmp_path, caplog) -> None:
    secret = "sk-SUPER-SECRET-VALUE"
    github = "ghp_SUPER_SECRET"
    clock = MutableClock()
    model = ScriptedModel([Step(text=f"纪要里写了 {secret} 以及 {github}")])
    caplog.set_level(logging.DEBUG)
    with _boot(tmp_path, clock, model, llm_api_key=secret, github_token=github) as (
        client,
        app,
        settings,
    ):
        del app
        admin = _admin(client, settings, clock)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        created = client.post(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
            json=_period("minutes"),
        )
        assert created.status_code == 201, created.text
        assert secret not in created.text
        assert github not in created.text
        assert "**********" in created.json()["content"]
        assert secret not in model.calls[0].input_text
        assert github not in model.calls[0].input_text
        assert secret not in caplog.text
        assert github not in caplog.text


def test_report_failure_hides_the_exception(tmp_path, caplog) -> None:
    secret = "sk-SUPER-SECRET-VALUE"
    github = "ghp_SUPER_SECRET"
    clock = MutableClock()
    failing = ScriptedModel([Step(error=RuntimeError(f"exploded {secret} {github}"))])
    caplog.set_level(logging.DEBUG)
    with _boot(tmp_path, clock, failing, llm_api_key=secret, github_token=github) as (
        client,
        app,
        settings,
    ):
        del app
        admin = _admin(client, settings, clock)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        response = client.post(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
            json=_period("progress"),
        )
        assert_error(response, 422, "report_failed")
        assert REPORT_FAILURE_TEXT in response.text
        assert secret not in response.text
        assert github not in response.text
        assert secret not in caplog.text
        assert github not in caplog.text
        listed = client.get(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
        )
        assert listed.json() == {"reports": []}


def test_report_generation_stops_at_the_daily_token_limit(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel([Step(text="不该出现")])
    with _boot(tmp_path, clock, model, daily_token_limit=4) as (client, app, settings):
        del app
        admin = _admin(client, settings, clock)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        _insert_usage(settings, group["id"], 4, "2026-01-01T00:00:00Z")
        response = client.post(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
            json=_period("minutes"),
        )
        assert_error(response, 429, "quota_exceeded")
        assert REPORT_QUOTA_TEXT in response.text
        assert model.calls == []
        listed = client.get(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
        )
        assert listed.json() == {"reports": []}


def test_create_report_tool_writes_only_the_bound_group(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel(
        [
            Step(
                tool_name="create_report",
                arguments={
                    "kind": "minutes",
                    "period_start": "2025-12-01T00:00:00Z",
                    "period_end": "2026-02-01T00:00:00Z",
                },
            ),
            Step(text="纪要正文"),
            Step(text="已经写好纪要"),
        ]
    )
    with _boot(tmp_path, clock, model) as (client, app, settings):
        admin = _admin(client, settings, clock)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        _seed_task(settings, clock, group_b["id"], bob["user"]["id"], "乙组秘密任务")
        assert _send(client, bob["token"], group_b["id"], "乙组独有内容").status_code == 201
        assert _send(client, alice["token"], group_a["id"], "甲组要记下来").status_code == 201
        posted = _send(client, alice["token"], group_a["id"], "@助手 写一份会议纪要")
        assert posted.status_code == 201, posted.text
        app.state.assistant.wait_idle()
        listed = client.get(
            f"/api/groups/{group_a['id']}/reports",
            headers=bearer(alice["token"]),
        )
        assert listed.status_code == 200, listed.text
        reports = listed.json()["reports"]
        assert len(reports) == 1
        assert reports[0]["kind"] == "minutes"
        assert reports[0]["content"] == "纪要正文"
        assert reports[0]["created_by"] == {"kind": "assistant", "user_id": None}
        assert _messages_text(client, alice["token"], group_a["id"]).endswith("已经写好纪要")
        bob_reports = client.get(
            f"/api/groups/{group_b['id']}/reports",
            headers=bearer(bob["token"]),
        )
        assert bob_reports.json() == {"reports": []}
        combined = "\n".join(call.input_text for call in model.calls)
        assert "甲组要记下来" in combined
        assert "乙组秘密任务" not in combined
        assert "乙组独有内容" not in combined
        assert [row["kind"] for row in _usage(settings, group_a["id"])] == [
            "reply",
            "report",
            "reply",
        ]
        assert _usage(settings, group_b["id"]) == []
        assert "create_report" in model.calls[0].tool_names


def test_create_report_tool_does_not_write_a_weekly_report(tmp_path) -> None:
    clock = MutableClock()
    model = ScriptedModel(
        [
            Step(
                tool_name="create_report",
                arguments={
                    "kind": "weekly",
                    "period_start": "2025-12-29T00:00:00Z",
                    "period_end": "2026-01-05T00:00:00Z",
                    "group_id": "bbbbbbbbbbbbbbbb",
                },
            ),
            Step(text="不能写周报"),
        ]
    )
    with _boot(tmp_path, clock, model) as (client, app, settings):
        admin = _admin(client, settings, clock)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        assert _send(client, alice["token"], group["id"], "@助手 写周报").status_code == 201
        app.state.assistant.wait_idle()
        assert _messages_text(client, alice["token"], group["id"]).endswith("不能写周报")
        listed = client.get(
            f"/api/groups/{group['id']}/reports",
            headers=bearer(alice["token"]),
        )
        assert listed.json() == {"reports": []}
        assert [row["kind"] for row in _usage(settings, group["id"])] == ["reply", "reply"]
        assert "group_id" not in model.calls[0].tool_names


def _period(kind: str) -> dict:
    return {
        "kind": kind,
        "period_start": "2025-12-01T00:00:00Z",
        "period_end": "2026-02-01T00:00:00Z",
    }


def _messages_text(client: TestClient, token: str, gid: str) -> str:
    response = client.get(f"/api/groups/{gid}/messages", headers=bearer(token))
    assert response.status_code == 200, response.text
    return "\n".join(item["content"] for item in response.json()["messages"])


def _seed_task(
    settings: Settings,
    clock: MutableClock,
    group_id: str,
    user_id: int,
    title: str,
) -> None:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            create_task(
                group_db,
                common,
                clock.now,
                group_id=group_id,
                actor_kind="user",
                actor_user_id=user_id,
                title=title,
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _admin(client: TestClient, settings: Settings, clock: MutableClock) -> dict:
    conn = open_common(settings.data_dir)
    try:
        create_user(
            conn,
            clock.now,
            username="admin",
            password=ADMIN_PASSWORD,
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
    finally:
        conn.close()
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()


@contextmanager
def _boot(tmp_path, clock: MutableClock, model: ScriptedModel, **settings_kwargs):
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key=settings_kwargs.pop("llm_api_key", "sk-test-not-real"),
        llm_model="fake-model",
        github_token=settings_kwargs.pop("github_token", ""),
        daily_token_limit=settings_kwargs.pop("daily_token_limit", 200_000),
        _env_file=None,
        **settings_kwargs,
    )
    app = create_app(
        settings,
        clock=clock.now,
        assistant_model=model,
        scheduler_autostart=False,
    )
    with TestClient(app) as client:
        yield client, app, settings
