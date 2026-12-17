"""Paths under ``groups/<id>/files``.

The directory comes from ``group_dir``, which only accepts an id already
stored in ``common.db``. The file name is generated here. Client text never
becomes a path segment.
"""

import re
import secrets
import sqlite3
from pathlib import Path

from harness.db.group import FILES_DIR_NAME, group_dir
from harness.errors import ApiError

_STORED_NAME = re.compile(r"^[0-9a-f]{32}\.(?:pdf|docx|md|markdown|txt)$")
_EXTENSION = re.compile(r"^\.(?:pdf|docx|md|markdown|txt)$")


def files_directory(data_dir: Path, common: sqlite3.Connection, group_id: str) -> Path:
    """Return the group's ``files`` directory, creating it when the group is real."""
    root = group_dir(data_dir, common, group_id).resolve()
    directory = (root / FILES_DIR_NAME).resolve()
    if directory.parent != root:
        raise ApiError(500, "internal_error", "服务器内部错误")
    directory.mkdir(exist_ok=True)
    return directory


def new_stored_name(extension: str) -> str:
    """A random on-disk name. ``extension`` includes the leading dot."""
    if _EXTENSION.fullmatch(extension) is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    stored = secrets.token_hex(16) + extension
    if _STORED_NAME.fullmatch(stored) is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    return stored


def resolve_stored(files_dir: Path, stored_name: str) -> Path:
    """Map a stored name to a path that stays inside ``files_dir``.

    A symlink that points outside the directory is rejected. The returned
    path is not opened here.
    """
    if not isinstance(stored_name, str) or _STORED_NAME.fullmatch(stored_name) is None:
        raise ApiError(500, "internal_error", "服务器内部错误")
    root = Path(files_dir).resolve()
    path = (root / stored_name).resolve()
    if path.parent != root:
        raise ApiError(404, "not_found", "文件不存在")
    return path


def write_bytes(files_dir: Path, stored_name: str, payload: bytes) -> Path:
    """Write ``payload`` to a new file. The destination name must not exist."""
    path = resolve_stored(files_dir, stored_name)
    if path.exists():
        raise ApiError(500, "internal_error", "服务器内部错误")
    temporary = path.with_name(f".{stored_name}.partial")
    try:
        temporary.write_bytes(payload)
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise ApiError(500, "internal_error", "服务器内部错误") from None
    return path


def remove_bytes(files_dir: Path, stored_name: str) -> None:
    """Delete a stored file. A bad name deletes nothing."""
    try:
        path = resolve_stored(files_dir, stored_name)
    except ApiError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return
