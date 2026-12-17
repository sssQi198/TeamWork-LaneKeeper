"""Connections, migrations, and the rule that group paths come from common.db."""

import sqlite3
import threading
from pathlib import Path

import pytest

from harness.db.common import COMMON_MIGRATIONS, open_common
from harness.db.connection import connect, migrate, user_version
from harness.db.group import (
    GROUP_MIGRATIONS,
    GroupNotFound,
    group_dir,
    initialize_group_storage,
    migration_v1,
    open_group_db,
)
from harness.errors import DatabaseError
from harness.services.accounts import create_user
from harness.timeutil import system_clock


def test_connection_enables_required_pragmas(tmp_path: Path) -> None:
    conn = connect(tmp_path / "demo.db")
    try:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000
    finally:
        conn.close()


def test_migrations_apply_in_order_and_roll_back(tmp_path: Path) -> None:
    applied: list[int] = []

    def step_one(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE demo (id INTEGER)")
        applied.append(1)

    def step_two(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE demo ADD COLUMN name TEXT")
        applied.append(2)

    def broken(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE exploded (id INTEGER)")
        raise RuntimeError("boom")

    conn = connect(tmp_path / "demo.db")
    try:
        with pytest.raises(RuntimeError, match="boom"):
            migrate(conn, [broken])
        assert user_version(conn) == 0
        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "exploded" not in names

        migrate(conn, [step_one])
        assert user_version(conn) == 1
        migrate(conn, [step_one, step_two])
        assert user_version(conn) == 2
        migrate(conn, [step_one, step_two])
        assert applied == [1, 2]
        with pytest.raises(DatabaseError):
            migrate(conn, [step_one])
    finally:
        conn.close()


def test_common_schema_has_the_planned_tables(tmp_path: Path) -> None:
    conn = open_common(tmp_path / "data")
    try:
        assert user_version(conn) == len(COMMON_MIGRATIONS)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert tables == {
            "users",
            "sessions",
            "groups",
            "memberships",
            "usage_log",
            "runtime_config",
        }
        assert _columns(conn, "users") == [
            "id",
            "username",
            "password_hash",
            "display_name",
            "role",
            "github_login",
            "disabled",
            "created_at",
            "email",
        ]
        assert _columns(conn, "sessions") == [
            "token_hash",
            "user_id",
            "created_at",
            "expires_at",
        ]
        assert _columns(conn, "groups") == [
            "id",
            "name",
            "invite_code",
            "archived",
            "daily_token_limit",
            "created_by",
            "created_at",
        ]
        assert _columns(conn, "memberships") == ["group_id", "user_id", "joined_at"]
        assert _columns(conn, "usage_log") == [
            "id",
            "group_id",
            "kind",
            "model",
            "prompt_tokens",
            "completion_tokens",
            "created_at",
        ]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO memberships (group_id, user_id, joined_at) VALUES ('x', 1, 't')"
            )
    finally:
        conn.close()


def test_group_database_starts_at_the_marker_version(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    conn = open_common(data_dir)
    try:
        create_user(
            conn,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        conn.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = initialize_group_storage(data_dir, conn, group_id)
        assert directory == (data_dir / "groups" / group_id).resolve()
        assert (directory / "files").is_dir()
        assert (directory / "group.db").is_file()
        group_conn = open_group_db(data_dir, conn, group_id)
        try:
            assert user_version(group_conn) == len(GROUP_MIGRATIONS) == 7
            row = group_conn.execute(
                "SELECT value FROM schema_info WHERE key = 'component'"
            ).fetchone()
            assert row["value"] == "group"
            assert _columns(group_conn, "messages") == [
                "id",
                "sender_kind",
                "sender_user_id",
                "content",
                "mentions",
                "mention_assistant",
                "created_at",
            ]
            assert _columns(group_conn, "tasks") == [
                "id",
                "title",
                "description",
                "status",
                "assignee_id",
                "due_at",
                "created_by_kind",
                "created_by_user_id",
                "created_at",
                "updated_at",
                "completed_at",
            ]
            assert _columns(group_conn, "task_activity") == [
                "id",
                "task_id",
                "actor_kind",
                "actor_user_id",
                "action",
                "detail",
                "created_at",
            ]
            assert _columns(group_conn, "memory") == [
                "id",
                "summary",
                "covered_message_id",
                "updated_at",
            ]
            assert _columns(group_conn, "reminders_sent") == [
                "id",
                "task_id",
                "kind",
                "due_at",
                "sent_at",
            ]
            assert _columns(group_conn, "reports") == [
                "id",
                "kind",
                "period_start",
                "period_end",
                "content",
                "created_by_kind",
                "created_by_user_id",
                "created_at",
            ]
            assert _columns(group_conn, "proactive_log") == ["id", "kind", "created_at"]
            assert _columns(group_conn, "files") == [
                "id",
                "original_name",
                "stored_name",
                "size",
                "mime",
                "uploader_id",
                "text_status",
                "text_chars",
                "created_at",
            ]
            assert _columns(group_conn, "file_texts") == ["file_id", "content"]
            assert _columns(group_conn, "github_config") == [
                "id",
                "repo",
                "token",
                "etag_commits",
                "etag_pulls",
                "etag_issues",
                "rate_remaining",
                "rate_reset_at",
                "last_polled_at",
                "status",
                "status_message",
                "updated_at",
            ]
            assert _columns(group_conn, "github_events") == [
                "id",
                "kind",
                "external_id",
                "title",
                "url",
                "author",
                "occurred_at",
                "task_id",
                "created_at",
            ]
            with pytest.raises(sqlite3.IntegrityError):
                group_conn.execute(
                    """
                    INSERT INTO memory (id, summary, covered_message_id, updated_at)
                    VALUES (2, '', 0, '2026-01-01T00:00:00Z')
                    """
                )
            group_conn.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('assistant', NULL, '稍后', '[]', 0, '2026-01-01T00:00:00Z')
                """
            )
            group_conn.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('system', NULL, '通知', '[]', 0, '2026-01-01T00:00:00Z')
                """
            )
            for values in (
                ("assistant", 1, "x", "[]", 0),
                ("user", None, "x", "[]", 0),
                ("user", 1, "x", "nope", 0),
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    group_conn.execute(
                        """
                        INSERT INTO messages (
                            sender_kind, sender_user_id, content, mentions,
                            mention_assistant, created_at
                        ) VALUES (?, ?, ?, ?, ?, '2026-01-01T00:00:00Z')
                        """,
                        values,
                    )
            group_conn.execute(
                """
                INSERT INTO tasks (
                    title, description, status, created_by_kind, created_by_user_id,
                    created_at, updated_at
                ) VALUES (
                    '标题', '', 'todo', 'assistant', NULL,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """
            )
            group_conn.execute(
                """
                INSERT INTO task_activity (
                    task_id, actor_kind, actor_user_id, action, detail, created_at
                ) VALUES (1, 'assistant', NULL, 'created', '{}', '2026-01-01T00:00:00Z')
                """
            )
            group_conn.execute(
                """
                INSERT INTO files (
                    original_name, stored_name, size, mime, uploader_id,
                    text_status, text_chars, created_at
                ) VALUES (
                    'a.txt', '0123456789abcdef0123456789abcdef.txt', 5,
                    'text/plain', 1, 'ok', 5, '2026-01-01T00:00:00Z'
                )
                """
            )
            file_id = int(group_conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            with pytest.raises(sqlite3.IntegrityError):
                group_conn.execute(
                    "INSERT INTO file_texts (file_id, content) VALUES (?, '')",
                    (file_id,),
                )
            group_conn.execute(
                "INSERT INTO file_texts (file_id, content) VALUES (?, 'hello')",
                (file_id,),
            )
            group_conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
            assert group_conn.execute("SELECT content FROM file_texts").fetchone() is None
            with pytest.raises(sqlite3.IntegrityError):
                group_conn.execute(
                    """
                    INSERT INTO files (
                        original_name, stored_name, size, mime, uploader_id,
                        text_status, text_chars, created_at
                    ) VALUES (
                        'a.txt', '0123456789abcdef0123456789abcdef.txt', 0,
                        'text/plain', 1, 'empty', 0, '2026-01-01T00:00:00Z'
                    )
                    """
                )
            for statement in (
                """
                INSERT INTO tasks (
                    title, description, status, created_by_kind, created_by_user_id,
                    created_at, updated_at
                ) VALUES (
                    '标题', '', 'later', 'assistant', NULL,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """,
                """
                INSERT INTO tasks (
                    title, description, status, created_by_kind, created_by_user_id,
                    created_at, updated_at
                ) VALUES (
                    '标题', '', 'todo', 'user', NULL,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """,
                """
                INSERT INTO tasks (
                    title, description, status, created_by_kind, created_by_user_id,
                    created_at, updated_at
                ) VALUES (
                    '标题', '', 'todo', 'assistant', 1,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """,
                """
                INSERT INTO task_activity (
                    task_id, actor_kind, actor_user_id, action, detail, created_at
                ) VALUES (1, 'assistant', NULL, 'created', 'nope', '2026-01-01T00:00:00Z')
                """,
                """
                INSERT INTO task_activity (
                    task_id, actor_kind, actor_user_id, action, detail, created_at
                ) VALUES (1, 'user', NULL, 'created', '{}', '2026-01-01T00:00:00Z')
                """,
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    group_conn.execute(statement)
        finally:
            group_conn.close()
    finally:
        conn.close()


def test_group_database_upgrades_an_existing_v1_file(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, [migration_v1])
            assert user_version(initial) == 1
            names = {
                row[0]
                for row in initial.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert "messages" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == len(GROUP_MIGRATIONS) == 7
            assert "content" in _columns(upgraded, "messages")
            assert "title" in _columns(upgraded, "tasks")
            assert "detail" in _columns(upgraded, "task_activity")
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_v2_database_gains_task_tables(tmp_path: Path) -> None:
    """An M2 group file upgrades in place and keeps its messages."""
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, GROUP_MIGRATIONS[:2])
            assert user_version(initial) == 2
            initial.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('user', 1, '升级前', '[]', 0, '2026-01-01T00:00:00Z')
                """
            )
            names = {
                row[0]
                for row in initial.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "tasks" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == len(GROUP_MIGRATIONS)
            row = upgraded.execute("SELECT content FROM messages").fetchone()
            assert row["content"] == "升级前"
            assert "status" in _columns(upgraded, "tasks")
            assert "action" in _columns(upgraded, "task_activity")
            assert "summary" in _columns(upgraded, "memory")
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_v3_database_gains_memory_and_keeps_tasks(tmp_path: Path) -> None:
    """An M3 group file gains the summary table without losing its tasks."""
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, GROUP_MIGRATIONS[:3])
            assert user_version(initial) == 3
            initial.execute(
                """
                INSERT INTO tasks (
                    title, description, status, created_by_kind, created_by_user_id,
                    created_at, updated_at
                ) VALUES (
                    '升级前的任务', '', 'todo', 'user', 1,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                )
                """
            )
            names = {
                row[0]
                for row in initial.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "memory" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == 7
            row = upgraded.execute("SELECT title FROM tasks").fetchone()
            assert row["title"] == "升级前的任务"
            assert _columns(upgraded, "memory") == [
                "id",
                "summary",
                "covered_message_id",
                "updated_at",
            ]
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_v4_database_gains_report_tables(tmp_path: Path) -> None:
    """An M4 group file gains reminders and reports without losing its summary."""
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, GROUP_MIGRATIONS[:4])
            assert user_version(initial) == 4
            initial.execute(
                """
                INSERT INTO memory (id, summary, covered_message_id, updated_at)
                VALUES (1, '升级前的摘要', 3, '2026-01-01T00:00:00Z')
                """
            )
            names = {
                row[0]
                for row in initial.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "reports" not in names
            assert "reminders_sent" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == len(GROUP_MIGRATIONS)
            row = upgraded.execute("SELECT summary FROM memory").fetchone()
            assert row["summary"] == "升级前的摘要"
            assert "content" in _columns(upgraded, "reports")
            assert "due_at" in _columns(upgraded, "reminders_sent")
            assert "kind" in _columns(upgraded, "proactive_log")
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_v5_database_gains_file_tables(tmp_path: Path) -> None:
    """An M5 group file gains file tables without losing its report."""
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, GROUP_MIGRATIONS[:5])
            assert user_version(initial) == 5
            initial.execute(
                """
                INSERT INTO reports (
                    kind, period_start, period_end, content,
                    created_by_kind, created_by_user_id, created_at
                ) VALUES (
                    'minutes', '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z',
                    '升级前的纪要', 'assistant', NULL, '2026-01-01T00:00:00Z'
                )
                """
            )
            names = {
                row[0]
                for row in initial.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "files" not in names
            assert "file_texts" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == len(GROUP_MIGRATIONS) == 7
            row = upgraded.execute("SELECT content FROM reports").fetchone()
            assert row["content"] == "升级前的纪要"
            assert "original_name" in _columns(upgraded, "files")
            assert "content" in _columns(upgraded, "file_texts")
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_v6_database_gains_github_tables(tmp_path: Path) -> None:
    """An M6 group file gains GitHub tables without losing its file row."""
    data_dir = tmp_path / "data"
    common = open_common(data_dir)
    try:
        create_user(
            common,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        group_id = "abc123def456ghij"
        common.execute(
            """
            INSERT INTO groups (id, name, invite_code, archived, created_by, created_at)
            VALUES (?, '第一组', 'ABCD234567', 0, 1, '2026-01-01T00:00:00Z')
            """,
            (group_id,),
        )
        directory = group_dir(data_dir, common, group_id)
        directory.mkdir(parents=True)
        (directory / "files").mkdir()
        initial = connect(directory / "group.db")
        try:
            migrate(initial, GROUP_MIGRATIONS[:6])
            assert user_version(initial) == 6
            initial.execute(
                """
                INSERT INTO files (
                    original_name, stored_name, size, mime, uploader_id,
                    text_status, text_chars, created_at
                ) VALUES (
                    'a.txt', '0123456789abcdef0123456789abcdef.txt', 1,
                    'text/plain', 1, 'ok', 1, '2026-01-01T00:00:00Z'
                )
                """
            )
            names = {
                row[0]
                for row in initial.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            assert "github_config" not in names
            assert "github_events" not in names
        finally:
            initial.close()
        upgraded = open_group_db(data_dir, common, group_id)
        try:
            assert user_version(upgraded) == len(GROUP_MIGRATIONS) == 7
            row = upgraded.execute("SELECT original_name FROM files").fetchone()
            assert row["original_name"] == "a.txt"
            assert "repo" in _columns(upgraded, "github_config")
            assert "token" in _columns(upgraded, "github_config")
            assert "external_id" in _columns(upgraded, "github_events")
        finally:
            upgraded.close()
    finally:
        common.close()


def test_group_dir_ignores_paths_that_are_not_in_the_database(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    conn = open_common(data_dir)
    try:
        planted = data_dir / "groups" / "zzzzzzzzzzzzzzzz"
        planted.mkdir(parents=True)
        (planted / "group.db").write_text("not a database", encoding="utf-8")
        for raw in ("zzzzzzzzzzzzzzzz", "../etc/passwd", "..", "a/b", "................", "ABC"):
            with pytest.raises(GroupNotFound):
                group_dir(data_dir, conn, raw)
        with pytest.raises(GroupNotFound):
            open_group_db(data_dir, conn, "zzzzzzzzzzzzzzzz")
        assert list(planted.iterdir()) == [planted / "group.db"]
    finally:
        conn.close()


def test_group_id_check_rejects_path_characters(tmp_path: Path) -> None:
    conn = open_common(tmp_path / "data")
    try:
        create_user(
            conn,
            system_clock,
            username="admin",
            password="adminpass1",
            display_name="管理员",
            role="admin",
            allow_student=False,
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO groups (id, name, invite_code, created_by, created_at)
                VALUES ('aaaaaaa/aaaaaaaa', '坏', 'ABCD234567', 1, '2026-01-01T00:00:00Z')
                """
            )
    finally:
        conn.close()


def test_concurrent_migrate_skips_a_step_another_connection_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two connections must not both run the same upgrade after one commits it."""
    path = tmp_path / "race.db"

    def step_v1(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE a (id INTEGER)")

    def step_v2(conn: sqlite3.Connection) -> None:
        entered.set()
        if not release.wait(5):
            raise TimeoutError("migration step was not released")
        conn.execute("CREATE TABLE b (id INTEGER)")

    initial = connect(path)
    try:
        migrate(initial, [step_v1])
    finally:
        initial.close()

    entered = threading.Event()
    release = threading.Event()
    b_connected = threading.Event()
    b_read = threading.Event()
    start_b = threading.Event()
    b_ident: dict[str, int] = {}
    errors: list[BaseException] = []
    real_user_version = user_version

    def tracking(conn: sqlite3.Connection) -> int:
        value = real_user_version(conn)
        if threading.get_ident() == b_ident.get("id"):
            b_read.set()
        return value

    monkeypatch.setattr("harness.db.connection.user_version", tracking)

    def run_a() -> None:
        conn = connect(path)
        try:
            migrate(conn, [step_v1, step_v2])
        except BaseException as exc:
            errors.append(exc)
        finally:
            conn.close()

    def run_b() -> None:
        b_ident["id"] = threading.get_ident()
        conn = connect(path)
        b_connected.set()
        if not start_b.wait(5):
            errors.append(TimeoutError("thread B was not started"))
            conn.close()
            return
        try:
            migrate(conn, [step_v1, step_v2])
        except BaseException as exc:
            errors.append(exc)
        finally:
            conn.close()

    thread_b = threading.Thread(target=run_b)
    thread_a = threading.Thread(target=run_a)
    thread_b.start()
    assert b_connected.wait(5)
    thread_a.start()
    assert entered.wait(5)
    start_b.set()
    assert b_read.wait(5)
    release.set()
    thread_a.join(timeout=5)
    thread_b.join(timeout=5)

    assert not errors, errors
    check = connect(path)
    try:
        assert user_version(check) == 2
        names = {
            row[0]
            for row in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "b" in names
    finally:
        check.close()


def test_common_v3_adds_nullable_unique_email(tmp_path: Path) -> None:
    from harness.db.common import migration_v1 as common_v1
    from harness.db.common import migration_v2 as common_v2

    conn = connect(tmp_path / "common.db")
    try:
        migrate(conn, [common_v1, common_v2])
        assert user_version(conn) == 2
        assert "email" not in _columns(conn, "users")
        conn.execute(
            """
            INSERT INTO users (
                username, password_hash, display_name, role,
                github_login, disabled, created_at
            ) VALUES ('alice', 'hash', '爱丽丝', 'student', NULL, 0, '2026-01-01T00:00:00Z')
            """
        )
        migrate(conn, COMMON_MIGRATIONS)
        assert user_version(conn) == 3
        assert _columns(conn, "users")[-1] == "email"
        alice_email = conn.execute(
            "SELECT email FROM users WHERE username = 'alice'"
        ).fetchone()[0]
        assert alice_email is None
        indexes = list(conn.execute("PRAGMA index_list('users')"))
        matched = [row for row in indexes if row["name"] == "idx_users_email"]
        assert len(matched) == 1
        assert int(matched[0]["unique"]) == 1
        info = list(conn.execute("PRAGMA index_info('idx_users_email')"))
        assert [row["name"] for row in info] == ["email"]
        conn.execute(
            """
            INSERT INTO users (
                username, password_hash, display_name, role,
                github_login, disabled, created_at, email
            ) VALUES ('bob', 'hash', '鲍勃', 'student', NULL, 0, '2026-01-01T00:00:00Z', NULL)
            """
        )
        conn.execute(
            """
            INSERT INTO users (
                username, password_hash, display_name, role,
                github_login, disabled, created_at, email
            ) VALUES (
                'cara', 'hash', '卡拉', 'student', NULL, 0,
                '2026-01-01T00:00:00Z', 'cara@example.com'
            )
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, display_name, role,
                    github_login, disabled, created_at, email
                ) VALUES (
                    'cara2', 'hash', '卡拉2', 'student', NULL, 0,
                    '2026-01-01T00:00:00Z', 'cara@example.com'
                )
                """
            )
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
