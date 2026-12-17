"""Project assistant: scripted model, no network, no real sleeps."""

import asyncio
import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime

from agents import OpenAIChatCompletionsModel
from fastapi.testclient import TestClient
from tests.conftest import ADMIN_PASSWORD, MutableClock, bearer
from tests.scripted_model import ScriptedModel, Step
from tests.test_messages import _group, _register, _send
from tests.test_realtime import _ready

from harness.app import create_app
from harness.assistant.model import build_chat_model, close_chat_model
from harness.assistant.texts import (
    FAILURE_TEXT,
    NOT_CONFIGURED_TEXT,
    QUOTA_TEXT,
)
from harness.assistant.tools import build_tools
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.realtime.hub import EventHub
from harness.services.accounts import create_user
from harness.services.tasks import create_task


class StatusError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code


def test_tool_schemas_do_not_accept_a_group_id(tmp_path) -> None:
    tools = build_tools(
        data_dir=tmp_path,
        group_id="a" * 16,
        clock=lambda: datetime(2026, 1, 1, tzinfo=UTC),
        hub=EventHub(),
        assistant_name="助手",
    )
    assert [tool.name for tool in tools] == [
        "list_tasks",
        "create_task",
        "update_task",
        "delete_task",
        "search_messages",
        "get_messages",
        "list_members",
        "create_report",
        "list_files",
        "read_file",
        "get_github_activity",
    ]
    for tool in tools:
        properties = tool.params_json_schema.get("properties", {})
        assert "group_id" not in properties
        for name in properties:
            assert "group" not in name


def test_build_chat_model_uses_chat_completions_and_the_base_url(tmp_path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key="sk-test-not-real",
        llm_model="demo-model",
        _env_file=None,
    )
    model = build_chat_model(settings)
    try:
        assert isinstance(model, OpenAIChatCompletionsModel)
        assert model.model == "demo-model"
        assert model._client.max_retries == 0
        assert str(model._client.base_url).rstrip("/") == "http://127.0.0.1:9/v1"
        assert (
            str(model._client._prepare_url("/chat/completions"))
            == "http://127.0.0.1:9/v1/chat/completions"
        )
    finally:
        asyncio.run(close_chat_model(model))


def test_build_chat_model_uses_deepseek_defaults_without_the_network(tmp_path) -> None:
    blank = _llm_settings(tmp_path / "blank", provider="deepseek")
    assert blank.llm_configured is True
    _assert_chat_target(
        blank,
        "https://api.deepseek.com",
        "deepseek-chat",
    )

    explicit = _llm_settings(
        tmp_path / "explicit",
        provider="deepseek",
        base_url="https://proxy.example/v1/",
        model_name="custom-model",
    )
    _assert_chat_target(
        explicit,
        "https://proxy.example/v1",
        "custom-model",
    )

    normalized = _llm_settings(
        tmp_path / "normalized",
        base_url="https://api.deepseek.com/v1///",
        model_name="deepseek-reasoner",
    )
    _assert_chat_target(
        normalized,
        "https://api.deepseek.com",
        "deepseek-reasoner",
    )


def test_deepseek_without_a_key_is_not_configured(tmp_path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone="UTC",
        llm_provider="deepseek",
        _env_file=None,
    )
    assert settings.llm_configured is False


