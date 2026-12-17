"""Turn GitHub JSON into the fields we store. Unknown items are skipped.

Issue payloads include pull requests. Those rows are ignored here because
pull requests are read from the pulls endpoint. Task references are detected
later from ``link_text``: the commit message, or the pull request title.
Issue titles are not a link source.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from harness.timeutil import format_utc, parse_api_datetime

_TASK_REF = re.compile(r"(?<![A-Za-z0-9_])T-([1-9][0-9]{0,17})(?!\d)")
_SHA = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")
_MAX_EVENTS = 100
_MAX_ID = 2**63 - 1
_LINK_SCAN = 8_000


class GithubParseError(Exception):
    """The body was not a JSON list. The message does not include the body."""

    def __init__(self) -> None:
        super().__init__("GitHub 响应无法解析")


@dataclass(frozen=True)
class ParsedEvent:
    """One commit, pull request, or issue. ``link_text`` is not stored."""

    kind: str
    external_id: str
    title: str
    url: str | None
    author: str | None
    occurred_at: str
    link_text: str


def header_value(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup. Empty values are treated as missing."""
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            text = str(value).strip()
            return text or None
    return None


def rate_limit(headers: Mapping[str, str]) -> tuple[int | None, int | None]:
    """Return ``(remaining, reset_epoch)`` from the GitHub rate-limit headers."""
    return _header_int(headers, "x-ratelimit-remaining"), _header_int(headers, "x-ratelimit-reset")


def task_refs(text: str) -> list[int]:
    """Task ids mentioned as ``T-<id>``, in order, without duplicates."""
    found: list[int] = []
    for match in _TASK_REF.finditer(text[:_LINK_SCAN]):
        number = int(match.group(1))
        if 1 <= number <= _MAX_ID and number not in found:
            found.append(number)
    return found


def parse_events(kind: str, body: bytes, fallback_time: str) -> list[ParsedEvent]:
    """Parse a 200 response. A JSON object or invalid JSON raises."""
    if kind not in {"commit", "pull", "issue"}:
        raise GithubParseError
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GithubParseError from exc
    if not isinstance(payload, list):
        raise GithubParseError
    events: list[ParsedEvent] = []
    for item in payload[:_MAX_EVENTS]:
        if not isinstance(item, dict):
            continue
        parsed = _one(kind, item, fallback_time)
        if parsed is not None:
            events.append(parsed)
    return events


def _one(kind: str, item: dict, fallback_time: str) -> ParsedEvent | None:
    if kind == "commit":
        return _commit(item, fallback_time)
    if "pull_request" in item and kind == "issue":
        return None
    number = item.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= _MAX_ID:
        return None
    title = item.get("title") if isinstance(item.get("title"), str) else ""
    user = item.get("user")
    author = None
    if isinstance(user, dict) and isinstance(user.get("login"), str):
        author = _author(user["login"])
    occurred = item.get("updated_at")
    if not isinstance(occurred, str):
        occurred = item.get("created_at")
    link = title if kind == "pull" else ""
    return ParsedEvent(
        kind=kind,
        external_id=str(number),
        title=_title(title),
        url=_html_url(item.get("html_url")),
        author=author,
        occurred_at=_time(occurred, fallback_time),
        link_text=link,
    )


def _commit(item: dict, fallback_time: str) -> ParsedEvent | None:
    sha = item.get("sha")
    if not isinstance(sha, str) or _SHA.fullmatch(sha) is None:
        return None
    commit = item.get("commit") if isinstance(item.get("commit"), dict) else {}
    message = commit.get("message") if isinstance(commit.get("message"), str) else ""
    author = None
    login = item.get("author")
    if isinstance(login, dict) and isinstance(login.get("login"), str):
        author = _author(login["login"])
    occurred = None
    commit_author = commit.get("author") if isinstance(commit.get("author"), dict) else {}
    if isinstance(commit_author.get("date"), str):
        occurred = commit_author["date"]
    if author is None and isinstance(commit_author.get("name"), str):
        author = _author(commit_author["name"])
    return ParsedEvent(
        kind="commit",
        external_id=sha.lower(),
        title=_title(message),
        url=_html_url(item.get("html_url")),
        author=author,
        occurred_at=_time(occurred, fallback_time),
        link_text=message,
    )


def _title(text: str) -> str:
    line = text.splitlines()[0] if text else ""
    flat = "".join(ch for ch in " ".join(line.split()) if ord(ch) >= 32).strip()
    if not flat:
        return "(无标题)"
    if len(flat) > 240:
        return flat[:239] + "…"
    return flat


def _author(text: str) -> str | None:
    flat = "".join(ch for ch in text.strip() if ord(ch) >= 32)
    if not flat:
        return None
    if len(flat) > 100:
        return flat[:100]
    return flat


def _html_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 500:
        return None
    parts = urlsplit(value)
    if parts.scheme != "https" or parts.hostname not in {"github.com", "www.github.com"}:
        return None
    if parts.username or parts.password:
        return None
    return value


def _time(value: object, fallback: str) -> str:
    if not isinstance(value, str):
        return fallback
    try:
        return format_utc(parse_api_datetime(value))
    except ValueError:
        return fallback


def _header_int(headers: Mapping[str, str], name: str) -> int | None:
    text = header_value(headers, name)
    if text is None or not text.isdigit():
        return None
    return int(text)
