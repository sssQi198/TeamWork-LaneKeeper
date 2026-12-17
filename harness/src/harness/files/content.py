"""Extension whitelist, file-header checks, and text extraction.

PDF text comes from ``pypdf``. Word text comes from ``python-docx``.
Markdown and plain text must be UTF-8. A file whose bytes do not match its
extension is rejected before anything is written.
"""

import unicodedata
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath

from docx import Document
from pypdf import PdfReader

from harness.errors import ApiError
from harness.validate import check_upload_filename

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN_MIME = "text/markdown"
TEXT_MIME = "text/plain"

_EXTENSIONS = {
    ".pdf": ("pdf", PDF_MIME),
    ".docx": ("docx", DOCX_MIME),
    ".md": ("text", MARKDOWN_MIME),
    ".markdown": ("text", MARKDOWN_MIME),
    ".txt": ("text", TEXT_MIME),
}
_UNSUPPORTED = "只支持 PDF、Word、Markdown 和纯文本（.pdf、.docx、.md、.markdown、.txt）"
_MISMATCH = "文件内容和扩展名不一致"
_TEXT_CONTROLS = frozenset("\n\r\t")


@dataclass(frozen=True)
class ClassifiedUpload:
    """A file that passed the name and header checks."""

    original_name: str
    extension: str
    mime: str
    kind: str
    decoded_text: str | None


def size_message(max_bytes: int) -> str:
    if max_bytes % (1024 * 1024) == 0:
        return f"文件超过大小上限（{max_bytes // (1024 * 1024)}MB）"
    return f"文件超过大小上限（{max_bytes} 字节）"


def ensure_size(payload: bytes, max_bytes: int) -> None:
    if len(payload) > max_bytes:
        raise ApiError(422, "file_too_large", size_message(max_bytes))


def classify(filename: str, payload: bytes, *, max_bytes: int) -> ClassifiedUpload:
    """Check the display name, the extension, and the matching file header."""
    original_name = check_upload_filename(filename)
    extension, kind, mime = _extension(original_name)
    decoded: str | None = None
    if kind == "pdf":
        if not payload.startswith(b"%PDF"):
            raise ApiError(422, "file_type_mismatch", _MISMATCH)
    elif kind == "docx":
        if not _is_docx(payload, max_bytes):
            raise ApiError(422, "file_type_mismatch", _MISMATCH)
    else:
        if payload.startswith(b"%PDF") or _looks_like_zip(payload):
            raise ApiError(422, "file_type_mismatch", _MISMATCH)
        decoded = _decode_text(payload)
    return ClassifiedUpload(
        original_name=original_name,
        extension=extension,
        mime=mime,
        kind=kind,
        decoded_text=decoded,
    )


def extract_text(classified: ClassifiedUpload, payload: bytes, max_chars: int) -> tuple[str, str]:
    """Return ``(text_status, stored_text)``. Parser errors become ``failed``.

    ``stored_text`` is empty when the status is ``no_text`` or ``failed``.
    A longer document is cut to ``max_chars`` and marked ``truncated``.
    """
    try:
        if classified.kind == "text":
            raw = classified.decoded_text or ""
        elif classified.kind == "pdf":
            raw = _pdf_text(payload)
        elif classified.kind == "docx":
            raw = _docx_text(payload)
        else:
            return "failed", ""
    except Exception:
        return "failed", ""
    text = raw.replace("\x00", "").strip()
    if not text:
        return "no_text", ""
    if len(text) > max_chars:
        return "truncated", text[:max_chars]
    return "ok", text


def download_media_type(mime: str) -> str:
    if mime in {TEXT_MIME, MARKDOWN_MIME}:
        return f"{mime}; charset=utf-8"
    return mime


def _extension(name: str) -> tuple[str, str, str]:
    dot = name.rfind(".")
    if dot <= 0:
        raise ApiError(422, "unsupported_file_type", _UNSUPPORTED)
    extension = name[dot:].lower()
    found = _EXTENSIONS.get(extension)
    if found is None:
        raise ApiError(422, "unsupported_file_type", _UNSUPPORTED)
    stem = name[:dot]
    if not any(not char.isspace() and char != "." for char in stem):
        raise ApiError(422, "invalid_filename", "文件名不正确")
    kind, mime = found
    return extension, kind, mime


def _decode_text(payload: bytes) -> str:
    if b"\x00" in payload:
        raise ApiError(422, "file_type_mismatch", _MISMATCH)
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ApiError(422, "file_type_mismatch", _MISMATCH) from None
    for char in text:
        if unicodedata.category(char) == "Cc" and char not in _TEXT_CONTROLS:
            raise ApiError(422, "file_type_mismatch", _MISMATCH)
    return text


def _looks_like_zip(payload: bytes) -> bool:
    return payload.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))


def _is_docx(payload: bytes, max_bytes: int) -> bool:
    if not _looks_like_zip(payload):
        return False
    uncompressed_limit = min(64 * 1024 * 1024, max(max_bytes * 8, max_bytes))
    try:
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names:
                return False
            total = 0
            for info in archive.infolist():
                if not _zip_name_ok(info.filename):
                    return False
                total += info.file_size
                if total > uncompressed_limit:
                    raise ApiError(422, "file_too_large", size_message(max_bytes))
            return True
    except ApiError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError):
        return False


def _zip_name_ok(name: str) -> bool:
    if not name or name.startswith(("/", "\\")) or "\\" in name:
        return False
    return ".." not in PurePosixPath(name).parts


def _pdf_text(payload: bytes) -> str:
    reader = PdfReader(BytesIO(payload), strict=False)
    if reader.is_encrypted:
        reader.decrypt("")
    parts: list[str] = []
    for page in reader.pages:
        extracted = page.extract_text()
        if extracted:
            parts.append(extracted)
    return "\n".join(parts)


def _docx_text(payload: bytes) -> str:
    document = Document(BytesIO(payload))
    parts: list[str] = []
    for paragraph in document.paragraphs:
        if paragraph.text:
            parts.append(paragraph.text)
    for table in document.tables:
        for row in table.rows:
            seen: set[int] = set()
            for cell in row.cells:
                if id(cell) in seen:
                    continue
                seen.add(id(cell))
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts)
