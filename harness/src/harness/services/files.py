"""Store, list, read, and delete one group's uploaded files.

``save_upload`` opens the databases itself and closes them before returning.
Other functions use the connections the caller already opened. None of them
publish events. The on-disk name is generated in ``harness.files.storage``
and is not part of the returned JSON.
"""

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from harness.db.common import open_common
from harness.db.connection import transaction
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.files.content import (
    classify,
    download_media_type,
    ensure_size,
    extract_text,
)
from harness.files.limits import (
    HTTP_LIST_LIMIT,
    READ_DEFAULT_CHARS,
    READ_MAX_CHARS,
    TOOL_LIST_LIMIT,
)
from harness.files.names import attachment_filename
from harness.files.status import (
    BAD_OFFSET_MESSAGE,
    MISSING_TOOL_MESSAGE,
    PAST_END_TOOL_MESSAGE,
    SLICE_TOOL_MESSAGE,
    TRUNCATED_TOOL_NOTE,
    UNREADABLE,
    unreadable_message,
)
from harness.files.storage import (
    files_directory,
    new_stored_name,
    remove_bytes,
    resolve_stored,
    write_bytes,
)
from harness.present import file_out, message_out
from harness.timeutil import Clock, utc_timestamp

logger = logging.getLogger(__name__)

_FILE_COLUMNS = """
    id, original_name, size, mime, uploader_id, text_status, text_chars, created_at
"""
_MESSAGE_COLUMNS = """
    id, sender_kind, sender_user_id, content, mentions, mention_assistant, created_at
"""


@dataclass(frozen=True)
class SavedUpload:
    """The public file object and the system message, after both have committed."""

    file: dict
    message: dict


@dataclass(frozen=True)
class Download:
    """A file that is safe to send. ``path`` was resolved from the stored name."""

    path: Path
    media_type: str
    filename: str


def save_upload(
    data_dir: Path,
    clock: Clock,
    *,
    group_id: str,
    uploader_id: int,
    uploader_name: str,
    filename: str,
    payload: bytes,
    max_bytes: int,
    max_chars: int,
) -> SavedUpload:
    """Validate, extract, store, and write the system message. Does not publish.

    Classification and extraction run before the database is opened. The
    whole function is meant to be called from a worker thread.
    """
    ensure_size(payload, max_bytes)
    classified = classify(filename, payload, max_bytes=max_bytes)
    status, text = extract_text(classified, payload, max_chars)
    if status in {"ok", "truncated"} and not text:
        status, text = "no_text", ""
    common = open_common(data_dir)
    try:
        try:
            group_db = open_group_db(data_dir, common, group_id)
        except GroupNotFound:
            raise ApiError(404, "not_found", "小组不存在") from None
        try:
            return _persist(
                group_db,
                common,
                data_dir,
                clock,
                group_id=group_id,
                uploader_id=uploader_id,
                uploader_name=uploader_name,
                original_name=classified.original_name,
                extension=classified.extension,
                mime=classified.mime,
                payload=payload,
                text_status=status,
                text=text,
            )
        finally:
            group_db.close()
    finally:
        common.close()


def list_files(group_db: sqlite3.Connection, *, limit: int = HTTP_LIST_LIMIT) -> dict:
    """Public file records, oldest first. Extracted text is not included."""
    capped = limit if limit > 0 else 1
    rows = group_db.execute(
        f"""
        SELECT {_FILE_COLUMNS}
        FROM files
        ORDER BY id
        LIMIT ?
        """,
        (capped,),
    ).fetchall()
    return {"files": [file_out(row) for row in rows]}


def list_for_tool(group_db: sqlite3.Connection) -> dict:
    """The assistant's file list. ``truncated`` is true when some rows were cut."""
    files = list_files(group_db, limit=TOOL_LIST_LIMIT + 1)["files"]
    truncated = len(files) > TOOL_LIST_LIMIT
    if truncated:
        files = files[:TOOL_LIST_LIMIT]
    return {"ok": True, "files": files, "truncated": truncated}


def read_excerpt(
    group_db: sqlite3.Connection,
    *,
    file_id: int,
    offset: int,
    limit: int,
) -> dict:
    """One slice of stored text, or an explanation when the file cannot be read.

    This only looks in the database it was given. A missing id is a missing
    file in this group, not a reason to look anywhere else.
    """
    if isinstance(file_id, bool) or not isinstance(file_id, int) or file_id < 1:
        return {"ok": False, "message": MISSING_TOOL_MESSAGE}
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return {"ok": False, "message": BAD_OFFSET_MESSAGE}
    row = group_db.execute(
        f"SELECT {_FILE_COLUMNS} FROM files WHERE id = ?",
        (file_id,),
    ).fetchone()
    if row is None:
        return {"ok": False, "message": MISSING_TOOL_MESSAGE}
    described = _described(row)
    if row["text_status"] in UNREADABLE or int(row["text_chars"]) <= 0:
        return {
            "ok": False,
            **described,
            "message": unreadable_message(str(row["text_status"])),
        }
    text_row = group_db.execute(
        "SELECT content FROM file_texts WHERE file_id = ?",
        (file_id,),
    ).fetchone()
    if text_row is None or not str(text_row["content"]):
        return {"ok": False, **described, "message": unreadable_message("failed")}
    content = str(text_row["content"])
    if offset >= len(content):
        return {
            "ok": True,
            "done": True,
            **described,
            "offset": offset,
            "text": "",
            "next_offset": None,
            "message": PAST_END_TOOL_MESSAGE,
        }
    excerpt = content[offset : offset + _bounded_limit(limit)]
    finished = offset + len(excerpt) >= len(content)
    message = SLICE_TOOL_MESSAGE
    if row["text_status"] == "truncated" and offset == 0:
        message = f"{message} {TRUNCATED_TOOL_NOTE}"
    return {
        "ok": True,
        "done": finished,
        **described,
        "offset": offset,
        "text": excerpt,
        "next_offset": None if finished else offset + len(excerpt),
        "message": message,
    }


