"""Download names. Upload names are checked in ``harness.validate``.

A download name is the original name with the path and control characters
removed. It is never used to build a filesystem path.
"""

import unicodedata

from harness.validate import FILENAME_MAX

_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_FALLBACK = "download"


def attachment_filename(original_name: str) -> str:
    """Return a single path segment safe to put in ``Content-Disposition``."""
    if not isinstance(original_name, str) or not original_name:
        return _FALLBACK
    leaf = original_name.replace("\\", "/").split("/")[-1]
    kept: list[str] = []
    for char in leaf:
        if char in _BIDI or char in {'"', ";"} or unicodedata.category(char) == "Cc":
            continue
        kept.append(char)
    name = "".join(kept).strip().strip(".")
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        return _FALLBACK
    if len(name) > FILENAME_MAX:
        return name[:FILENAME_MAX]
    return name
