"""Deadline reminders and weekly reports. The clock is injected; nothing sleeps until Sunday."""

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from tests.conftest import ADMIN_PASSWORD, MutableClock, bearer
from tests.scripted_model import ScriptedModel, Step
from tests.test_assistant import _insert_usage, _usage
from tests.test_messages import _group, _register
from tests.test_realtime import _ready

from harness.app import create_app
from harness.assistant.texts import REPORT_FAILURE_TEXT, REPORT_QUOTA_TEXT
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import initialize_group_storage, open_group_db
from harness.scheduler.timing import (
    WEEKLY_CATCHUP_WEEKS,
    due_reminder_kind,
    due_weeks,
    in_quiet_hours,
    stagger_offset,
)
from harness.services.accounts import create_user
from harness.services.tasks import create_task
from harness.timeutil import format_utc


def test_quiet_hours_follow_the_business_clock() -> None:
    zone = "Asia/Shanghai"

    def at(hour: int, minute: int) -> datetime:
        local = datetime(2026, 1, 6, hour, minute, tzinfo=ZoneInfo(zone))
        return local.astimezone(UTC)

    assert in_quiet_hours(at(23, 0), zone, "23:00", "08:00") is True
    assert in_quiet_hours(at(0, 30), zone, "23:00", "08:00") is True
    assert in_quiet_hours(at(7, 59), zone, "23:00", "08:00") is True
    assert in_quiet_hours(at(8, 0), zone, "23:00", "08:00") is False
    assert in_quiet_hours(at(22, 59), zone, "23:00", "08:00") is False
    assert in_quiet_hours(at(12, 0), zone, "12:00", "13:00") is True
    assert in_quiet_hours(at(13, 0), zone, "12:00", "13:00") is False


def test_due_reminder_kind_keeps_only_the_latest_stage() -> None:
    due = datetime(2026, 1, 10, 12, tzinfo=UTC)
    assert due_reminder_kind(due, due - timedelta(hours=24, seconds=1), set()) is None
    assert due_reminder_kind(due, due - timedelta(hours=24), set()) == "before_24h"
    assert due_reminder_kind(due, due - timedelta(hours=2), set()) == "before_2h"
    assert due_reminder_kind(due, due - timedelta(hours=2), {"before_24h"}) == "before_2h"
    assert due_reminder_kind(due, due, {"before_24h", "before_2h"}) == "overdue"
    assert due_reminder_kind(due, due + timedelta(days=2), set()) == "overdue_2"
    assert due_reminder_kind(due, due + timedelta(days=2), {"overdue_2"}) is None
    assert due_reminder_kind(due, due + timedelta(days=10), set()) == "overdue_3"


def test_weekly_catch_up_is_capped_and_skips_a_future_slot() -> None:
    created = datetime(2025, 1, 1, tzinfo=UTC)
    wednesday = datetime(2026, 1, 7, 12, tzinfo=UTC)
    windows = due_weeks(wednesday, created, "UTC", 6, "20:00", 0)
    assert len(windows) == WEEKLY_CATCHUP_WEEKS == 8
    assert windows[-1].slot == datetime(2026, 1, 4, 20, tzinfo=UTC)
    assert windows[0].slot == datetime(2025, 11, 16, 20, tzinfo=UTC)

    sunday = datetime(2026, 1, 4, 20, tzinfo=UTC)
    again = due_weeks(sunday, created, "UTC", 6, "20:00", 0)
    assert len(again) == 8
    assert again[-1].slot == sunday

    created_after = datetime(2026, 1, 4, 21, tzinfo=UTC)
    assert due_weeks(datetime(2026, 1, 5, 9, tzinfo=UTC), created_after, "UTC", 6, "20:00", 0) == []


def test_stagger_offset_is_stable() -> None:
    assert stagger_offset("a" * 16, 1) == 0
    offset = stagger_offset("abc123def456ghij", 15)
    assert stagger_offset("abc123def456ghij", 15) == offset
    assert 0 <= offset < 15


