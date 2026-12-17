"""GitHub monitoring. HTTP is scripted; these tests do not open a socket."""

import asyncio
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime
from urllib.parse import urlsplit

import pytest
from agents.tool_context import ToolContext
from fastapi.testclient import TestClient
from pydantic import SecretStr
from tests.conftest import assert_error, bearer
from tests.scripted_model import ScriptedModel, Step
from tests.test_messages import _group, _register, _send, _staff
from tests.test_tasks import _create

from harness.assistant.reports import compose_report
from harness.assistant.tools import build_tools
from harness.config import Settings
from harness.db.common import open_common
from harness.db.group import open_group_db
from harness.github.client import (
    GithubClient,
    GithubHttpError,
    GithubResponse,
    UrllibTransport,
    _RefuseRedirect,
    repo_resource_url,
    split_repo,
)
from harness.scheduler.timing import stagger_offset
from harness.services.github import poll_group

_GROUP_TOKEN = "ghp_GROUP_TOKEN_SHOULD_NOT_LEAK"
_GLOBAL_TOKEN = "ghp_GLOBAL_TOKEN_SHOULD_NOT_LEAK"
_SHA_1 = "a" * 40
_SHA_2 = "b" * 40
_COMMIT_ETAG = 'W/"commits-1"'


class ScriptedTransport:
    """Returns queued responses and records every request, including headers."""

    def __init__(self, responses: list[GithubResponse] | None = None) -> None:
        self._responses = list(responses or [])
        self.calls: list[dict] = []

    def add(self, *responses: GithubResponse) -> None:
        self._responses.extend(responses)

    def request(self, method: str, url: str, headers: dict[str, str]) -> GithubResponse:
        self.calls.append({"method": method, "url": url, "headers": dict(headers)})
        if not self._responses:
            raise AssertionError(f"unexpected GitHub request {url}")
        return self._responses.pop(0)


def _response(
    status: int,
    payload: object,
    *,
    etag: str | None = None,
    remaining: str = "5000",
    reset: str = "2000000000",
) -> GithubResponse:
    headers = {
        "X-RateLimit-Remaining": remaining,
        "X-RateLimit-Reset": reset,
    }
    if etag is not None:
        headers["ETag"] = etag
    if payload is None:
        body = b""
    else:
        body = json.dumps(payload).encode()
    return GithubResponse(status_code=status, headers=headers, body=body)


def _commit(sha: str, message: str) -> dict:
    return {
        "sha": sha,
        "html_url": f"https://github.com/octocat/Hello-World/commit/{sha}",
        "commit": {
            "message": message,
            "author": {"name": "Ada", "date": "2026-01-01T00:00:00Z"},
        },
        "author": {"login": "octocat"},
    }


def _pull(number: int, title: str) -> dict:
    return {
        "number": number,
        "title": title,
        "html_url": f"https://github.com/octocat/Hello-World/pull/{number}",
        "user": {"login": "octocat"},
        "updated_at": "2026-01-01T00:00:00Z",
    }


def _issue(number: int, title: str) -> dict:
    return {
        "number": number,
        "title": title,
        "html_url": f"https://github.com/octocat/Hello-World/issues/{number}",
        "user": {"login": "octocat"},
        "updated_at": "2026-01-01T00:00:00Z",
    }


def _pages(commits: list, pulls: list | None = None, issues: list | None = None) -> list:
    return [
        _response(200, commits, etag=_COMMIT_ETAG),
        _response(200, pulls or [], etag='W/"pulls-1"'),
        _response(200, issues or [], etag='W/"issues-1"'),
    ]


def _put(client: TestClient, token: str, gid: str, body: dict):
    return client.put(
        f"/api/groups/{gid}/github",
        headers=bearer(token),
        json=body,
    )


def _config(client: TestClient, token: str, gid: str):
    return client.get(f"/api/groups/{gid}/github", headers=bearer(token))


def _events(client: TestClient, token: str, gid: str):
    return client.get(f"/api/groups/{gid}/github/events", headers=bearer(token))


def _member(
    client: TestClient,
    admin: dict,
    username: str = "alice",
    group_name: str = "甲组",
):
    group = _group(client, admin, group_name)
    student = _register(client, group["invite_code"], username, group_name)
    return group, student