def open_download(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    data_dir: Path,
    *,
    group_id: str,
    file_id: int,
) -> Download:
    """Resolve the stored file. The download name is not the on-disk name."""
    row = _require_file(group_db, file_id)
    directory = files_directory(data_dir, common, group_id)
    path = resolve_stored(directory, str(row["stored_name"]))
    if not path.is_file():
        raise ApiError(404, "not_found", "文件不存在")
    return Download(
        path=path,
        media_type=download_media_type(str(row["mime"])),
        filename=attachment_filename(str(row["original_name"])),
    )


def delete_file(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    data_dir: Path,
    *,
    group_id: str,
    file_id: int,
) -> dict:
    """Delete the row, its extracted text, and the bytes. Does not publish."""
    row = _require_file(group_db, file_id)
    removed = file_out(row)
    stored_name = str(row["stored_name"])
    directory = files_directory(data_dir, common, group_id)
    with transaction(group_db):
        group_db.execute("DELETE FROM file_texts WHERE file_id = ?", (removed["id"],))
        group_db.execute("DELETE FROM files WHERE id = ?", (removed["id"],))
    remove_bytes(directory, stored_name)
    leftover = directory / stored_name
    if leftover.exists():
        logger.warning(
            "uploaded file could not be removed for group %s file %s",
            group_id,
            removed["id"],
        )
    return removed


def _persist(
    group_db: sqlite3.Connection,
    common: sqlite3.Connection,
    data_dir: Path,
    clock: Clock,
    *,
    group_id: str,
    uploader_id: int,
    uploader_name: str,
    original_name: str,
    extension: str,
    mime: str,
    payload: bytes,
    text_status: str,
    text: str,
) -> SavedUpload:
    directory = files_directory(data_dir, common, group_id)
    stored_name = _allocate(group_db, directory, extension)
    write_bytes(directory, stored_name, payload)
    committed = False
    try:
        created_at = utc_timestamp(clock)
        who = uploader_name.strip() or "一位组员"
        notice = f"{who} 上传了文件「{original_name}」"
        with transaction(group_db):
            group_db.execute(
                """
                INSERT INTO files (
                    original_name, stored_name, size, mime, uploader_id,
                    text_status, text_chars, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    original_name,
                    stored_name,
                    len(payload),
                    mime,
                    uploader_id,
                    text_status,
                    len(text),
                    created_at,
                ),
            )
            file_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
            if text:
                group_db.execute(
                    "INSERT INTO file_texts (file_id, content) VALUES (?, ?)",
                    (file_id, text),
                )
            group_db.execute(
                """
                INSERT INTO messages (
                    sender_kind, sender_user_id, content, mentions,
                    mention_assistant, created_at
                ) VALUES ('system', NULL, ?, '[]', 0, ?)
                """,
                (notice, created_at),
            )
            message_id = int(group_db.execute("SELECT last_insert_rowid()").fetchone()[0])
        committed = True
        file_row = group_db.execute(
            f"SELECT {_FILE_COLUMNS} FROM files WHERE id = ?",
            (file_id,),
        ).fetchone()
        message_row = group_db.execute(
            f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE id = ?",
            (message_id,),
        ).fetchone()
        if file_row is None or message_row is None:
            raise ApiError(500, "internal_error", "服务器内部错误")
        return SavedUpload(
            file=file_out(file_row),
            message=message_out(message_row, display_name="系统"),
        )
    except Exception:
        if not committed:
            remove_bytes(directory, stored_name)
        raise


def _allocate(group_db: sqlite3.Connection, directory: Path, extension: str) -> str:
    for _ in range(5):
        stored = new_stored_name(extension)
        if (directory / stored).exists():
            continue
        row = group_db.execute(
            "SELECT 1 FROM files WHERE stored_name = ?",
            (stored,),
        ).fetchone()
        if row is None:
            return stored
    raise ApiError(500, "internal_error", "服务器内部错误")


def _require_file(group_db: sqlite3.Connection, file_id: int) -> sqlite3.Row:
    if file_id < 1:
        raise ApiError(404, "not_found", "文件不存在")
    row = group_db.execute(
        f"SELECT {_FILE_COLUMNS}, stored_name FROM files WHERE id = ?",
        (file_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "文件不存在")
    return row


def _described(row: sqlite3.Row) -> dict:
    return {
        "file_id": int(row["id"]),
        "original_name": row["original_name"],
        "text_status": row["text_status"],
        "text_chars": int(row["text_chars"]),
    }


def _bounded_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        return READ_DEFAULT_CHARS
    if limit < 1:
        return 1
    if limit > READ_MAX_CHARS:
        return READ_MAX_CHARS
    return limit