def test_scheduler_loop_runs_on_startup_without_waiting(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 6, 12, tzinfo=UTC)
    clock.moment = due - timedelta(hours=24)
    group_id = "a" * 16
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        scheduler_interval_seconds=3600,
        _env_file=None,
    )
    _provision(settings, [(group_id, "启动组")], created_at="2026-01-01T00:00:00Z")
    _task(settings, clock, group_id, title="启动检查", due=due)
    app = create_app(settings, clock=clock.now, scheduler_autostart=True)
    with TestClient(app):
        app.state.scheduler.wait_ticks(1)
        assert app.state.scheduler.started is True
    messages = _db_messages(settings, group_id)
    assert len(messages) == 1
    assert messages[0]["sender_kind"] == "assistant"
    assert "【截止提醒】" in messages[0]["content"]
    assert "将在 24 小时内到期" in messages[0]["content"]
    assert "（UTC）" in messages[0]["content"]


def test_reminders_follow_each_stage_and_do_not_call_the_model(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 10, 12, tzinfo=UTC)
    clock.moment = due - timedelta(hours=30)
    model = ScriptedModel([Step(text="不该调用模型")])
    with _boot(tmp_path, clock, model=model, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        task = _task(
            settings,
            clock,
            gid,
            title="交实验",
            due=due,
            assignee_id=alice["user"]["id"],
        )
        token = alice["token"]

        app.state.scheduler.check_now()
        assert _messages(client, token, gid) == []

        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due - timedelta(hours=24),
            kind="before_24h",
            phrase="将在 24 小时内到期",
            user_id=alice["user"]["id"],
            count=1,
        )
        clock.moment = due - timedelta(hours=20)
        app.state.scheduler.check_now()
        assert len(_messages(client, token, gid)) == 1

        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due - timedelta(hours=2),
            kind="before_2h",
            phrase="将在 2 小时内到期",
            user_id=alice["user"]["id"],
            count=2,
        )
        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due,
            kind="overdue",
            phrase="已经到期",
            user_id=alice["user"]["id"],
            count=3,
        )
        clock.moment = due + timedelta(hours=12)
        app.state.scheduler.check_now()
        assert len(_messages(client, token, gid)) == 3

        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due + timedelta(days=1),
            kind="overdue_1",
            phrase="已逾期 1 天",
            user_id=alice["user"]["id"],
            count=4,
        )
        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due + timedelta(days=2),
            kind="overdue_2",
            phrase="已逾期 2 天",
            user_id=alice["user"]["id"],
            count=5,
        )
        _advance_stage(
            app,
            client,
            token,
            gid,
            settings,
            clock,
            moment=due + timedelta(days=3),
            kind="overdue_3",
            phrase="已逾期 3 天",
            user_id=alice["user"]["id"],
            count=6,
        )
        clock.moment = due + timedelta(days=4)
        app.state.scheduler.check_now()
        assert len(_messages(client, token, gid)) == 6
        assert [row[1] for row in _sent(settings, gid)] == [
            "before_24h",
            "before_2h",
            "overdue",
            "overdue_1",
            "overdue_2",
            "overdue_3",
        ]
        assert all(row[0] == task["id"] for row in _sent(settings, gid))
        assert model.calls == []
        assert _usage(settings, gid) == []


