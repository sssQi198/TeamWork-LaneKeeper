"""Whitelisted JSON shapes. Database rows are never returned directly."""

import json
import sqlite3

from harness.auth.permissions import STAFF_ROLES


def user_out(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "display_name": row["display_name"],
        "role": row["role"],
        "github_login": row["github_login"],
        "disabled": bool(row["disabled"]),
        "created_at": row["created_at"],
    }


def member_out(row: sqlite3.Row) -> dict:
    return {
        "user_id": row["user_id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "github_login": row["github_login"],
        "disabled": bool(row["disabled"]),
        "joined_at": row["joined_at"],
    }


def group_out(
    row: sqlite3.Row,
    *,
    include_invite: bool,
    members: list[dict] | None = None,
    joined_at: str | None = None,
) -> dict:
    payload = {
        "id": row["id"],
        "name": row["name"],
        "archived": bool(row["archived"]),
        "daily_token_limit": row["daily_token_limit"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }
    if include_invite:
        payload["invite_code"] = row["invite_code"]
    if joined_at is not None:
        payload["joined_at"] = joined_at
    if members is not None:
        payload["members"] = members
    return payload


def sees_invite_code(role: str, *, is_member: bool = False) -> bool:
    """Staff see invite codes. A student sees one only for a group they belong to."""
    if role in STAFF_ROLES:
        return True
    return role == "student" and is_member


def message_out(row: sqlite3.Row, *, display_name: str | None) -> dict:
    """One chat message. ``mentions`` is stored as a JSON array."""
    raw_mentions = row["mentions"]
    mentions = json.loads(raw_mentions) if isinstance(raw_mentions, str) else list(raw_mentions)
    user_id = row["sender_user_id"]
    return {
        "id": int(row["id"]),
        "sender": {
            "kind": row["sender_kind"],
            "user_id": None if user_id is None else int(user_id),
            "display_name": display_name,
        },
        "content": row["content"],
        "mentions": mentions,
        "mention_assistant": bool(row["mention_assistant"]),
        "created_at": row["created_at"],
    }


def task_out(row: sqlite3.Row) -> dict:
    """One task, without its change log. Timestamps are stored UTC strings."""
    assignee = row["assignee_id"]
    creator = row["created_by_user_id"]
    return {
        "id": int(row["id"]),
        "title": row["title"],
        "description": row["description"],
        "status": row["status"],
        "assignee_id": None if assignee is None else int(assignee),
        "due_at": row["due_at"],
        "created_by": {
            "kind": row["created_by_kind"],
            "user_id": None if creator is None else int(creator),
        },
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def report_out(row: sqlite3.Row) -> dict:
    """One stored report. ``created_by.user_id`` is null for assistant rows."""
    user_id = row["created_by_user_id"]
    return {
        "id": int(row["id"]),
        "kind": row["kind"],
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "content": row["content"],
        "created_by": {
            "kind": row["created_by_kind"],
            "user_id": None if user_id is None else int(user_id),
        },
        "created_at": row["created_at"],
    }


def file_out(row: sqlite3.Row) -> dict:
    """One uploaded file. The on-disk name and the extracted text are omitted."""
    return {
        "id": int(row["id"]),
        "original_name": row["original_name"],
        "size": int(row["size"]),
        "mime": row["mime"],
        "uploader_id": int(row["uploader_id"]),
        "text_status": row["text_status"],
        "text_chars": int(row["text_chars"]),
        "created_at": row["created_at"],
    }


def usage_out(row: sqlite3.Row) -> dict:
    """One usage row. Model keys and session tokens are not in this table."""
    model = row["model"]
    return {
        "id": int(row["id"]),
        "group_id": row["group_id"],
        "kind": row["kind"],
        "model": None if model is None else str(model),
        "prompt_tokens": int(row["prompt_tokens"]),
        "completion_tokens": int(row["completion_tokens"]),
        "created_at": row["created_at"],
    }


def github_event_out(row: sqlite3.Row) -> dict:
    """One polled GitHub event. Tokens are not columns on this row."""
    task_id = row["task_id"]
    return {
        "id": int(row["id"]),
        "kind": row["kind"],
        "external_id": row["external_id"],
        "title": row["title"],
        "url": row["url"],
        "author": row["author"],
        "occurred_at": row["occurred_at"],
        "task_id": None if task_id is None else int(task_id),
        "created_at": row["created_at"],
    }


def activity_out(row: sqlite3.Row) -> dict:
    """One change record. ``detail`` is stored as a JSON object."""
    raw_detail = row["detail"]
    detail = json.loads(raw_detail) if isinstance(raw_detail, str) else raw_detail
    actor = row["actor_user_id"]
    return {
        "id": int(row["id"]),
        "task_id": int(row["task_id"]),
        "actor": {
            "kind": row["actor_kind"],
            "user_id": None if actor is None else int(actor),
        },
        "action": row["action"],
        "detail": detail,
        "created_at": row["created_at"],
    }