def _stored_token(app, gid: str) -> str | None:
    common = open_common(app.state.settings.data_dir)
    try:
        group_db = open_group_db(app.state.settings.data_dir, common, gid)
        try:
            row = group_db.execute("SELECT token FROM github_config WHERE id = 1").fetchone()
        finally:
            group_db.close()
    finally:
        common.close()
    if row is None or row["token"] is None:
        return None
    return str(row["token"])


def test_repo_name_must_be_owner_slash_name() -> None:
    assert split_repo("octocat/Hello-World") == ("octocat", "Hello-World")
    assert split_repo("a/b") == ("a", "b")
    for raw in (
        "octocat",
        "octocat/Hello-World/extra",
        "https://github.com/octocat/Hello-World",
        "https://api.github.com/repos/octocat/Hello-World",
        "https://evil.example/octocat/Hello-World",
        "octocat/../Hello-World",
        "octocat/Hello-World/../secret",
        "evil.example/Hello-World",
        "octocat/Hello World",
        " octocat/Hello-World",
        "octocat/Hello-World ",
        "octocat/",
        "/Hello-World",
        "octocat/Hello-World?x=1",
        "-octocat/Hello-World",
        "octocat/-Hello-World",
        "octocat/..",
        "octocat/.hidden",
        "",
    ):
        assert split_repo(raw) is None, raw
    url = repo_resource_url("octocat", "Hello-World", "commits")
    parts = urlsplit(url)
    assert parts.scheme == "https"
    assert parts.hostname == "api.github.com"
    assert parts.path == "/repos/octocat/Hello-World/commits"
    assert "evil" not in url


