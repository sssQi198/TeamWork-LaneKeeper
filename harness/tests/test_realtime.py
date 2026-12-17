"""WebSocket auth, fan-out, and disconnects. Timeouts and expiry do not sleep for real."""

import pytest
from starlette.websockets import WebSocketDisconnect
from tests.conftest import assert_error, bearer
from tests.test_messages import _group, _register, _send, _staff

from harness.db.common import open_common
from harness.realtime import EVENT_NAMES, publish
from harness.realtime.hub import CLOSE_FORBIDDEN, CLOSE_NOT_FOUND, CLOSE_UNAUTHORIZED, EventHub


def _ready(ws, token: str) -> dict:
    ws.send_json({"type": "auth", "token": token})
    message = ws.receive_json()
    assert message["type"] == "ready", message
    assert set(message) == {"type", "last_message_id"}
    return message


def _expect_close(ws, token: str) -> WebSocketDisconnect:
    ws.send_json({"type": "auth", "token": token})
    with pytest.raises(WebSocketDisconnect) as caught:
        ws.receive_json()
    return caught.value


def test_same_group_receives_events_and_other_group_does_not(client, admin) -> None:
    group_a = _group(client, admin, "甲组")
    group_b = _group(client, admin, "乙组")
    alice = _register(client, group_a["invite_code"], "alice", "爱丽丝")
    bob = _register(client, group_a["invite_code"], "bob", "鲍勃")
    carol = _register(client, group_b["invite_code"], "carol")
    with (
        client.websocket_connect(f"/ws/groups/{group_a['id']}") as alice_ws,
        client.websocket_connect(f"/ws/groups/{group_a['id']}") as bob_ws,
        client.websocket_connect(f"/ws/groups/{group_b['id']}") as carol_ws,
    ):
        assert _ready(alice_ws, alice["token"])["last_message_id"] == 0
        assert _ready(bob_ws, bob["token"])["last_message_id"] == 0
        assert _ready(carol_ws, carol["token"])["last_message_id"] == 0
        posted = _send(client, alice["token"], group_a["id"], "大家好")
        assert posted.status_code == 201, posted.text
        for socket in (alice_ws, bob_ws):
            event = socket.receive_json()
            assert event == {"type": "message.created", "data": posted.json()}
        carol_ws.send_json({"type": "ping"})
        assert carol_ws.receive_json() == {"type": "pong"}
        with client.websocket_connect(f"/ws/groups/{group_a['id']}") as late:
            assert _ready(late, alice["token"])["last_message_id"] == posted.json()["id"]


def test_ping_and_ignored_client_messages(client, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        _ready(ws, alice["token"])
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "hello"})
        ws.send_text("not-json")
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == 4400


def test_auth_timeout_can_be_shortened(client, app, admin) -> None:
    group = _group(client, admin)
    app.state.ws_auth_timeout = 0
    with client.websocket_connect(f"/ws/groups/{group['id']}?token=should-be-ignored") as ws:
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == CLOSE_UNAUTHORIZED


def test_invalid_token_non_member_and_staff_are_closed(client, admin, settings) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    other = _group(client, admin, "另一组")
    outsider = _register(client, other["invite_code"], "outsider")
    teacher = _staff(client, admin, "teacher1", "teacher")
    common = open_common(settings.data_dir)
    try:
        common.execute(
            "INSERT INTO memberships (group_id, user_id, joined_at) VALUES (?, ?, ?)",
            (group["id"], teacher["user"]["id"], "2026-01-01T00:00:00Z"),
        )
    finally:
        common.close()

    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        assert _expect_close(ws, "not-a-real-token").code == CLOSE_UNAUTHORIZED
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        ws.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == CLOSE_UNAUTHORIZED
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        assert _expect_close(ws, outsider["token"]).code == CLOSE_FORBIDDEN
    for token in (admin["token"], teacher["token"]):
        with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
            assert _expect_close(ws, token).code == CLOSE_FORBIDDEN
    before = {path.name for path in (settings.data_dir / "groups").iterdir()}
    with client.websocket_connect("/ws/groups/not-a-real-group") as ws:
        assert _expect_close(ws, alice["token"]).code == CLOSE_NOT_FOUND
    assert {path.name for path in (settings.data_dir / "groups").iterdir()} == before