def test_catch_up_sends_only_the_latest_reminder(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 10, 12, tzinfo=UTC)
    clock.moment = due + timedelta(days=2)
    with _boot(tmp_path, clock, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        task = _task(
            settings,
            clock,
            group["id"],
            title="补交",
            due=due,
            assignee_id=alice["user"]["id"],
        )
        gid = group["id"]
        app.state.scheduler.check_now()
        messages = _messages(client, alice["token"], gid)
        assert len(messages) == 1
        assert "已逾期 2 天" in messages[0]["content"]
        assert "24 小时" not in messages[0]["content"]
        assert "2 小时" not in messages[0]["content"]
        assert "已经到期" not in messages[0]["content"]
        assert _sent(settings, gid) == [(task["id"], "overdue_2", format_utc(due))]
        app.state.scheduler.check_now()
        assert len(_messages(client, alice["token"], gid)) == 1
        clock.moment = due + timedelta(days=3)
        app.state.scheduler.check_now()
        assert [row[1] for row in _sent(settings, gid)] == ["overdue_2", "overdue_3"]
        clock.moment = due + timedelta(days=10)
        app.state.scheduler.check_now()
        assert [row[1] for row in _sent(settings, gid)] == ["overdue_2", "overdue_3"]


def test_one_check_merges_reminders_and_mentions_assignees(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 10, 12, tzinfo=UTC)
    clock.moment = due - timedelta(hours=24)
    with _boot(tmp_path, clock, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group["invite_code"], "bob", "鲍勃")
        gid = group["id"]
        _task(settings, clock, gid, title="甲任务", due=due, assignee_id=alice["user"]["id"])
        _task(settings, clock, gid, title="乙任务", due=due, assignee_id=bob["user"]["id"])
        with client.websocket_connect(f"/ws/groups/{gid}") as ws:
            _ready(ws, alice["token"])
            app.state.scheduler.check_now()
            event = ws.receive_json()
        assert event["type"] == "message.created"
        body = event["data"]
        assert body["sender"]["kind"] == "assistant"
        assert body["mention_assistant"] is False
        assert body["mentions"] == [alice["user"]["id"], bob["user"]["id"]]
        assert "《甲任务》" in body["content"]
        assert "《乙任务》" in body["content"]
        assert "@爱丽丝" in body["content"]
        assert "@鲍勃" in body["content"]
        assert _proactive(settings, gid) == ["reminder"]
        assert len(_sent(settings, gid)) == 2
        app.state.scheduler.check_now()
        assert len(_messages(client, alice["token"], gid)) == 1


def test_an_assignee_outside_the_group_is_not_mentioned(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 10, 12, tzinfo=UTC)
    clock.moment = due - timedelta(hours=24)
    with _boot(tmp_path, clock, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        task = _task(
            settings,
            clock,
            group_a["id"],
            title="甲组任务",
            due=due,
            assignee_id=alice["user"]["id"],
        )
        _set_assignee(settings, group_a["id"], task["id"], bob["user"]["id"])
        app.state.scheduler.check_now()
        messages = _messages(client, alice["token"], group_a["id"])
        assert len(messages) == 1
        assert messages[0]["mentions"] == []
        assert "负责人已不在本组" in messages[0]["content"]
        assert "@鲍勃" not in messages[0]["content"]
        assert _messages(client, bob["token"], group_b["id"]) == []


def test_changing_the_due_time_arms_the_reminder_again(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 10, 12, tzinfo=UTC)
    first_due = clock.moment + timedelta(hours=24)
    with _boot(tmp_path, clock, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        task = _task(
            settings,
            clock,
            group["id"],
            title="改期",
            due=first_due,
            assignee_id=alice["user"]["id"],
        )
        app.state.scheduler.check_now()
        assert _sent(settings, group["id"]) == [(task["id"], "before_24h", format_utc(first_due))]
        clock.moment = datetime(2026, 1, 10, 18, tzinfo=UTC)
        second_due = clock.moment + timedelta(hours=24)
        _set_due(settings, group["id"], task["id"], second_due)
        app.state.scheduler.check_now()
        assert _sent(settings, group["id"]) == [
            (task["id"], "before_24h", format_utc(first_due)),
            (task["id"], "before_24h", format_utc(second_due)),
        ]
        assert len(_messages(client, alice["token"], group["id"])) == 2


def test_done_tasks_and_archived_groups_are_not_reminded(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 8, 12, tzinfo=UTC)
    clock.moment = due
    with _boot(tmp_path, clock, configured=False) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        _task(settings, clock, group["id"], title="已完成", due=due, status="done")
        app.state.scheduler.check_now()
        assert _messages(client, alice["token"], group["id"]) == []
        _task(settings, clock, group["id"], title="还没做", due=due + timedelta(hours=24))
        _archive(settings, group["id"])
        clock.moment = due + timedelta(hours=24)
        app.state.scheduler.check_now()
        assert _messages(client, alice["token"], group["id"]) == []


def test_quiet_hours_defer_a_reminder_until_morning(tmp_path) -> None:
    clock = MutableClock()
    due = datetime(2026, 1, 1, 23, tzinfo=UTC)
    clock.moment = datetime(2025, 12, 31, 23, 30, tzinfo=UTC)
    with _boot(
        tmp_path,
        clock,
        configured=False,
        timezone="Asia/Shanghai",
    ) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        _task(
            settings,
            clock,
            group["id"],
            title="早起交",
            due=due,
            assignee_id=alice["user"]["id"],
        )
        app.state.scheduler.check_now()
        assert _messages(client, alice["token"], group["id"]) == []
        assert _sent(settings, group["id"]) == []
        clock.moment = datetime(2026, 1, 1, 0, tzinfo=UTC)
        app.state.scheduler.check_now()
        messages = _messages(client, alice["token"], group["id"])
        assert len(messages) == 1
        assert "将在 24 小时内到期" in messages[0]["content"]
        assert "2026-01-02 07:00（Asia/Shanghai）" in messages[0]["content"]
        assert _sent(settings, group["id"]) == [(1, "before_24h", format_utc(due))]


def test_daily_cap_defers_a_later_reminder_until_the_next_business_day(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 5, 10, tzinfo=UTC)
    with _boot(
        tmp_path,
        clock,
        configured=False,
        proactive_daily_limit=1,
    ) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        _task(
            settings,
            clock,
            gid,
            title="甲任务",
            due=datetime(2026, 1, 6, 10, tzinfo=UTC),
            assignee_id=alice["user"]["id"],
        )
        app.state.scheduler.check_now()
        assert len(_messages(client, alice["token"], gid)) == 1
        _task(
            settings,
            clock,
            gid,
            title="乙任务",
            due=datetime(2026, 1, 6, 16, tzinfo=UTC),
            assignee_id=alice["user"]["id"],
        )
        clock.moment = datetime(2026, 1, 5, 16, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert len(_messages(client, alice["token"], gid)) == 1
        clock.moment = datetime(2026, 1, 6, 9, tzinfo=UTC)
        app.state.scheduler.check_now()
        messages = _messages(client, alice["token"], gid)
        assert len(messages) == 2
        assert "《甲任务》" in messages[-1]["content"]
        assert "《乙任务》" in messages[-1]["content"]
        assert _proactive(settings, gid) == ["reminder", "reminder"]


def test_a_weekly_report_uses_a_proactive_slot(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 1, tzinfo=UTC)
    model = ScriptedModel([Step(text="本周周报")])
    with _boot(
        tmp_path,
        clock,
        model=model,
        weekly_stagger_minutes=1,
        proactive_daily_limit=1,
    ) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        clock.moment = datetime(2026, 1, 4, 20, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert [row["content"] for row in _report_rows(settings, gid)] == ["本周周报"]
        assert _proactive(settings, gid) == ["weekly"]
        _task(
            settings,
            clock,
            gid,
            title="当晚的任务",
            due=datetime(2026, 1, 5, 21, tzinfo=UTC),
            assignee_id=alice["user"]["id"],
        )
        clock.moment = datetime(2026, 1, 4, 21, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert _proactive(settings, gid) == ["weekly"]
        contents = [item["content"] for item in _messages(client, alice["token"], gid)]
        assert not any("截止提醒" in item for item in contents)
        clock.moment = datetime(2026, 1, 5, 9, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert any("截止提醒" in item["content"] for item in _messages(client, alice["token"], gid))
        assert len(_report_rows(settings, gid)) == 1
        assert len(model.calls) == 1


def test_weekly_reports_are_staggered_and_not_duplicated(tmp_path) -> None:
    early = _id_for_offset(0, 15)
    late = _id_for_offset(10, 15)
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 4, 19, tzinfo=UTC)
    model = ScriptedModel([Step(text="早组周报"), Step(text="晚组周报")])
    with _boot(tmp_path, clock, model=model, weekly_stagger_minutes=15) as (client, app, settings):
        del client
        _provision(
            settings,
            [(early, "早组"), (late, "晚组")],
            created_at="2026-01-01T00:00:00Z",
        )
        app.state.scheduler.check_now()
        assert _report_rows(settings, early) == []
        assert _report_rows(settings, late) == []
        clock.moment = datetime(2026, 1, 4, 20, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert [row["content"] for row in _report_rows(settings, early)] == ["早组周报"]
        assert _report_rows(settings, late) == []
        assert _report_rows(settings, early)[0]["period_start"] == "2025-12-29T00:00:00Z"
        assert _report_rows(settings, early)[0]["period_end"] == "2026-01-05T00:00:00Z"
        clock.moment = datetime(2026, 1, 4, 20, 10, tzinfo=UTC)
        app.state.scheduler.check_now()
        assert [row["content"] for row in _report_rows(settings, late)] == ["晚组周报"]
        assert len(_report_rows(settings, early)) == 1
        calls = len(model.calls)
        app.state.scheduler.check_now()
        assert len(model.calls) == calls
        assert len(_report_rows(settings, early)) == 1
        assert len(_report_rows(settings, late)) == 1


def test_missed_weekly_report_is_generated_once_after_restart(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 1, tzinfo=UTC)
    model = ScriptedModel([Step(text="补上的周报")])
    with _boot(tmp_path, clock, model=model, weekly_stagger_minutes=1) as (client, app, settings):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        gid = group["id"]
        clock.moment = datetime(2026, 1, 5, 9, tzinfo=UTC)
        with client.websocket_connect(f"/ws/groups/{gid}") as ws:
            _ready(ws, alice["token"])
            app.state.scheduler.check_now()
            events = [ws.receive_json() for _ in range(2)]
        assert [event["type"] for event in events] == ["report.created", "message.created"]
        report = events[0]["data"]
        assert report["content"] == "补上的周报"
        assert report["kind"] == "weekly"
        assert report["period_start"] == "2025-12-29T00:00:00Z"
        assert report["period_end"] == "2026-01-05T00:00:00Z"
        assert report["created_by"] == {"kind": "assistant", "user_id": None}
        assert events[1]["data"]["content"].startswith("【周报】")
        assert "补上的周报" in events[1]["data"]["content"]
        app.state.scheduler.check_now()
        assert len(model.calls) == 1
        listed = client.get(f"/api/groups/{gid}/reports", headers=bearer(alice["token"]))
        assert listed.status_code == 200, listed.text
        assert len(listed.json()["reports"]) == 1


def test_weekly_report_uses_the_business_timezone(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 4, 11, 59, tzinfo=UTC)
    model = ScriptedModel([Step(text="上海周报")])
    with _boot(
        tmp_path,
        clock,
        model=model,
        timezone="Asia/Shanghai",
        weekly_stagger_minutes=1,
    ) as (client, app, settings):
        del client
        group_id = "b" * 16
        _provision(settings, [(group_id, "上海组")], created_at="2026-01-01T00:00:00Z")
        app.state.scheduler.check_now()
        assert _report_rows(settings, group_id) == []
        assert model.calls == []
        clock.moment = datetime(2026, 1, 4, 12, tzinfo=UTC)
        app.state.scheduler.check_now()
        rows = _report_rows(settings, group_id)
        assert [row["content"] for row in rows] == ["上海周报"]
        assert rows[0]["period_start"] == "2025-12-28T16:00:00Z"
        assert rows[0]["period_end"] == "2026-01-04T16:00:00Z"


def test_a_group_created_after_the_slot_is_not_backfilled(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 5, 9, tzinfo=UTC)
    model = ScriptedModel([Step(text="不该有周报")])
    with _boot(tmp_path, clock, model=model, weekly_stagger_minutes=1) as (client, app, settings):
        del client
        group_id = "c" * 16
        _provision(settings, [(group_id, "新建")], created_at="2026-01-04T21:00:00Z")
        app.state.scheduler.check_now()
        assert _report_rows(settings, group_id) == []
        assert model.calls == []


def test_weekly_failure_and_quota_use_fixed_text_without_secrets(tmp_path, caplog) -> None:
    secret = "sk-SUPER-SECRET-VALUE"
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 4, 20, tzinfo=UTC)
    model = ScriptedModel(
        [
            Step(error=RuntimeError(f"provider said {secret}")),
            Step(error=RuntimeError(f"again {secret}")),
        ]
    )
    caplog.set_level(logging.WARNING)
    with _boot(
        tmp_path,
        clock,
        model=model,
        weekly_stagger_minutes=1,
        llm_api_key=secret,
    ) as (client, app, settings):
        del client
        group_id = "d" * 16
        _provision(settings, [(group_id, "失败组")], created_at="2026-01-01T00:00:00Z")
        app.state.scheduler.check_now()
        messages = _db_messages(settings, group_id)
        assert [row["content"] for row in messages] == [REPORT_FAILURE_TEXT]
        assert messages[0]["sender_kind"] == "system"
        assert _report_rows(settings, group_id) == []
        assert secret not in messages[0]["content"]
        assert secret not in caplog.text
        app.state.scheduler.check_now()
        assert [row["content"] for row in _db_messages(settings, group_id)] == [REPORT_FAILURE_TEXT]
        assert len(model.calls) == 2
        assert secret not in caplog.text


def test_weekly_report_stops_at_the_daily_token_limit(tmp_path) -> None:
    secret = "sk-SUPER-SECRET-VALUE"
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 4, 20, tzinfo=UTC)
    model = ScriptedModel([Step(text="不该调用")])
    with _boot(
        tmp_path,
        clock,
        model=model,
        weekly_stagger_minutes=1,
        daily_token_limit=5,
        llm_api_key=secret,
    ) as (client, app, settings):
        del client
        group_id = "e" * 16
        _provision(settings, [(group_id, "限额组")], created_at="2026-01-01T00:00:00Z")
        _insert_usage(settings, group_id, 5, "2026-01-04T20:00:00Z")
        app.state.scheduler.check_now()
        assert model.calls == []
        assert _report_rows(settings, group_id) == []
        assert [row["content"] for row in _db_messages(settings, group_id)] == [REPORT_QUOTA_TEXT]
        assert secret not in _db_messages(settings, group_id)[0]["content"]


def _advance_stage(
    app,
    client,
    token: str,
    gid: str,
    settings: Settings,
    clock: MutableClock,
    *,
    moment: datetime,
    kind: str,
    phrase: str,
    user_id: int,
    count: int,
) -> None:
    clock.moment = moment
    app.state.scheduler.check_now()
    messages = _messages(client, token, gid)
    assert len(messages) == count
    assert phrase in messages[-1]["content"]
    assert "【截止提醒】" in messages[-1]["content"]
    assert messages[-1]["mentions"] == [user_id]
    assert messages[-1]["mention_assistant"] is False
    assert _sent(settings, gid)[-1][1] == kind


@contextmanager
def _boot(tmp_path, clock: MutableClock, *, model=None, configured: bool = True, **settings_kwargs):
    api_key = settings_kwargs.pop("llm_api_key", "sk-test-not-real")
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone=settings_kwargs.pop("timezone", "UTC"),
        llm_base_url="http://127.0.0.1:9/v1" if configured else "",
        llm_api_key=api_key if configured else "",
        llm_model="fake-model" if configured else "",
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


def _admin(client: TestClient, app) -> dict:
    conn = open_common(app.state.settings.data_dir)
    try:
        create_user(
            conn,
            app.state.clock,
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


def _task(
    settings: Settings,
    clock: MutableClock,
    group_id: str,
    *,
    title: str,
    due: datetime,
    assignee_id: int | None = None,
    status: str = "todo",
) -> dict:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            saved = create_task(
                group_db,
                common,
                clock.now,
                group_id=group_id,
                actor_kind="assistant",
                actor_user_id=None,
                title=title,
                assignee_id=assignee_id,
                due_at=due,
                status=status,
            )
            return saved.task
        finally:
            group_db.close()
    finally:
        common.close()


def _provision(
    settings: Settings,
    groups: list[tuple[str, str]],
    *,
    created_at: str,
) -> None:
    common = open_common(settings.data_dir)
    try:
        admin = create_user(
            common,
            lambda: datetime(2026, 1, 1, tzinfo=UTC),
            username="admin",
            password=ADMIN_PASSWORD,
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        for index, (group_id, name) in enumerate(groups):
            common.execute(
                """
                INSERT INTO groups (
                    id, name, invite_code, archived, daily_token_limit, created_by, created_at
                ) VALUES (?, ?, ?, 0, NULL, ?, ?)
                """,
                (group_id, name, f"PLAN{index:06d}", admin["id"], created_at),
            )
            initialize_group_storage(settings.data_dir, common, group_id)
    finally:
        common.close()


def _id_for_offset(target: int, span: int) -> str:
    number = 0
    while number < 100_000:
        group_id = f"{number:016x}"
        if stagger_offset(group_id, span) == target:
            return group_id
        number += 1
    raise AssertionError(target)


def _set_due(settings: Settings, group_id: str, task_id: int, due: datetime) -> None:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            group_db.execute(
                "UPDATE tasks SET due_at = ? WHERE id = ?",
                (format_utc(due), task_id),
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _set_assignee(settings: Settings, group_id: str, task_id: int, user_id: int) -> None:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            group_db.execute(
                "UPDATE tasks SET assignee_id = ? WHERE id = ?",
                (user_id, task_id),
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _archive(settings: Settings, group_id: str) -> None:
    common = open_common(settings.data_dir)
    try:
        common.execute("UPDATE groups SET archived = 1 WHERE id = ?", (group_id,))
    finally:
        common.close()


def _messages(client: TestClient, token: str, gid: str) -> list[dict]:
    response = client.get(f"/api/groups/{gid}/messages", headers=bearer(token))
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def _db_messages(settings: Settings, group_id: str) -> list[dict]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            rows = group_db.execute(
                "SELECT sender_kind, content, mentions FROM messages ORDER BY id"
            ).fetchall()
            return [
                {
                    "sender_kind": row["sender_kind"],
                    "content": row["content"],
                    "mentions": row["mentions"],
                }
                for row in rows
            ]
        finally:
            group_db.close()
    finally:
        common.close()


def _sent(settings: Settings, group_id: str) -> list[tuple[int, str, str]]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            rows = group_db.execute(
                "SELECT task_id, kind, due_at FROM reminders_sent ORDER BY id"
            ).fetchall()
            return [(int(row["task_id"]), str(row["kind"]), str(row["due_at"])) for row in rows]
        finally:
            group_db.close()
    finally:
        common.close()


def _proactive(settings: Settings, group_id: str) -> list[str]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            rows = group_db.execute("SELECT kind FROM proactive_log ORDER BY id").fetchall()
            return [str(row["kind"]) for row in rows]
        finally:
            group_db.close()
    finally:
        common.close()


def _report_rows(settings: Settings, group_id: str) -> list[dict]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            rows = group_db.execute(
                """
                SELECT kind, period_start, period_end, content, created_by_kind
                FROM reports ORDER BY id
                """
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            group_db.close()
    finally:
        common.close()
