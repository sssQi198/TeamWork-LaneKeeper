"""Group file HTTP API.

Members can upload, list, download, and delete. Staff and other students are
rejected by ``require_group(FILES, ...)`` before any file is touched.
Upload classification, text extraction, and the database write run together
in a worker thread. The request connection is not handed to that thread.
"""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Request, UploadFile
from fastapi.responses import FileResponse

from harness.api.deps import GroupAccess, get_clock, get_common_db, get_settings, require_group
from harness.auth.permissions import FILES, Action
from harness.config import Settings
from harness.db.group import GroupNotFound, open_group_db
from harness.errors import ApiError
from harness.files.content import size_message
from harness.realtime import publish
from harness.services import files as file_service
from harness.timeutil import Clock

router = APIRouter(prefix="/api", tags=["files"])

_READ_CHUNK = 1024 * 1024


@router.get("/groups/{gid}/files", summary="读取小组文件列表")
def list_group_files(
    access: Annotated[GroupAccess, Depends(require_group(FILES, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        return file_service.list_files(group_db)


@router.post("/groups/{gid}/files", summary="上传小组文件", status_code=201)
async def upload_group_file(
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(FILES, Action.WRITE))],
    settings: Annotated[Settings, Depends(get_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    file: UploadFile,
) -> dict:
    payload = await _read_limited(file, settings.file_max_bytes)
    try:
        saved = await asyncio.to_thread(
            file_service.save_upload,
            settings.data_dir,
            clock,
            group_id=access.group_id,
            uploader_id=access.user.id,
            uploader_name=access.user.display_name,
            filename=file.filename or "",
            payload=payload,
            max_bytes=settings.file_max_bytes,
            max_chars=settings.file_text_max_chars,
        )
    except GroupNotFound:
        raise ApiError(404, "not_found", "小组不存在") from None
    publish(request.app.state.hub, access.group_id, "message.created", saved.message)
    publish(request.app.state.hub, access.group_id, "file.uploaded", saved.file)
    return saved.file


@router.get("/groups/{gid}/files/{file_id}", summary="下载小组文件")
def download_group_file(
    file_id: int,
    access: Annotated[GroupAccess, Depends(require_group(FILES, Action.READ))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> FileResponse:
    with _group_db(settings, conn, access.group_id) as group_db:
        download = file_service.open_download(
            group_db,
            conn,
            settings.data_dir,
            group_id=access.group_id,
            file_id=file_id,
        )
    return FileResponse(
        download.path,
        media_type=download.media_type,
        filename=download.filename,
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/groups/{gid}/files/{file_id}", summary="删除小组文件")
def delete_group_file(
    file_id: int,
    request: Request,
    access: Annotated[GroupAccess, Depends(require_group(FILES, Action.WRITE))],
    conn: Annotated[sqlite3.Connection, Depends(get_common_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    with _group_db(settings, conn, access.group_id) as group_db:
        removed = file_service.delete_file(
            group_db,
            conn,
            settings.data_dir,
            group_id=access.group_id,
            file_id=file_id,
        )
    publish(request.app.state.hub, access.group_id, "file.deleted", removed)
    return removed


async def _read_limited(upload: UploadFile, max_bytes: int) -> bytes:
    """Copy at most ``max_bytes`` + 1 bytes. Parsing happens later, in a thread."""
    chunks: list[bytes] = []
    total = 0
    while True:
        block = await upload.read(_READ_CHUNK)
        if not block:
            break
        total += len(block)
        if total > max_bytes:
            raise ApiError(422, "file_too_large", size_message(max_bytes))
        chunks.append(block)
    return b"".join(chunks)


@contextmanager
def _group_db(
    settings: Settings,
    common: sqlite3.Connection,
    group_id: str,
) -> Iterator[sqlite3.Connection]:
    """Open this group's database and close it before the response is sent."""
    try:
        group_db = open_group_db(settings.data_dir, common, group_id)
    except GroupNotFound:
        raise ApiError(404, "not_found", "小组不存在") from None
    try:
        yield group_db
    finally:
        group_db.close()
