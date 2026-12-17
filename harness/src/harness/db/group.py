"""Per-group directories and the ``group.db`` migration chain.

``group_dir`` is the only way to turn a group id into a filesystem path. It
loads the id from ``common.db`` and ignores any string that is not already a
stored group id, so client input cannot escape the data directory.

Version 1 is the marker table shipped with M1. Version 2 adds ``messages``.
Version 3 adds ``tasks`` and ``task_activity``. Version 4 adds ``memory``.
Version 5 adds ``reminders_sent``, ``reports``, and ``proactive_log``.
Version 6 adds ``files`` and ``file_texts``.
Version 7 adds ``github_config`` and ``github_events``.
Later milestones append another function to ``GROUP_MIGRATIONS``. Never edit
a migration that has already shipped. See ``harness.db.connection``.
"""

import re
import sqlite3
from pathlib import Path

from harness.db.connection import Migration, connect, migrate

GROUP_ID_PATTERN = re.compile(r"^[a-z0-9]{16}$")
GROUP_DB_NAME = "group.db"
FILES_DIR_NAME = "files"


class GroupNotFound(Exception):
    """The id is not a group that exists in the common database."""

    def __init__(self, group_id: str) -> None:
        super().__init__("group not found")
        self.group_id = group_id


def migration_v1(conn: sqlite3.Connection) -> None:
    """Marker schema. Business tables (messages, tasks, ...) start at v2."""
    conn.execute(
        """
        CREATE TABLE schema_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO schema_info (key, value) VALUES (?, ?)",
        ("component", "group"),
    )


def migration_v2(conn: sqlite3.Connection) -> None:
    """Chat history. M2 inserts ``user`` rows; assistant and system fit the same table.

    ``sender_user_id`` is not a foreign key: users live in ``common.db``, and a
    group file cannot reference another database. Assistant and system rows
    leave it null. ``mentions`` is a JSON array of user ids.
    """
    conn.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_kind TEXT NOT NULL CHECK (
                sender_kind IN ('user', 'assistant', 'system')
            ),
            sender_user_id INTEGER,
            content TEXT NOT NULL,
            mentions TEXT NOT NULL CHECK (json_valid(mentions)),
            mention_assistant INTEGER NOT NULL CHECK (mention_assistant IN (0, 1)),
            created_at TEXT NOT NULL,
            CHECK (
                (sender_kind = 'user' AND sender_user_id IS NOT NULL)
                OR (sender_kind IN ('assistant', 'system') AND sender_user_id IS NULL)
            )
        )
        """
    )


def migration_v3(conn: sqlite3.Connection) -> None:
    """Tasks and the change log.

    User ids are not foreign keys: users live in ``common.db``. Activity rows
    are kept after the task row is deleted, so ``task_id`` is not a foreign
    key either. ``status`` is only ``todo``, ``doing``, or ``done``.
    """
    conn.execute(
        """
        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('todo', 'doing', 'done')),
            assignee_id INTEGER,
            due_at TEXT,
            created_by_kind TEXT NOT NULL CHECK (
                created_by_kind IN ('user', 'assistant', 'system')
            ),
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT,
            CHECK (
                (created_by_kind = 'user' AND created_by_user_id IS NOT NULL)
                OR (
                    created_by_kind IN ('assistant', 'system')
                    AND created_by_user_id IS NULL
                )
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE task_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            actor_kind TEXT NOT NULL CHECK (
                actor_kind IN ('user', 'assistant', 'system')
            ),
            actor_user_id INTEGER,
            action TEXT NOT NULL,
            detail TEXT NOT NULL CHECK (json_valid(detail)),
            created_at TEXT NOT NULL,
            CHECK (
                (actor_kind = 'user' AND actor_user_id IS NOT NULL)
                OR (
                    actor_kind IN ('assistant', 'system')
                    AND actor_user_id IS NULL
                )
            )
        )
        """
    )
    conn.execute("CREATE INDEX tasks_by_status ON tasks (status, id)")
    conn.execute("CREATE INDEX task_activity_by_task ON task_activity (task_id, id)")


def migration_v4(conn: sqlite3.Connection) -> None:
    """One rolling summary per group database.

    ``covered_message_id`` is the last message folded into ``summary``.
    Messages with a greater id are not part of the summary yet. The single
    allowed id is 1, so a group cannot accumulate competing summaries.
    """
    conn.execute(
        """
        CREATE TABLE memory (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            summary TEXT NOT NULL,
            covered_message_id INTEGER NOT NULL CHECK (covered_message_id >= 0),
            updated_at TEXT NOT NULL
        )
        """
    )