def test_transport_refuses_other_hosts_without_a_socket(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("network")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", boom)
    transport = UrllibTransport()
    for url in (
        "https://example.com/repos/octocat/Hello-World/commits",
        "https://api.github.com.evil.example/repos/octocat/Hello-World/commits",
        "http://api.github.com/repos/octocat/Hello-World/commits",
        "https://user:pass@api.github.com/repos/octocat/Hello-World/commits",
    ):
        with pytest.raises(GithubHttpError):
            transport.request("GET", url, {})


def test_redirects_are_not_followed() -> None:
    handler = _RefuseRedirect()
    request = urllib.request.Request("https://api.github.com/repos/octocat/Hello-World/commits")
    with pytest.raises(urllib.error.HTTPError) as caught:
        handler.redirect_request(
            request,
            None,
            302,
            "found",
            {},
            "https://evil.example/steal",
        )
    assert "evil.example" not in str(caught.value)


def test_client_repr_hides_the_token() -> None:
    client = GithubClient(_GROUP_TOKEN, ScriptedTransport())
    assert _GROUP_TOKEN not in repr(client)
    assert _GROUP_TOKEN not in str(client)


def test_api_rejects_a_bad_repository_name(client, admin) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    bad = "https://evil.example/octocat/Hello-World"
    rejected = _put(client, student["token"], gid, {"repo": bad, "token": _GROUP_TOKEN})
    assert_error(rejected, 422, "invalid_repo")
    assert "evil.example" not in rejected.text
    assert _GROUP_TOKEN not in rejected.text
    current = _config(client, student["token"], gid)
    assert current.status_code == 200, current.text
    assert current.json()["repo"] is None
    assert _stored_token(client.app, gid) is None
    saved = _put(client, student["token"], gid, {"repo": "octocat/Hello-World"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["repo"] == "octocat/Hello-World"
    assert "token" not in saved.json()


def test_token_is_write_only(client, admin, app, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    group, student = _member(client, admin, "alice", "甲组")
    other, outsider = _member(client, admin, "bob", "乙组")
    teacher = _staff(client, admin, "teacher", "teacher")
    gid = group["id"]
    saved = _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert set(body) == {"repo", "token_set", "last_polled_at", "status", "status_message"}
    assert body["token_set"] is True
    assert body["repo"] == "octocat/Hello-World"
    assert _GROUP_TOKEN not in saved.text
    assert saved.headers["cache-control"] == "no-store"

    listed = _events(client, student["token"], gid)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"events": []}
    assert _GROUP_TOKEN not in listed.text

    for reader in (student["token"], teacher["token"], admin["token"]):
        viewed = _config(client, reader, gid)
        assert viewed.status_code == 200, viewed.text
        assert viewed.json()["token_set"] is True
        assert "token" not in viewed.json()
        assert _GROUP_TOKEN not in viewed.text

    staff_write = _put(
        client,
        teacher["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": "ghp_STAFF_SHOULD_NOT_WRITE"},
    )
    assert_error(staff_write, 403, "forbidden")
    assert _GROUP_TOKEN not in staff_write.text
    assert "ghp_STAFF_SHOULD_NOT_WRITE" not in staff_write.text
    assert _stored_token(app, gid) == _GROUP_TOKEN

    assert_error(_config(client, outsider["token"], gid), 403, "forbidden")
    assert _GROUP_TOKEN not in _events(client, outsider["token"], gid).text

    transport = ScriptedTransport(_pages([_commit(_SHA_1, "Fix login")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert transport.calls
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {_GROUP_TOKEN}"
    for call in transport.calls:
        parts = urlsplit(call["url"])
        assert parts.scheme == "https"
        assert parts.hostname == "api.github.com"
        assert parts.path.startswith("/repos/octocat/Hello-World/")
    again = _events(client, teacher["token"], gid)
    assert again.status_code == 200, again.text
    assert _GROUP_TOKEN not in again.text
    assert "Fix login" in again.text

    exported = client.get(
        f"/api/admin/groups/{gid}/export",
        headers=bearer(admin["token"]),
    )
    assert exported.status_code == 200, exported.text
    assert _GROUP_TOKEN.encode() not in exported.content
    assert _config(client, student["token"], gid).json()["token_set"] is True

    cleared = _put(client, student["token"], gid, {"clear_token": True})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["token_set"] is False
    assert _GROUP_TOKEN not in cleared.text
    assert _stored_token(app, gid) is None
    both = _put(
        client,
        student["token"],
        gid,
        {"token": _GROUP_TOKEN, "clear_token": True},
    )
    assert_error(both, 422, "invalid_github_token")
    assert _GROUP_TOKEN not in both.text
    assert _GROUP_TOKEN not in caplog.text
    assert other["id"] != gid


def test_missing_token_skips_without_failing(client, admin, app) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    saved = _put(client, student["token"], gid, {"repo": "octocat/Hello-World"})
    assert saved.status_code == 200, saved.text
    assert saved.json()["token_set"] is False
    assert saved.json()["status"] == "no_token"
    assert saved.json()["status_message"] == "未配置 GitHub 令牌，已跳过查询"

    transport = ScriptedTransport()
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert transport.calls == []
    current = _config(client, student["token"], gid)
    assert current.status_code == 200, current.text
    assert current.json()["status"] == "no_token"
    assert "未配置 GitHub 令牌" in current.json()["status_message"]


def test_group_token_overrides_the_global_token(client, admin, app) -> None:
    app.state.settings.github_token = SecretStr(_GLOBAL_TOKEN)
    group, student = _member(client, admin)
    gid = group["id"]
    _put(client, student["token"], gid, {"repo": "octocat/Hello-World"})
    transport = ScriptedTransport(_pages([]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert transport.calls[0]["headers"]["Authorization"] == f"Bearer {_GLOBAL_TOKEN}"
    viewed = _config(client, student["token"], gid)
    assert viewed.json()["token_set"] is False
    assert _GLOBAL_TOKEN not in viewed.text

    transport.add(*_pages([]))
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    before = len(transport.calls)
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert transport.calls[before]["headers"]["Authorization"] == f"Bearer {_GROUP_TOKEN}"
    after = _events(client, student["token"], gid)
    assert _GROUP_TOKEN not in after.text
    assert _GLOBAL_TOKEN not in after.text


def test_etag_does_not_insert_the_same_commit_twice(client, admin, app) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport(_pages([_commit(_SHA_1, "Fix login")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert len(_events(client, student["token"], gid).json()["events"]) == 1
    assert "If-None-Match" not in transport.calls[0]["headers"]

    transport.add(
        _response(304, None, etag=_COMMIT_ETAG),
        _response(304, None, etag='W/"pulls-1"'),
        _response(304, None, etag='W/"issues-1"'),
    )
    poll_group(app.state.settings, app.state.clock, gid, transport)
    commits = [call for call in transport.calls if "/commits?" in call["url"]]
    assert len(commits) == 2
    assert commits[1]["headers"]["If-None-Match"] == _COMMIT_ETAG
    assert len(_events(client, student["token"], gid).json()["events"]) == 1

    transport.add(*_pages([_commit(_SHA_1, "Fix login")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert len(_events(client, student["token"], gid).json()["events"]) == 1


def test_rate_limit_header_skips_the_rest_and_the_next_poll(client, admin, app, clock) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    reset = str(int(clock.moment.timestamp()) + 3600)
    transport = ScriptedTransport(
        [
            _response(
                200,
                [_commit(_SHA_1, "Fix login")],
                etag=_COMMIT_ETAG,
                remaining="1",
                reset=reset,
            )
        ]
    )
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert len(transport.calls) == 1
    assert "/commits?" in transport.calls[0]["url"]
    assert len(_events(client, student["token"], gid).json()["events"]) == 1

    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert len(transport.calls) == 1
    skipped = _config(client, student["token"], gid).json()
    assert skipped["status"] == "rate_limited"
    assert skipped["status_message"] == "GitHub 查询次数接近上限，本次已跳过，稍后会再试"
    assert _GROUP_TOKEN not in skipped["status_message"]

    clock.advance(hours=2)
    transport.add(_response(304, None, etag=_COMMIT_ETAG, remaining="1", reset=reset))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    assert len(transport.calls) == 2
    assert len(_events(client, student["token"], gid).json()["events"]) == 1


def test_task_ref_is_recorded_and_a_missing_task_is_ignored(client, admin, app) -> None:
    group, student = _member(client, admin, "alice", "甲组")
    other, outsider = _member(client, admin, "bob", "乙组")
    gid = group["id"]
    first = _create(app, gid, title="登录")
    second = _create(app, gid, title="文档")
    assert first["id"] == 1
    assert second["id"] == 2
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport(
        _pages(
            [
                _commit(_SHA_1, "Fix T-1 login"),
                _commit(_SHA_2, "Mention T-99"),
            ],
            [_pull(7, "Close T-2")],
            [_issue(8, "T-1 from an issue")],
        )
    )
    poll_group(app.state.settings, app.state.clock, gid, transport)
    events = _events(client, student["token"], gid).json()["events"]
    by_external = {item["external_id"]: item for item in events}
    assert by_external[_SHA_1]["task_id"] == 1
    assert by_external[_SHA_2]["task_id"] is None
    assert by_external["7"]["task_id"] == 2
    assert by_external["8"]["task_id"] is None
    assert _GROUP_TOKEN not in json.dumps(events)

    task = client.get(
        f"/api/groups/{gid}/tasks/1",
        headers=bearer(student["token"]),
    )
    assert task.status_code == 200, task.text
    linked = [item for item in task.json()["activity"] if item["action"] == "github_linked"]
    assert len(linked) == 1
    assert linked[0]["actor"] == {"kind": "system", "user_id": None}
    assert linked[0]["detail"]["kind"] == "commit"
    assert "T-1" in linked[0]["detail"]["title"]
    assert _GROUP_TOKEN not in task.text

    other_task = client.get(
        f"/api/groups/{gid}/tasks/2",
        headers=bearer(student["token"]),
    )
    pull_links = [
        item for item in other_task.json()["activity"] if item["action"] == "github_linked"
    ]
    assert len(pull_links) == 1
    assert pull_links[0]["detail"]["kind"] == "pull"
    assert "T-2" in pull_links[0]["detail"]["title"]

    assert _events(client, outsider["token"], other["id"]).json() == {"events": []}
    forbidden = _events(client, outsider["token"], gid)
    assert_error(forbidden, 403, "forbidden")
    assert "Fix T-1 login" not in forbidden.text
    assert "Close T-2" not in _events(client, outsider["token"], other["id"]).text


def test_tool_returns_only_the_bound_group(client, admin, app) -> None:
    group, _student = _member(client, admin, "alice", "甲组")
    other, _outsider = _member(client, admin, "bob", "乙组")
    gid = group["id"]
    _put(
        client,
        _student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport(_pages([_commit(_SHA_1, "Fix T-1 login")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)

    async def call(group_id: str) -> dict:
        tools = build_tools(
            data_dir=app.state.settings.data_dir,
            group_id=group_id,
            clock=app.state.clock,
            hub=app.state.hub,
            assistant_name="助手",
        )
        tool = next(item for item in tools if item.name == "get_github_activity")
        assert "group" not in tool.params_json_schema.get("properties", {})
        raw = await tool.on_invoke_tool(
            ToolContext(
                None,
                tool_name=tool.name,
                tool_call_id="call-1",
                tool_arguments="{}",
            ),
            "{}",
        )
        return json.loads(raw)

    own = asyncio.run(call(gid))
    theirs = asyncio.run(call(other["id"]))
    assert own["ok"] is True
    assert own["repo"] == "octocat/Hello-World"
    assert "Fix T-1 login" in json.dumps(own["events"])
    assert _GROUP_TOKEN not in json.dumps(own)
    assert "token" not in own
    assert theirs["events"] == []
    assert "Fix T-1 login" not in json.dumps(theirs)


def test_overview_includes_a_summary_without_the_token(client, admin, app) -> None:
    group, student = _member(client, admin, "alice", "甲组")
    teacher = _staff(client, admin, "teacher", "teacher")
    gid = group["id"]
    chat = "CHAT-SHOULD-NOT-BE-IN-OVERVIEW"
    sent = _send(client, student["token"], gid, chat)
    assert sent.status_code == 201, sent.text
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport(_pages([_commit(_SHA_1, "修复登录")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    overview = client.get("/api/overview", headers=bearer(teacher["token"]))
    assert overview.status_code == 200, overview.text
    assert _GROUP_TOKEN not in overview.text
    assert chat not in overview.text
    item = next(row for row in overview.json()["groups"] if row["id"] == gid)
    assert item["github"]["repo"] == "octocat/Hello-World"
    assert item["github"]["recent_events"][0]["title"] == "修复登录"
    assert item["github"]["recent_events"][0]["kind"] == "commit"
    assert item["github"]["latest_event_at"]
    assert "token" not in item["github"]


def test_weekly_materials_include_github_events_without_the_token(
    client, admin, app, clock
) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport(_pages([_commit(_SHA_1, "修复登录")]))
    poll_group(app.state.settings, app.state.clock, gid, transport)
    model = ScriptedModel([Step(text=f"周报写了 {_GROUP_TOKEN} 以及修复登录")])
    report_settings = Settings(
        data_dir=app.state.settings.data_dir,
        timezone="UTC",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key="sk-test-not-real",
        llm_model="fake-model",
        github_token="",
        _env_file=None,
    )
    report = asyncio.run(
        compose_report(
            settings=report_settings,
            clock=clock.now,
            model=model,
            group_id=gid,
            kind="weekly",
            period_start=datetime(2025, 12, 1, tzinfo=UTC),
            period_end=datetime(2026, 2, 1, tzinfo=UTC),
            created_by_kind="assistant",
            created_by_user_id=None,
        )
    )
    prompt = model.calls[0].input_text
    assert "修复登录" in prompt
    assert "octocat/Hello-World" in prompt
    assert "GitHub 动态" in prompt
    assert _GROUP_TOKEN not in prompt
    assert _GROUP_TOKEN not in report["content"]
    assert "修复登录" in report["content"]
    assert "**********" in report["content"]


def test_scheduler_staggers_polls(client, admin, app, clock) -> None:
    group, student = _member(client, admin)
    gid = group["id"]
    _put(
        client,
        student["token"],
        gid,
        {"repo": "octocat/Hello-World", "token": _GROUP_TOKEN},
    )
    transport = ScriptedTransport()
    app.state.scheduler.github_transport = transport
    offset = stagger_offset(gid, app.state.settings.github_poll_interval_minutes)
    if offset == 0:
        clock.advance(minutes=1)
        app.state.scheduler.check_now()
        assert transport.calls == []
        clock.advance(minutes=14)
    else:
        app.state.scheduler.check_now()
        assert transport.calls == []
        clock.advance(minutes=offset)
    transport.add(*_pages([]))
    app.state.scheduler.check_now()
    assert transport.calls
    for call in transport.calls:
        parts = urlsplit(call["url"])
        assert parts.hostname == "api.github.com"
        assert parts.path.startswith("/repos/octocat/Hello-World/")
