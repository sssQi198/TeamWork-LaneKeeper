"""Read and write chat messages in one group's database.

``create_user_message`` stores a member's text and the ``mention_assistant``
flag. ``@<assistant name>`` sets the flag even when the client sent false.
This module does not call a model and does not publish events. The HTTP layer
schedules the assistant after the user row commits. ``create_notice_message``
inserts the assistant's reply or a short system notice.

Callers must already have passed ``require_group(CHAT, ...)`` for user
messages. Notice rows are written by the assistant for a group id it already
holds. This module checks message text and mention targets, not the caller's role.
"""

import json
import sqlite3
from collections.abc import Callable

from harness.db.connection import transaction
from harness.errors import ApiError
from harness.present import message_out
from harness.timeutil import Clock, utc_timestamp
from harness.validate import MENTION_MAX, check_message_content

_COLUMNS = """
    id, sender_kind, sender_user_id, content, mentions, mention_assistant, created_at
"""
_MAX_USER_ID = 2**63 - 1
_NOTICE_KINDS = frozenset({"assistant", "system"})
# Longer than a user message so a model reply can finish the thought.
_NOTICE_MAX = 8000


def list_messages(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    *,
    before_id: int | None,
    after_id: int | None,
    limit: int,
    assistant_name: str,
) -> dict:
    """Return up to ``limit`` messages in ascending id order.

    No cursor: the newest page. ``before_id``: the newest page older than that
    id. ``after_id``: the oldest page newer than that id (reconnect catch-up).
    ``after_id`` may be 0, which means "from the first message".
    """
    if before_id is not None and after_id is not None:
        raise ApiError(422, "conflicting_cursors", "before_id 和 after_id 不能同时使用")
    if before_id is not None:
        rows = group_db.execute(
            f"""
            SELECT {_COLUMNS}
            FROM messages
            WHERE id < ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (before_id, limit),
        ).fetchall()
        rows = list(reversed(rows))
    elif after_id is not None:
        rows = group_db.execute(
            f"""
            SELECT {_COLUMNS}
            FROM messages
            WHERE id > ?
            ORDER BY id ASC
            LIMIT ?
            """,
            (after_id, limit),
        ).fetchall()
    else:
        rows = group_db.execute(
            f"""
            SELECT {_COLUMNS}
            FROM messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        rows = list(reversed(rows))
    return {"messages": _present_rows(common, rows, assistant_name)}


def create_user_message(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    clock: Clock,
    *,
    group_id: str,
    sender_user_id: int,
    content: str,
    mentions: list[int],
    mention_assistant: bool,
    assistant_name: str,
) -> dict:
    """Insert one user message and return its JSON shape. Does not call a model."""
    text = check_message_content(content)
    cleaned = _student_mentions(common, group_id, mentions)
    flagged = bool(mention_assistant) or _text_mentions_assistant(text, assistant_name)
    created_at = utc_timestamp(clock)
    with transaction(group_db):
        group_db.execute(
            """
            INSERT INTO messages (
                sender_kind, sender_user_id, content, mentions,
                mention_assistant, created_at
            ) VALUES ('user', ?, ?, ?, ?, ?)
            """,
            (
                sender_user_id,
                text,
                json.dumps(cleaned, separators=(",", ":")),
                1 if flagged else 0,
                created_at,
            ),
        )
        message_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
    row = group_db.execute(
        f"SELECT {_COLUMNS} FROM messages WHERE id = ?",
        (message_id,),
    ).fetchone()
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    presented = _present_rows(common, [row], assistant_name)
    return presented[0]


def create_notice_message(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    clock: Clock,
    *,
    sender_kind: str,
    content: str,
    assistant_name: str,
    mentions: list[int] | None = None,
    group_id: str | None = None,
    within_transaction: Callable[[sqlite3.Connection], None] | None = None,
) -> dict:
    """Insert an assistant or system row. ``sender_user_id`` stays null.

    ``mentions`` must be student members of ``group_id``. ``mention_assistant``
    stays false so a reminder does not start another assistant run.
    ``within_transaction`` runs in the same transaction, after the insert, and
    must not begin or commit a transaction of its own. Does not publish. The
    caller broadcasts ``message.created`` after this returns, which is after
    the insert has committed.
    """
    if sender_kind not in _NOTICE_KINDS:
        raise ValueError("notice sender must be assistant or system")
    text = _notice_text(content)
    if mentions:
        if not group_id:
            raise ValueError("group_id is required when mentioning users")
        cleaned = _student_mentions(common, group_id, mentions)
    else:
        cleaned = []
    created_at = utc_timestamp(clock)
    with transaction(group_db):
        group_db.execute(
            """
            INSERT INTO messages (
                sender_kind, sender_user_id, content, mentions,
                mention_assistant, created_at
            ) VALUES (?, NULL, ?, ?, 0, ?)
            """,
            (sender_kind, text, json.dumps(cleaned, separators=(",", ":")), created_at),
        )
        message_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
        if within_transaction is not None:
            within_transaction(group_db)
    row = group_db.execute(
        f"SELECT {_COLUMNS} FROM messages WHERE id = ?",
        (message_id,),
    ).fetchone()
    if row is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    return _present_rows(common, [row], assistant_name)[0]


def last_message_id(group_db: sqlite3.Connection) -> int:
    """Highest message id, or 0 when the group has no messages yet."""
    row = group_db.execute("SELECT MAX(id) AS n FROM messages").fetchone()
    if row is None or row["n"] is None:
        return 0
    return int(row["n"])


def _present_rows(
    common: sqlite3.Connection,
    rows: list[sqlite3.Row],
    assistant_name: str,
) -> list[dict]:
    names = _display_names(
        common,
        [int(row["sender_user_id"]) for row in rows if row["sender_user_id"] is not None],
    )
    presented: list[dict] = []
    for row in rows:
        kind = row["sender_kind"]
        if kind == "user":
            display_name = names.get(int(row["sender_user_id"]))
        elif kind == "assistant":
            display_name = assistant_name
        else:
            display_name = "系统"
        presented.append(message_out(row, display_name=display_name))
    return presented


def _display_names(common: sqlite3.Connection, user_ids: list[int]) -> dict[int, str]:
    unique = sorted(set(user_ids))
    if not unique:
        return {}
    placeholders = ",".join("?" * len(unique))
    rows = common.execute(
        f"SELECT id, display_name FROM users WHERE id IN ({placeholders})",
        unique,
    ).fetchall()
    return {int(row["id"]): row["display_name"] for row in rows}


def _student_mentions(
    common: sqlite3.Connection,
    group_id: str,
    mentions: list[int],
) -> list[int]:
    """Keep the first occurrence of each id. Every id must be a student member."""
    if len(mentions) > MENTION_MAX:
        raise ApiError(422, "invalid_mention", "一次最多提及 100 个用户")
    unique: list[int] = []
    seen: set[int] = set()
    for user_id in mentions:
        if isinstance(user_id, bool) or not isinstance(user_id, int):
            raise ApiError(422, "invalid_mention", "提及的用户必须是本组学生")
        if user_id < 1 or user_id > _MAX_USER_ID:
            raise ApiError(422, "invalid_mention", "提及的用户必须是本组学生")
        if user_id in seen:
            continue
        seen.add(user_id)
        unique.append(user_id)
    if not unique:
        return []
    placeholders = ",".join("?" * len(unique))
    rows = common.execute(
        f"""
        SELECT users.id
        FROM users
        JOIN memberships ON memberships.user_id = users.id
        WHERE memberships.group_id = ?
          AND users.role = 'student'
          AND users.id IN ({placeholders})
        """,
        (group_id, *unique),
    ).fetchall()
    allowed = {int(row["id"]) for row in rows}
    if any(user_id not in allowed for user_id in unique):
        raise ApiError(422, "invalid_mention", "提及的用户必须是本组学生")
    return unique


def _notice_text(content: str) -> str:
    text = content.replace("\x00", "").strip()
    if not text:
        text = "（空回复）"
    if len(text) > _NOTICE_MAX:
        text = text[: _NOTICE_MAX - 1] + "…"
    return text


def _text_mentions_assistant(content: str, assistant_name: str) -> bool:
    name = assistant_name.strip()
    if not name:
        return False
    return f"@{name}" in content
