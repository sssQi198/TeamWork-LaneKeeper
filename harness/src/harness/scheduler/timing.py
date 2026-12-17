"""Clock math for reminders, quiet hours, and weekly reports.

Times are compared in UTC. Quiet hours, the weekly slot, and the business
week are interpreted in ``HARNESS_TIMEZONE``. Nothing here sleeps or opens a
database. The numbers that the plan left open are named constants below.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from harness.timeutil import as_utc

# Follow-ups are due+1 day, due+2 days, and due+3 days, measured from the due
# instant. Quiet hours can delay the send, and a later stage then wins.
REMINDER_STAGES: tuple[tuple[str, timedelta], ...] = (
    ("before_24h", timedelta(hours=-24)),
    ("before_2h", timedelta(hours=-2)),
    ("overdue", timedelta(0)),
    ("overdue_1", timedelta(days=1)),
    ("overdue_2", timedelta(days=2)),
    ("overdue_3", timedelta(days=3)),
)

# Most recent scheduled slots to catch up. One extra candidate week is walked
# so the current week, when its slot is still in the future, does not consume
# a place in this count.
WEEKLY_CATCHUP_WEEKS = 8


@dataclass(frozen=True)
class WeekWindow:
    """One weekly report: the business week, and when its slot was due."""

    period_start: datetime
    period_end: datetime
    slot: datetime


def parse_hhmm(value: str) -> tuple[int, int]:
    hour_text, minute_text = value.split(":", 1)
    return int(hour_text), int(minute_text)


def minutes_of(value: str) -> int:
    hour, minute = parse_hhmm(value)
    return hour * 60 + minute


def in_quiet_hours(now: datetime, timezone_name: str, start: str, end: str) -> bool:
    """True from ``start`` inclusive to ``end`` exclusive, in the business zone.

    A window that crosses midnight (the default, 23:00 to 08:00) is quiet late
    at night and early in the morning. Equal endpoints disable the window.
    """
    local = as_utc(now).astimezone(ZoneInfo(timezone_name))
    current = local.hour * 60 + local.minute
    start_m = minutes_of(start)
    end_m = minutes_of(end)
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= current < end_m
    return current >= start_m or current < end_m


def stagger_offset(group_id: str, span: int) -> int:
    """Stable minute offset in ``[0, span)``. A span of 1 means no stagger."""
    if span <= 1:
        return 0
    digest = hashlib.sha256(group_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % span


def due_reminder_kind(due: datetime, now: datetime, sent_kinds: set[str]) -> str | None:
    """The single latest stage that is due and has not been sent for this due time.

    Earlier stages that were missed are not returned. Once the latest stage
    has been sent, nothing is due until a later stage opens.
    """
    current = as_utc(now)
    due_utc = as_utc(due)
    latest: str | None = None
    for kind, offset in REMINDER_STAGES:
        if due_utc + offset <= current:
            latest = kind
    if latest is None or latest in sent_kinds:
        return None
    return latest


def due_weeks(
    now: datetime,
    created_at: datetime,
    timezone_name: str,
    weekday: int,
    weekly_time: str,
    stagger_minutes: int,
    *,
    lookback: int = WEEKLY_CATCHUP_WEEKS,
) -> list[WeekWindow]:
    """Weekly slots that have passed since the group was created, oldest first.

    ``stagger_minutes`` is this group's offset from ``weekly_time``, not the
    width of the stagger window. The covered period is the business week
    (Monday 00:00 through the next Monday 00:00) that contains the scheduled
    weekday. A slot before ``created_at`` is skipped. At most ``lookback``
    slots are returned.
    """
    if lookback < 1:
        return []
    zone = ZoneInfo(timezone_name)
    local_now = as_utc(now).astimezone(zone)
    created = as_utc(created_at)
    hour, minute = parse_hhmm(weekly_time)
    monday = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = monday - timedelta(days=local_now.weekday())
    found: list[WeekWindow] = []
    index = 0
    while len(found) < lookback and index <= lookback:
        start_local = monday - timedelta(weeks=index)
        slot_local = start_local + timedelta(days=weekday, hours=hour, minutes=minute)
        slot_local = slot_local + timedelta(minutes=stagger_minutes)
        slot = slot_local.astimezone(UTC)
        index += 1
        if slot > as_utc(now) or slot < created:
            continue
        end_local = start_local + timedelta(days=7)
        found.append(
            WeekWindow(
                period_start=start_local.astimezone(UTC),
                period_end=end_local.astimezone(UTC),
                slot=slot,
            )
        )
    found.reverse()
    return found
