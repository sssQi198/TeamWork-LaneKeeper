"""UTC timestamps shared by every milestone.

Stored and returned values use ISO 8601 with a Z suffix and no fractional
seconds, for example ``2026-12-02T09:45:00Z``. Client-supplied timestamps must
include a timezone offset; naive values are rejected.
"""

from collections.abc import Callable
from datetime import UTC, datetime

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC)


def format_utc(value: datetime) -> str:
    """Format an aware datetime as ``YYYY-MM-DDTHH:MM:SSZ``."""
    moment = as_utc(value).replace(microsecond=0)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_timestamp(clock: Clock) -> str:
    return format_utc(clock())


def parse_api_datetime(value: str) -> datetime:
    """Parse a client timestamp. Naive datetimes raise ``ValueError``."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    text = value.strip()
    if not text:
        raise ValueError("timestamp must include a timezone offset")
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("invalid timestamp") from exc
    return as_utc(parsed)


def is_expired(expires_at: str, now: datetime) -> bool:
    """Return whether a stored UTC timestamp is due at ``now`` (inclusive)."""
    try:
        expires = parse_api_datetime(expires_at)
    except ValueError:
        return True
    current = as_utc(now).replace(microsecond=0)
    return expires <= current