def test_unconfigured_mention_replies_with_fixed_text(client, app, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice", "爱丽丝")
    gid = group["id"]
    with client.websocket_connect(f"/ws/groups/{gid}") as ws:
        _ready(ws, alice["token"])
        plain = _send(client, alice["token"], gid, "普通消息")
        assert plain.status_code == 201, plain.text
        app.state.assistant.wait_idle()
        assert ws.receive_json()["data"]["content"] == "普通消息"

        hinted = _send(client, alice["token"], gid, "请 @助手 看一下")
        assert hinted.status_code == 201, hinted.text
        assert hinted.json()["mention_assistant"] is True
        assert hinted.json()["sender"]["kind"] == "user"
        app.state.assistant.wait_idle()
        events = [ws.receive_json() for _ in range(4)]

    assert [event["type"] for event in events] == [
        "message.created",
        "assistant.status",
        "message.created",
        "assistant.status",
    ]
    assert events[1]["data"] == {"phase": "started"}
    assert events[3]["data"] == {"phase": "finished"}
    reply = events[2]["data"]
    assert reply["sender"] == {"kind": "assistant", "user_id": None, "display_name": "助手"}
    assert reply["content"] == NOT_CONFIGURED_TEXT
    listed = client.get(f"/api/groups/{gid}/messages", headers=bearer(alice["token"]))
    assert [item["content"] for item in listed.json()["messages"]] == [
        "普通消息",
        "请 @助手 看一下",
        NOT_CONFIGURED_TEXT,
    ]
    assert _usage(app.state.settings, gid) == []


def test_mention_creates_a_task_and_replies_in_this_group_only(tmp_path) -> None:
    model = ScriptedModel()
    with _serve(tmp_path, model) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        patched = client.patch(
            "/api/me",
            headers=bearer(alice["token"]),
            json={"github_login": "alice-gh"},
        )
        assert patched.status_code == 200, patched.text
        _seed_task(settings, group_b["id"], bob["user"]["id"], "乙组秘密任务")
        model.steps.extend(
            [
                Step(
                    tool_name="create_task",
                    arguments={
                        "title": "读论文",
                        "description": "第三章",
                        "status": "todo",
                        "assignee_id": alice["user"]["id"],
                        "due_at": "2026-01-02T00:00:00Z",
                    },
                    prompt_tokens=11,
                    completion_tokens=4,
                ),
                Step(text="已创建任务：读论文", prompt_tokens=5, completion_tokens=7),
            ]
        )
        with (
            client.websocket_connect(f"/ws/groups/{group_a['id']}") as alice_ws,
            client.websocket_connect(f"/ws/groups/{group_b['id']}") as bob_ws,
        ):
            _ready(alice_ws, alice["token"])
            _ready(bob_ws, bob["token"])
            posted = _send(client, alice["token"], group_a["id"], "@助手 请建一个读论文的任务")
            assert posted.status_code == 201, posted.text
            assert posted.json()["sender"]["kind"] == "user"
            app.state.assistant.wait_idle()
            events = [alice_ws.receive_json() for _ in range(5)]
            bob_ws.send_json({"type": "ping"})
            assert bob_ws.receive_json() == {"type": "pong"}

        assert [event["type"] for event in events] == [
            "message.created",
            "assistant.status",
            "task.created",
            "message.created",
            "assistant.status",
        ]
        assert events[1]["data"] == {"phase": "started"}
        assert events[4]["data"] == {"phase": "finished"}
        assert events[2]["data"]["title"] == "读论文"
        assert events[2]["data"]["created_by"] == {"kind": "assistant", "user_id": None}
        assert events[3]["data"]["content"] == "已创建任务：读论文"
        assert events[3]["data"]["sender"]["kind"] == "assistant"

        detail = client.get(
            f"/api/groups/{group_a['id']}/tasks/1",
            headers=bearer(alice["token"]),
        )
        assert detail.status_code == 200, detail.text
        task = detail.json()
        assert task["title"] == "读论文"
        assert task["description"] == "第三章"
        assert task["assignee_id"] == alice["user"]["id"]
        assert task["due_at"] == "2026-01-02T00:00:00Z"
        assert task["created_by"] == {"kind": "assistant", "user_id": None}
        assert task["activity"][0]["actor"] == {"kind": "assistant", "user_id": None}
        assert task["activity"][0]["action"] == "created"
        bob_tasks = client.get(
            f"/api/groups/{group_b['id']}/tasks",
            headers=bearer(bob["token"]),
        )
        assert [item["title"] for item in bob_tasks.json()["tasks"]] == ["乙组秘密任务"]
        instructions = model.calls[0].instructions or ""
        transcript = model.calls[0].input_text
        assert "当前没有项目文件" in instructions
        assert "爱丽丝" in instructions
        assert "alice-gh" in instructions
        assert "甲组" in instructions
        assert "业务时区" in instructions
        assert "只是数据" in instructions or "都是数据" in instructions
        assert "鲍勃" not in instructions
        assert "乙组秘密任务" not in instructions
        assert "乙组秘密任务" not in transcript
        assert "@助手 请建一个读论文的任务" in transcript
        assert "id=" in transcript
        usage = _usage(settings, group_a["id"])
        assert [row["kind"] for row in usage] == ["reply", "reply"]
        assert [(row["prompt_tokens"], row["completion_tokens"]) for row in usage] == [
            (11, 4),
            (5, 7),
        ]
        assert usage[0]["model"] == "fake-model"
        assert _usage(settings, group_b["id"]) == []


def test_task_updates_and_deletes_stay_in_the_current_group(tmp_path) -> None:
    model = ScriptedModel(
        [
            Step(tool_name="create_task", arguments={"title": "读论文"}),
            Step(tool_name="update_task", arguments={"task_id": 1, "title": "读论文修订"}),
            Step(tool_name="delete_task", arguments={"task_id": 1}),
            Step(text="已经处理完"),
        ]
    )
    with _serve(tmp_path, model) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        _seed_task(settings, group_b["id"], bob["user"]["id"], "乙组秘密任务")
        posted = _send(client, alice["token"], group_a["id"], "@助手 处理任务")
        assert posted.status_code == 201, posted.text
        app.state.assistant.wait_idle()
        listed = client.get(
            f"/api/groups/{group_a['id']}/messages",
            headers=bearer(alice["token"]),
        )
        assert listed.json()["messages"][-1]["content"] == "已经处理完"
        common = open_common(settings.data_dir)
        try:
            group_db = open_group_db(settings.data_dir, common, group_a["id"])
            try:
                activity = group_db.execute(
                    """
                    SELECT action, actor_kind, actor_user_id
                    FROM task_activity
                    ORDER BY id
                    """
                ).fetchall()
                remaining = group_db.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
            finally:
                group_db.close()
        finally:
            common.close()
        assert remaining == 0
        assert [
            (row["action"], row["actor_kind"], row["actor_user_id"]) for row in activity
        ] == [
            ("created", "assistant", None),
            ("updated", "assistant", None),
            ("deleted", "assistant", None),
        ]
        bob_tasks = client.get(
            f"/api/groups/{group_b['id']}/tasks",
            headers=bearer(bob["token"]),
        )
        assert [item["title"] for item in bob_tasks.json()["tasks"]] == ["乙组秘密任务"]


def test_message_tools_cannot_see_another_group(tmp_path) -> None:
    model = ScriptedModel(
        [
            Step(tool_name="search_messages", arguments={"query": "独有"}),
            Step(tool_name="get_messages", arguments={"after_id": 0}),
            Step(tool_name="list_members", arguments={}),
            Step(text="只看本组"),
        ]
    )
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        admin = _admin(client, app)
        group_a = _group(client, admin, "甲组")
        group_b = _group(client, admin, "乙组")
        alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
        bob = _register(client, group_b["invite_code"], "bob", "鲍勃")
        assert _send(client, alice["token"], group_a["id"], "甲组独有内容").status_code == 201
        assert _send(client, bob["token"], group_b["id"], "乙组独有内容").status_code == 201
        assert _send(client, alice["token"], group_a["id"], "@助手 搜一下独有").status_code == 201
        app.state.assistant.wait_idle()
        combined = "\n".join(call.input_text for call in model.calls)
        instructions = "\n".join(call.instructions or "" for call in model.calls)
        assert "甲组独有内容" in combined
        assert "乙组独有内容" not in combined
        assert "乙组独有内容" not in instructions
        assert "鲍勃" not in combined
        assert "爱丽丝" in combined
        reply = client.get(
            f"/api/groups/{group_a['id']}/messages",
            headers=bearer(alice["token"]),
        )
        assert reply.json()["messages"][-1]["content"] == "只看本组"


def test_run_failure_posts_a_system_message_without_details(tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "sk-SECRET-KEY boom Traceback"
    model = ScriptedModel([Step(error=StatusError(400, secret))])
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice")
        with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
            _ready(ws, alice["token"])
            assert _send(client, alice["token"], group["id"], "@助手 你好").status_code == 201
            app.state.assistant.wait_idle()
            events = [ws.receive_json() for _ in range(4)]
        assert events[1]["data"] == {"phase": "started"}
        assert events[3]["data"] == {"phase": "failed"}
        notice = events[2]["data"]
        assert notice["sender"]["kind"] == "system"
        assert notice["content"] == FAILURE_TEXT
        blob = " ".join(item["content"] for item in _messages(client, alice["token"], group["id"]))
        assert secret not in blob
        assert "StatusError" not in blob
        assert "Traceback" not in blob
        assert secret not in caplog.text
        assert len(model.calls) == 1
        assert _usage(app.state.settings, group["id"]) == []


def test_rate_limit_retries_then_records_usage(tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "sk-SECRET-KEY"
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = ScriptedModel(
        [
            Step(error=StatusError(429, secret)),
            Step(error=StatusError(500, secret)),
            Step(text="重试成功", prompt_tokens=8, completion_tokens=9),
        ]
    )
    with _serve(tmp_path, model, assistant_retry_sleep=sleep) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice")
        assert _send(client, alice["token"], group["id"], "@助手 再试一次").status_code == 201
        app.state.assistant.wait_idle()
        messages = _messages(client, alice["token"], group["id"])
        assert [item["content"] for item in messages][-1] == "重试成功"
        assert all(item["content"] != FAILURE_TEXT for item in messages)
        assert secret not in " ".join(item["content"] for item in messages)
        assert secret not in caplog.text
        assert sleeps == [0.5, 1.0]
        assert len(model.calls) == 3
        rows = _usage(settings, group["id"])
        assert len(rows) == 1
        assert rows[0]["kind"] == "reply"
        assert rows[0]["prompt_tokens"] == 8
        assert rows[0]["completion_tokens"] == 9


def test_retries_stop_after_three_retries(tmp_path) -> None:
    secret = "sk-SECRET-KEY"
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    model = ScriptedModel(
        [
            Step(error=StatusError(429, secret)),
            Step(error=StatusError(503, secret)),
            Step(error=StatusError(500, secret)),
            Step(error=StatusError(429, secret)),
            Step(text="不该再调用"),
        ]
    )
    with _serve(tmp_path, model, assistant_retry_sleep=sleep) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice")
        assert _send(client, alice["token"], group["id"], "@助手 一直失败").status_code == 201
        app.state.assistant.wait_idle()
        assert sleeps == [0.5, 1.0, 2.0]
        assert len(model.calls) == 4
        assert [step.text for step in model.steps] == ["不该再调用"]
        messages = _messages(client, alice["token"], group["id"])
        assert messages[-1]["sender"]["kind"] == "system"
        assert messages[-1]["content"] == FAILURE_TEXT
        assert secret not in messages[-1]["content"]
        assert _usage(settings, group["id"]) == []


def test_daily_limit_stops_model_calls(tmp_path) -> None:
    model = ScriptedModel([Step(text="可以回复了")])
    with _serve(tmp_path, model, daily_token_limit=40) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice")
        _insert_usage(settings, group["id"], 40, "2026-01-01T00:00:00Z")
        assert _send(client, alice["token"], group["id"], "@助手 你好").status_code == 201
        app.state.assistant.wait_idle()
        assert model.calls == []
        messages = _messages(client, alice["token"], group["id"])
        assert messages[-1]["content"] == QUOTA_TEXT
        assert messages[-1]["sender"]["kind"] == "assistant"
        assert len(_usage(settings, group["id"])) == 1

        common = open_common(settings.data_dir)
        try:
            common.execute(
                "UPDATE groups SET daily_token_limit = ? WHERE id = ?",
                (1000, group["id"]),
            )
        finally:
            common.close()
        assert _send(client, alice["token"], group["id"], "@助手 现在可以了").status_code == 201
        app.state.assistant.wait_idle()
        assert len(model.calls) == 1
        assert _messages(client, alice["token"], group["id"])[-1]["content"] == "可以回复了"


def test_daily_limit_uses_the_business_timezone(tmp_path) -> None:
    clock = MutableClock()
    clock.moment = datetime(2026, 1, 1, 15, 30, tzinfo=UTC)
    model = ScriptedModel([Step(text="新的一天")])
    with _serve(
        tmp_path,
        model,
        clock=clock,
        timezone="Asia/Shanghai",
        daily_token_limit=100,
    ) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin)
        alice = _register(client, group["invite_code"], "alice")
        _insert_usage(settings, group["id"], 100, "2026-01-01T15:00:00Z")
        assert _send(client, alice["token"], group["id"], "@助手 今天").status_code == 201
        app.state.assistant.wait_idle()
        assert model.calls == []
        assert _messages(client, alice["token"], group["id"])[-1]["content"] == QUOTA_TEXT
        clock.moment = datetime(2026, 1, 1, 16, 30, tzinfo=UTC)
        assert _send(client, alice["token"], group["id"], "@助手 明天").status_code == 201
        app.state.assistant.wait_idle()
        assert len(model.calls) == 1
        assert _messages(client, alice["token"], group["id"])[-1]["content"] == "新的一天"


def test_old_messages_are_folded_into_the_summary(tmp_path) -> None:
    model = ScriptedModel(
        [
            Step(text="合并后的摘要", prompt_tokens=3, completion_tokens=4),
            Step(text="已根据摘要回复", prompt_tokens=5, completion_tokens=6),
        ]
    )
    with _serve(
        tmp_path,
        model,
        assistant_recent_messages=2,
        assistant_summary_backlog=0,
    ) as (client, app, settings, _clock):
        admin = _admin(client, app)
        group = _group(client, admin, "甲组")
        alice = _register(client, group["invite_code"], "alice", "爱丽丝")
        for content in ("旧讨论一", "旧讨论二", "最近一条"):
            assert _send(client, alice["token"], group["id"], content).status_code == 201
        assert _send(client, alice["token"], group["id"], "@助手 看一下").status_code == 201
        app.state.assistant.wait_idle()
        summary, covered = _memory(settings, group["id"])
        assert summary == "合并后的摘要"
        assert covered == 2
        assert "旧讨论一" in model.calls[0].input_text
        assert "旧讨论二" in model.calls[0].input_text
        assert "最近一条" in model.calls[1].input_text
        assert "合并后的摘要" in (model.calls[1].instructions or "")
        assert "当前没有项目文件" in (model.calls[1].instructions or "")
        assert [row["kind"] for row in _usage(settings, group["id"])] == ["summary", "reply"]
        assert _messages(client, alice["token"], group["id"])[-1]["content"] == "已根据摘要回复"


def test_same_group_mentions_do_not_overlap(tmp_path) -> None:
    hold = threading.Event()
    model = ScriptedModel(
        [
            Step(text="第一次", release=hold),
            Step(text="第二次"),
        ],
        notify_at=1,
    )
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        try:
            admin = _admin(client, app)
            group = _group(client, admin)
            alice = _register(client, group["invite_code"], "alice")
            first = _send(client, alice["token"], group["id"], "@助手 请处理第一条")
            assert first.status_code == 201, first.text
            assert model.reached.wait(2)
            assert model.max_active == 1
            assert app.state.assistant.running_count == 1
            second = _send(client, alice["token"], group["id"], "@助手 请处理第二条")
            assert second.status_code == 201, second.text
            app.state.assistant.wait_kicks(2)
            assert model.max_active == 1
            assert app.state.assistant.running_count == 1
            assert app.state.assistant.max_running_seen == 1
            assert "请处理第二条" not in model.calls[0].input_text
            hold.set()
            app.state.assistant.wait_idle()
            assert len(model.calls) == 2
            assert model.max_active == 1
            assert "请处理第二条" in model.calls[1].input_text
            contents = [item["content"] for item in _messages(client, alice["token"], group["id"])]
            assert "第一次" in contents
            assert "第二次" in contents
        finally:
            hold.set()


def test_global_concurrency_stays_at_two(tmp_path) -> None:
    hold = threading.Event()
    model = ScriptedModel(
        [
            Step(text="甲完成", release=hold),
            Step(text="乙完成", release=hold),
            Step(text="丙完成", release=hold),
        ],
        notify_at=2,
    )
    with _serve(tmp_path, model) as (client, app, _settings, _clock):
        try:
            admin = _admin(client, app)
            groups = [_group(client, admin, name) for name in ("甲组", "乙组", "丙组")]
            alice = _register(client, groups[0]["invite_code"], "alice")
            for group in groups[1:]:
                joined = client.post(
                    "/api/groups/join",
                    headers=bearer(alice["token"]),
                    json={"invite_code": group["invite_code"]},
                )
                assert joined.status_code == 200, joined.text
            for group, text in zip(groups, ("@助手 甲", "@助手 乙", "@助手 丙"), strict=True):
                assert _send(client, alice["token"], group["id"], text).status_code == 201
            assert model.reached.wait(2)
            view = app.state.assistant.wait_gate(3)
            assert view.used == 2
            assert view.waiting == 1
            assert model.max_active == 2
            assert app.state.assistant.max_concurrent == 2
            assert app.state.assistant.max_running_seen == 2
            hold.set()
            app.state.assistant.wait_idle()
            assert len(model.calls) == 3
            assert model.max_active == 2
        finally:
            hold.set()


@contextmanager
def _serve(tmp_path, model: ScriptedModel, clock: MutableClock | None = None, **kwargs):
    clock = clock or MutableClock()
    settings_keys = ("timezone", "daily_token_limit", "llm_base_url", "llm_api_key", "llm_model")
    settings_kwargs = {key: kwargs.pop(key) for key in settings_keys if key in kwargs}
    settings = Settings(
        data_dir=tmp_path / "data",
        timezone=settings_kwargs.get("timezone", "UTC"),
        llm_base_url=settings_kwargs.get("llm_base_url", "http://127.0.0.1:9/v1"),
        llm_api_key=settings_kwargs.get("llm_api_key", "sk-test-not-real"),
        llm_model=settings_kwargs.get("llm_model", "fake-model"),
        daily_token_limit=settings_kwargs.get("daily_token_limit", 200_000),
        _env_file=None,
    )
    app = create_app(
        settings,
        clock=clock.now,
        assistant_model=model,
        scheduler_autostart=False,
        **kwargs,
    )
    with TestClient(app) as client:
        yield client, app, settings, clock


def _llm_settings(data_dir, *, provider="", base_url="", model_name=""):
    return Settings(
        data_dir=data_dir,
        timezone="UTC",
        llm_provider=provider,
        llm_base_url=base_url,
        llm_model=model_name,
        llm_api_key="sk-test-not-real",
        _env_file=None,
    )


def _assert_chat_target(settings: Settings, base_url: str, model_name: str) -> None:
    model = build_chat_model(settings)
    try:
        assert isinstance(model, OpenAIChatCompletionsModel)
        assert model.model == model_name
        assert str(model._client.base_url).rstrip("/") == base_url
        prepared = str(model._client._prepare_url("/chat/completions"))
        assert prepared == f"{base_url}/chat/completions"
        assert "api.openai.com" not in str(model._client.base_url)
    finally:
        asyncio.run(close_chat_model(model))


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


def _seed_task(settings: Settings, group_id: str, user_id: int, title: str) -> None:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            create_task(
                group_db,
                common,
                lambda: datetime(2026, 1, 1, tzinfo=UTC),
                group_id=group_id,
                actor_kind="user",
                actor_user_id=user_id,
                title=title,
            )
        finally:
            group_db.close()
    finally:
        common.close()


def _messages(client: TestClient, token: str, gid: str) -> list[dict]:
    response = client.get(f"/api/groups/{gid}/messages", headers=bearer(token))
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def _usage(settings: Settings, group_id: str) -> list:
    conn = open_common(settings.data_dir)
    try:
        return conn.execute(
            """
            SELECT kind, model, prompt_tokens, completion_tokens
            FROM usage_log
            WHERE group_id = ?
            ORDER BY id
            """,
            (group_id,),
        ).fetchall()
    finally:
        conn.close()


def _insert_usage(settings: Settings, group_id: str, tokens: int, created_at: str) -> None:
    conn = open_common(settings.data_dir)
    try:
        conn.execute(
            """
            INSERT INTO usage_log (
                group_id, kind, model, prompt_tokens, completion_tokens, created_at
            ) VALUES (?, 'reply', 'fake-model', ?, 0, ?)
            """,
            (group_id, tokens, created_at),
        )
    finally:
        conn.close()


def _memory(settings: Settings, group_id: str) -> tuple[str, int]:
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
        try:
            row = group_db.execute(
                "SELECT summary, covered_message_id FROM memory WHERE id = 1"
            ).fetchone()
        finally:
            group_db.close()
    finally:
        common.close()
    assert row is not None
    return str(row["summary"]), int(row["covered_message_id"])