def migration_v5(conn: sqlite3.Connection) -> None:
    """Deadline reminders, reports, and the daily cap on proactive messages.

    ``reminders_sent.due_at`` is the task's due time at send time. A later edit
    of that due time does not match the old row, so the reminder arms again.
    ``proactive_log`` counts merged reminders and weekly reports toward the
    per-group daily cap. It is not a plan section 4.2 table; the cap needs one
    row per speech, and ``reminders_sent`` is one row per task.
    """
    conn.execute(
        """
        CREATE TABLE reminders_sent (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (
                kind IN (
                    'before_24h', 'before_2h', 'overdue',
                    'overdue_1', 'overdue_2', 'overdue_3'
                )
            ),
            due_at TEXT NOT NULL,
            sent_at TEXT NOT NULL,
            UNIQUE (task_id, kind, due_at)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('weekly', 'minutes', 'progress')),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            content TEXT NOT NULL CHECK (length(content) > 0),
            created_by_kind TEXT NOT NULL CHECK (
                created_by_kind IN ('user', 'assistant', 'system')
            ),
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            CHECK (
                (created_by_kind = 'user' AND created_by_user_id IS NOT NULL)
                OR (
                    created_by_kind IN ('assistant', 'system')
                    AND created_by_user_id IS NULL
                )
            )
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX reports_one_weekly_period
        ON reports (period_start, period_end)
        WHERE kind = 'weekly'
        """
    )
    conn.execute(
        """
        CREATE TABLE proactive_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('reminder', 'weekly')),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX reminders_sent_by_task ON reminders_sent (task_id, due_at)")
    conn.execute("CREATE INDEX reports_by_created ON reports (created_at, id)")
    conn.execute("CREATE INDEX proactive_log_by_time ON proactive_log (created_at)")


def migration_v6(conn: sqlite3.Connection) -> None:
    """Uploaded files. Extracted characters live in ``file_texts``, not in list rows.

    ``stored_name`` is the server-generated name inside the group's ``files``
    directory. It cannot contain a slash. ``text_status`` is ``ok``,
    ``truncated``, ``no_text``, or ``failed``. Empty text is not stored as a
    successful extraction: ``no_text`` and ``failed`` keep ``text_chars`` at 0
    and have no ``file_texts`` row. Deleting a file removes its text row.
    """
    conn.execute(
        """
        CREATE TABLE files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_name TEXT NOT NULL,
            stored_name TEXT NOT NULL UNIQUE CHECK (
                length(stored_name) > 0
                AND instr(stored_name, '/') = 0
                AND instr(stored_name, char(92)) = 0
            ),
            size INTEGER NOT NULL CHECK (size >= 0),
            mime TEXT NOT NULL,
            uploader_id INTEGER NOT NULL,
            text_status TEXT NOT NULL CHECK (
                text_status IN ('ok', 'truncated', 'no_text', 'failed')
            ),
            text_chars INTEGER NOT NULL CHECK (text_chars >= 0),
            created_at TEXT NOT NULL,
            CHECK (
                (text_status IN ('no_text', 'failed') AND text_chars = 0)
                OR (text_status IN ('ok', 'truncated') AND text_chars > 0)
            )
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE file_texts (
            file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
            content TEXT NOT NULL CHECK (length(content) > 0)
        )
        """
    )


def migration_v7(conn: sqlite3.Connection) -> None:
    """GitHub settings and polled events.

    One config row. The token column is write-only at the HTTP API: responses
    select whether a token is set and never the value. ``github_events`` is
    unique on kind and external id, so the same commit or pull request is not
    inserted again when a later poll returns it.
    """
    conn.execute(
        """
        CREATE TABLE github_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            repo TEXT,
            token TEXT,
            etag_commits TEXT,
            etag_pulls TEXT,
            etag_issues TEXT,
            rate_remaining INTEGER,
            rate_reset_at TEXT,
            last_polled_at TEXT,
            status TEXT,
            status_message TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE github_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('commit', 'pull', 'issue')),
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT,
            author TEXT,
            occurred_at TEXT NOT NULL,
            task_id INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE (kind, external_id)
        )
        """
    )
    conn.execute("CREATE INDEX github_events_by_time ON github_events (occurred_at, id)")


# Append new functions here. Do not edit a migration that has already shipped.
GROUP_MIGRATIONS: list[Migration] = [
    migration_v1,
    migration_v2,
    migration_v3,
    migration_v4,
    migration_v5,
    migration_v6,
    migration_v7,
]


def group_dir(data_dir: Path, common: sqlite3.Connection, group_id: str) -> Path:
    """Resolve ``groups/<id>`` for a group that exists in ``common``.

    The returned path is built from the id stored in the database, not from
    the raw argument. This function does not create directories.
    """
    if not isinstance(group_id, str) or GROUP_ID_PATTERN.fullmatch(group_id) is None:
        raise GroupNotFound(str(group_id))
    row = common.execute("SELECT id FROM groups WHERE id = ?", (group_id,)).fetchone()
    if row is None:
        raise GroupNotFound(group_id)
    stored_id = row["id"]
    if not isinstance(stored_id, str) or GROUP_ID_PATTERN.fullmatch(stored_id) is None:
        raise GroupNotFound(group_id)
    root = (Path(data_dir) / "groups").resolve()
    path = (root / stored_id).resolve()
    if path.parent != root:
        raise GroupNotFound(group_id)
    return path


def open_group_db(
    data_dir: Path, common: sqlite3.Connection, group_id: str
) -> sqlite3.Connection:
    """Open one group's database, creating the directory if the group is real.

    Async callers must run this in a worker thread. Do not share the connection.
    """
    directory = group_dir(data_dir, common, group_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / FILES_DIR_NAME).mkdir(exist_ok=True)
    conn = connect(directory / GROUP_DB_NAME)
    try:
        migrate(conn, GROUP_MIGRATIONS)
    except Exception:
        conn.close()
        raise
    return conn


def initialize_group_storage(
    data_dir: Path, common: sqlite3.Connection, group_id: str
) -> Path:
    """Create ``groups/<id>/files`` and an upgraded ``group.db``."""
    conn = open_group_db(data_dir, common, group_id)
    conn.close()
    return group_dir(data_dir, common, group_id)