def test_removed_member_socket_closes_and_other_group_stays(client, admin) -> None:
    group_a = _group(client, admin, "甲组")
    group_b = _group(client, admin, "乙组")
    alice = _register(client, group_a["invite_code"], "alice")
    joined = client.post(
        "/api/groups/join",
        headers=bearer(alice["token"]),
        json={"invite_code": group_b["invite_code"]},
    )
    assert joined.status_code == 200, joined.text
    with (
        client.websocket_connect(f"/ws/groups/{group_a['id']}") as in_a,
        client.websocket_connect(f"/ws/groups/{group_b['id']}") as in_b,
    ):
        _ready(in_a, alice["token"])
        _ready(in_b, alice["token"])
        removed = client.delete(
            f"/api/groups/{group_a['id']}/members/{alice['user']['id']}",
            headers=bearer(admin["token"]),
        )
        assert removed.status_code == 200, removed.text
        assert removed.json() == {"ok": True}
        with pytest.raises(WebSocketDisconnect) as caught:
            in_a.receive_json()
        assert caught.value.code == CLOSE_FORBIDDEN
        in_b.send_json({"type": "ping"})
        assert in_b.receive_json() == {"type": "pong"}
    assert_error(
        client.get(f"/api/groups/{group_a['id']}/messages", headers=bearer(alice["token"])),
        403,
        "forbidden",
    )


def test_expired_session_closes_without_waiting(client, app, clock, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    app.state.ws_session_check_interval = 30
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        _ready(ws, alice["token"])
        clock.advance(days=30)
        app.state.hub.request_session_check()
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == CLOSE_UNAUTHORIZED
    assert_error(
        client.get(f"/api/groups/{group['id']}/messages", headers=bearer(alice["token"])),
        401,
        "unauthorized",
    )


def test_logout_and_disable_close_the_socket(client, app, admin) -> None:
    group = _group(client, admin)
    alice = _register(client, group["invite_code"], "alice")
    bob = _register(client, group["invite_code"], "bob")
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        _ready(ws, alice["token"])
        logged_out = client.post("/api/auth/logout", headers=bearer(alice["token"]))
        assert logged_out.status_code == 200, logged_out.text
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == CLOSE_UNAUTHORIZED
    with client.websocket_connect(f"/ws/groups/{group['id']}") as ws:
        _ready(ws, bob["token"])
        disabled = client.patch(
            f"/api/admin/users/{bob['user']['id']}",
            headers=bearer(admin["token"]),
            json={"disabled": True},
        )
        assert disabled.status_code == 200, disabled.text
        app.state.hub.request_session_check()
        with pytest.raises(WebSocketDisconnect) as caught:
            ws.receive_json()
        assert caught.value.code == CLOSE_UNAUTHORIZED


def test_leave_closes_only_that_group_socket(client, admin) -> None:
    group_a = _group(client, admin, "甲组")
    group_b = _group(client, admin, "乙组")
    alice = _register(client, group_a["invite_code"], "alice")
    joined = client.post(
        "/api/groups/join",
        headers=bearer(alice["token"]),
        json={"invite_code": group_b["invite_code"]},
    )
    assert joined.status_code == 200, joined.text
    with (
        client.websocket_connect(f"/ws/groups/{group_a['id']}") as in_a,
        client.websocket_connect(f"/ws/groups/{group_b['id']}") as in_b,
    ):
        _ready(in_a, alice["token"])
        _ready(in_b, alice["token"])
        left = client.post(
            f"/api/groups/{group_a['id']}/leave",
            headers=bearer(alice["token"]),
        )
        assert left.status_code == 200, left.text
        with pytest.raises(WebSocketDisconnect) as caught:
            in_a.receive_json()
        assert caught.value.code == CLOSE_FORBIDDEN
        in_b.send_json({"type": "ping"})
        assert in_b.receive_json() == {"type": "pong"}


def test_uvicorn_has_a_websocket_implementation() -> None:
    """A browser cannot connect unless uvicorn found websockets or wsproto."""
    from uvicorn.protocols.websockets.auto import AutoWebSocketsProtocol

    assert AutoWebSocketsProtocol is not None


def test_publish_accepts_documented_names_only(client, app) -> None:
    hub = app.state.hub
    for name in sorted(EVENT_NAMES):
        publish(hub, "a" * 16, name, {"name": name})
    client.get("/api/health")
    fresh = EventHub()
    with pytest.raises(ValueError):
        publish(fresh, "a" * 16, "message.deleted", {})
