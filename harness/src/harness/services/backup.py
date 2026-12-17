"""SQLite backups of the shared database and each group database.

Copies of ``common.db`` and ``group.db`` go through ``Connection.backup``.
The live database file is never copied with ``shutil``, because a WAL write
may not be in that file yet. Uploaded files are ordinary bytes and are copied
from each group's ``files`` directory. Dotfiles (incomplete uploads) and
symlinks are skipped so a link cannot pull in a path outside the group.

The operator backup writes ``common.db`` plus ``groups/<id>/group.db`` and
``groups/<id>/files/``. That ``common.db`` is a restorable database, so it
still contains password hashes and session hashes. The command does not print
them. The admin export zip is different: it contains only that group's
``group.db`` snapshot and ``files/`` entries, never ``common.db``.
"""

import logging
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from harness.db.common import open_common
from harness.db.group import FILES_DIR_NAME, GroupNotFound, group_dir, open_group_db
from harness.errors import ApiError, DatabaseError
from harness.services.groups import find_group

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackupResult:
    """Where a site backup landed, and how many group databases were included."""

    target: Path
    groups: int


def backup_site(data_dir: Path, target: Path) -> BackupResult:
    """Back up every live database into an empty directory that is not ``data_dir``.

    If writing fails, the target is put back the way it was: a directory this
    function created is removed, and a directory that was already empty is
    emptied again.
    """
    path, created = prepare_backup_dir(target, data_dir)
    try:
        count = _write_backup(Path(data_dir), path)
    except Exception:
        _rollback_target(path, created)
        raise
    return BackupResult(target=path, groups=count)


def export_group_zip(
    data_dir: Path,
    common: sqlite3.Connection,
    group_id: str,
) -> tuple[Path, Path]:
    """Write one group's zip and return ``(zip_path, temp_dir)``.

    The caller deletes ``temp_dir`` after the response has been sent. On
    failure the temporary directory is removed here. ``group_id`` is resolved
    through the common database before any path is built.
    """
    row = find_group(common, group_id)
    if row is None:
        raise ApiError(404, "not_found", "小组不存在")
    stored_id = str(row["id"])
    try:
        directory = group_dir(data_dir, common, stored_id)
    except GroupNotFound as exc:
        raise ApiError(404, "not_found", "小组不存在") from exc
    group_db = open_group_db(data_dir, common, stored_id)
    temp_dir: Path | None = None
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="harness-export-"))
        snapshot = temp_dir / "group.db"
        backup_sqlite(group_db, snapshot)
        _clear_exported_github_token(snapshot)
        zip_path = temp_dir / f"{stored_id}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, "group.db")
            for source in iter_group_files(directory / FILES_DIR_NAME):
                archive.write(source, f"files/{source.name}")
        snapshot.unlink(missing_ok=True)
        return zip_path, temp_dir
    except Exception:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        group_db.close()


def backup_sqlite(source: sqlite3.Connection, destination: Path) -> None:
    """Write a consistent snapshot of ``source`` to ``destination``.

    A crash mid-copy leaves no destination file. The source connection stays
    open and is not checkpointed by this function.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".partial")
    partial.unlink(missing_ok=True)
    dest = sqlite3.connect(partial)
    try:
        try:
            source.backup(dest)
        except sqlite3.Error as exc:
            raise DatabaseError("数据库备份失败") from exc
        check = dest.execute("PRAGMA integrity_check").fetchone()
        if check is None or str(check[0]) != "ok":
            raise DatabaseError("数据库备份未通过完整性检查")
    except Exception:
        dest.close()
        partial.unlink(missing_ok=True)
        raise
    dest.close()
    partial.replace(destination)


def _clear_exported_github_token(snapshot: Path) -> None:
    """Remove the group GitHub token from an HTTP export.

    The zip is an API response, so the plaintext must not remain in the file,
    including free pages left by an update. The live database is not changed.
    An operator backup keeps the token so a restore can keep polling.
    """
    conn = sqlite3.connect(snapshot, isolation_level=None)
    try:
        row = conn.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'github_config'
            """
        ).fetchone()
        if row is None:
            return
        conn.execute("UPDATE github_config SET token = NULL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        Path(str(snapshot) + suffix).unlink(missing_ok=True)


def prepare_backup_dir(target: Path, data_dir: Path) -> tuple[Path, bool]:
    """Return ``(resolved_dir, created)``. Refuse to write inside the data dir."""
    text = str(target).strip()
    if not text:
        raise ApiError(422, "backup_target_invalid", "请提供目标目录")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    data = Path(data_dir).resolve()
    if path == data or data in path.parents:
        raise ApiError(422, "backup_target_invalid", "不能把备份写进数据目录")
    if path.exists():
        if not path.is_dir():
            raise ApiError(422, "backup_target_invalid", "目标路径已存在但不是目录")
        if any(path.iterdir()):
            raise ApiError(422, "backup_target_not_empty", "目标目录不是空的，已取消备份")
        return path, False
    if not path.parent.is_dir():
        raise ApiError(422, "backup_target_invalid", "目标目录的上级不存在")
    path.mkdir()
    return path, True


def iter_group_files(files_dir: Path) -> list[Path]:
    """Regular files directly inside ``files_dir``, in name order.

    Symlinks and names that start with ``.`` are omitted. A resolved path
    whose parent is not ``files_dir`` is omitted too.
    """
    if not files_dir.is_dir():
        return []
    root = files_dir.resolve()
    chosen: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.is_symlink() or not entry.is_file():
            continue
        if not _safe_file_name(entry.name):
            continue
        resolved = entry.resolve()
        if resolved.parent != root:
            continue
        chosen.append(resolved)
    return chosen


def copy_group_files(source_dir: Path, dest_dir: Path) -> None:
    """Copy the group's uploaded files. Creates ``dest_dir`` when the source exists."""
    if not source_dir.is_dir():
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()
    for source in iter_group_files(source_dir):
        target = dest_root / source.name
        if target.parent != dest_root:
            continue
        shutil.copyfile(source, target)


def _write_backup(data_dir: Path, target: Path) -> int:
    common = open_common(data_dir)
    try:
        backup_sqlite(common, target / "common.db")
        rows = common.execute(
            "SELECT id FROM groups ORDER BY created_at, id"
        ).fetchall()
        count = 0
        for row in rows:
            stored_id = str(row["id"])
            group_db = open_group_db(data_dir, common, stored_id)
            try:
                directory = group_dir(data_dir, common, stored_id)
                dest = target / "groups" / stored_id
                backup_sqlite(group_db, dest / "group.db")
                copy_group_files(directory / FILES_DIR_NAME, dest / FILES_DIR_NAME)
            finally:
                group_db.close()
            count += 1
        return count
    finally:
        common.close()


def _rollback_target(path: Path, created: bool) -> None:
    try:
        if created:
            shutil.rmtree(path, ignore_errors=True)
            return
        for child in list(path.iterdir()):
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    except OSError:
        logger.exception("failed to clean an incomplete backup directory")


def _safe_file_name(name: str) -> bool:
    if not name or name.startswith("."):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return all(ord(char) >= 32 for char in name)
