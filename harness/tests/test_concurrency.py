"""Concurrent HTTP requests against a real local uvicorn server.

TestClient often runs a whole request on one thread, which hides the bug where
FastAPI splits a sync dependency and the endpoint across the thread pool.
"""

import socket
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import httpx
import uvicorn

from harness.app import create_app
from harness.assistant.texts import NOT_CONFIGURED_TEXT
from harness.auth.sessions import issue_session
from harness.config import Settings
from harness.db.common import open_common
from harness.db.connection import transaction
from harness.db.group import open_group_db
from harness.services.accounts import create_user
from harness.services.groups import create_group, register

_REQUESTS = 400
_WORKERS = 32


class _Server(uvicorn.Server):
    def install_signal_handlers(self) -> None:
        return


def test_concurrent_authenticated_reads_have_no_server_errors(tmp_path) -> None:
    clock = lambda: datetime(2026, 6, 1, tzinfo=UTC)  # noqa: E731
    settings = Settings(data_dir=tmp_path / "data", timezone="UTC", _env_file=None)
    app = create_app(settings, clock=clock, scheduler_autostart=False)
    conn = open_common(settings.data_dir)
    try:
        admin = create_user(
            conn,
            clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group = create_group(
            conn,
            settings.data_dir,
            clock,
            owner_id=admin["id"],
            role="admin",
            name="并发组",
        )
        with transaction(conn):
            token, _expires = issue_session(conn, admin["id"], clock)
    finally:
        conn.close()

    port = _free_port()
    server = _Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        _wait_until_started(server)
        paths = (
            "/api/me",
            "/api/groups",
            f"/api/groups/{group['id']}",
        )
        headers = {"Authorization": f"Bearer {token}"}
        codes: list[int] = []
        lock = threading.Lock()

        def one(index: int) -> None:
            response = http.get(paths[index % len(paths)], headers=headers)
            with lock:
                codes.append(response.status_code)

        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as http:
            with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
                list(pool.map(one, range(_REQUESTS)))
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert len(codes) == _REQUESTS
    assert set(codes) == {200}, Counter(codes)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_started(server: _Server) -> None:
    deadline = datetime.now(UTC).timestamp() + 10
    while not server.started:
        if datetime.now(UTC).timestamp() > deadline:
            raise RuntimeError("uvicorn did not start")
        threading.Event().wait(0.02)


_MESSAGE_POSTS = 32
_MESSAGE_READS = 16


def test_concurrent_message_writes_and_reads_stay_consistent(tmp_path) -> None:
    """Several threads post and read one group. No 500s, and every post is stored once."""
    moment = datetime(2026, 6, 1, tzinfo=UTC)

    def clock() -> datetime:
        return moment

    settings = Settings(data_dir=tmp_path / "data", timezone="UTC", _env_file=None)
    app = create_app(settings, clock=clock, scheduler_autostart=False)
    conn = open_common(settings.data_dir)
    try:
        admin = create_user(
            conn,
            clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group = create_group(
            conn,
            settings.data_dir,
            clock,
            owner_id=admin["id"],
            role="admin",
            name="并发组",
        )
        student = register(
            conn,
            clock,
            username="stu",
            password="studentpass1",
            display_name="学生",
            invite_code=group["invite_code"],
        )
    finally:
        conn.close()

    gid = group["id"]
    headers = {"Authorization": f"Bearer {student['token']}"}
    port = _free_port()
    server = _Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    codes: list[int] = []
    posted: list[dict] = []
    errors: list[BaseException] = []
    lock = threading.Lock()
    try:
        _wait_until_started(server)

        def one(index: int) -> None:
            try:
                if index < _MESSAGE_POSTS:
                    content = f"n{index} @助手" if index % 2 == 0 else f"n{index}"
                    response = http.post(
                        f"/api/groups/{gid}/messages",
                        headers=headers,
                        json={
                            "content": content,
                            "mentions": [],
                            "mention_assistant": False,
                        },
                    )
                    with lock:
                        codes.append(response.status_code)
                        if response.status_code == 201:
                            posted.append(response.json())
                    return
                response = http.get(
                    f"/api/groups/{gid}/messages",
                    headers=headers,
                    params={"limit": 50},
                )
                with lock:
                    codes.append(response.status_code)
            except BaseException as exc:
                with lock:
                    errors.append(exc)

        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as http:
            with ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(one, range(_MESSAGE_POSTS + _MESSAGE_READS)))
        app.state.assistant.wait_idle(5)
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert not errors, errors
    assert len(codes) == _MESSAGE_POSTS + _MESSAGE_READS
    assert set(codes) <= {200, 201}, Counter(codes)
    assert codes.count(201) == len(posted) == _MESSAGE_POSTS
    common = open_common(settings.data_dir)
    try:
        group_db = open_group_db(settings.data_dir, common, gid)
        try:
            rows = group_db.execute(
                """
                SELECT id, sender_kind, content, mention_assistant
                FROM messages
                ORDER BY id
                """
            ).fetchall()
        finally:
            group_db.close()
    finally:
        common.close()
    assert [row["id"] for row in rows] == list(range(1, len(rows) + 1))
    posted.sort(key=lambda item: item["id"])
    user_rows = [row for row in rows if row["sender_kind"] == "user"]
    assert [row["content"] for row in user_rows] == [item["content"] for item in posted]
    for row, item in zip(user_rows, posted, strict=True):
        assert bool(row["mention_assistant"]) is item["mention_assistant"]
        if "@助手" in item["content"]:
            assert item["mention_assistant"] is True
    for row in rows:
        if row["sender_kind"] == "user":
            continue
        assert row["sender_kind"] == "assistant"
        assert row["content"] == NOT_CONFIGURED_TEXT
