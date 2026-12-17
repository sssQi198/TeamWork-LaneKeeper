"""Schema and opener for the shared ``common.db`` database."""

import sqlite3
from pathlib import Path

from harness.db.connection import Migration, connect, migrate

COMMON_DB_NAME = "common.db"


def migration_v1(conn: sqlite3.Connection) -> None:
    """Initial common schema: users, sessions, groups, memberships, usage_log.

    ``usage_log.id`` is a surrogate key so later milestones can address a row.
    The other columns match the shared plan. ``usage_log.group_id`` is not a
    foreign key, so a future group deletion can keep or drop usage history
    explicitly.
    """
    conn.execute(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin', 'teacher', 'ta', 'student')),
            github_login TEXT,
            disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1)),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE groups (
            id TEXT PRIMARY KEY CHECK (
                length(id) = 16 AND id NOT GLOB '*[^a-z0-9]*'
            ),
            name TEXT NOT NULL,
            invite_code TEXT NOT NULL UNIQUE,
            archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
            daily_token_limit INTEGER,
            created_by INTEGER NOT NULL REFERENCES users(id),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE memberships (
            group_id TEXT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (group_id, user_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE usage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            model TEXT,
            prompt_tokens INTEGER NOT NULL,
            completion_tokens INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX idx_sessions_user_id ON sessions(user_id)")
    conn.execute("CREATE INDEX idx_memberships_user_id ON memberships(user_id)")
    conn.execute("CREATE INDEX idx_usage_log_group_id ON usage_log(group_id)")


def migration_v2(conn: sqlite3.Connection) -> None:
    """Admin-managed model settings. Values override the environment after save.

    ``llm_api_key`` is stored so the process can call the model. HTTP responses
    never select this table. A full site backup of ``common.db`` includes it.
    """
    conn.execute(
        """
        CREATE TABLE runtime_config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )


def migration_v3(conn: sqlite3.Connection) -> None:
    """Add a nullable unique email. Several NULLs are allowed.

    SQLite unique indexes treat NULL as distinct, so username-only accounts
    do not collide. A non-null email belongs to one row. Do not store the
    website password in this column.
    """
    conn.execute("ALTER TABLE users ADD COLUMN email TEXT")
    conn.execute("CREATE UNIQUE INDEX idx_users_email ON users(email)")


# Append new functions here. Do not edit migration_v1 after M1 ships.
COMMON_MIGRATIONS: list[Migration] = [migration_v1, migration_v2, migration_v3]


def common_db_path(data_dir: Path) -> Path:
    return Path(data_dir) / COMMON_DB_NAME


def open_common(data_dir: Path) -> sqlite3.Connection:
    """Open ``common.db`` and upgrade it to the latest version."""
    conn = connect(common_db_path(data_dir))
    try:
        migrate(conn, COMMON_MIGRATIONS)
    except Exception:
        conn.close()
        raise
    return conn
