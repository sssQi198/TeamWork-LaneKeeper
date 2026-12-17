"""Session tokens. The database stores only the SHA-256 hex digest."""

import hashlib
import secrets
import sqlite3
from datetime import timedelta

from harness.timeutil import Clock, format_utc, is_expired

SESSION_TTL = timedelta(days=30)
_TOKEN_BYTES = 32
_MAX_TOKEN_LENGTH = 512


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_session(conn: sqlite3.Connection, user_id: int, clock: Clock) -> tuple[str, str]:
    """Insert a session and return ``(raw_token, expires_at)``.

    The raw token is returned once to the caller and is not stored.
    """
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    created = clock()
    expires = created + SESSION_TTL
    created_at = format_utc(created)
    expires_at = format_utc(expires)
    conn.execute(
        """
        INSERT INTO sessions (token_hash, user_id, created_at, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (hash_token(token), user_id, created_at, expires_at),
    )
    return token, expires_at


def find_active_user(conn: sqlite3.Connection, token: str, clock: Clock) -> sqlite3.Row | None:
    """Return the user row for a live token, or ``None`` when it cannot be used.

    Expired rows are deleted. Disabled users are returned so the caller can
    tell "disabled" apart from "missing"; the caller must still reject them.
    """
    if not token or len(token) > _MAX_TOKEN_LENGTH:
        return None
    row = conn.execute(
        """
        SELECT users.id, users.username, users.password_hash, users.display_name,
               users.role, users.github_login, users.disabled, users.created_at,
               sessions.token_hash, sessions.expires_at
        FROM sessions
        JOIN users ON users.id = sessions.user_id
        WHERE sessions.token_hash = ?
        """,
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    if is_expired(row["expires_at"], clock()):
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
        return None
    return row


def delete_session(conn: sqlite3.Connection, token_hash: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def delete_user_sessions(
    conn: sqlite3.Connection, user_id: int, *, keep: str | None = None
) -> None:
    if keep is None:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return
    conn.execute(
        "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
        (user_id, keep),
    )
