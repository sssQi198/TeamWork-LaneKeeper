"""Daily token accounting in the shared ``usage_log`` table.

A group's ``daily_token_limit`` overrides ``settings.daily_token_limit`` when
it is not null. The day is the business timezone's calendar day, stored and
compared as UTC timestamps.

``read_budget`` and ``record_usage`` open ``common.db`` themselves and close
it on this thread. The overview and the admin usage list already hold the
request connection, so ``usage_totals``, ``usage_totals_by_group``, and
``list_usage_records`` use that connection and do not open another one.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from harness.config import Settings
from harness.db.common import open_common
from harness.db.connection import transaction
from harness.present import usage_out
from harness.timeutil import Clock, as_utc, format_utc, utc_timestamp

# Kinds this process writes. ``report`` is a weekly report, minutes, or progress.
USAGE_KINDS = frozenset({"reply", "summary", "report"})
_MODEL_NAME_MAX = 200
# Safety cap for the admin list. Totals below are computed without this cap.
_USAGE_LIST_LIMIT = 5000
_RECORD_COLUMNS = """
    id, group_id, kind, model, prompt_tokens, completion_tokens, created_at
"""
_TOTALS = """
    COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total,
    COALESCE(SUM(
        CASE
            WHEN created_at >= ? AND created_at < ?
            THEN prompt_tokens + completion_tokens
            ELSE 0
        END
    ), 0) AS today
"""


@dataclass(frozen=True)
class Budget:
    """Tokens already counted today, and the limit that applies to this group."""

    used: int
    limit: int

    @property
    def allowed(self) -> bool:
        """False once today's total has reached the limit. The next call waits."""
        return self.used < self.limit


def business_day_bounds(now: datetime, timezone_name: str) -> tuple[str, str]:
    """UTC strings ``[start, end)`` for the business-timezone day containing ``now``."""
    local = as_utc(now).astimezone(ZoneInfo(timezone_name))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return format_utc(start), format_utc(end)


def read_budget(
    data_dir: Path,
    group_id: str,
    settings: Settings,
    clock: Clock,
) -> Budget:
    """Sum this group's tokens for the current business day."""
    start, end = business_day_bounds(clock(), settings.timezone)
    conn = open_common(data_dir)
    try:
        return Budget(
            used=_used(conn, group_id, start, end),
            limit=_limit(conn, group_id, settings.daily_token_limit),
        )
    finally:
        conn.close()


def record_usage(
    data_dir: Path,
    clock: Clock,
    *,
    group_id: str,
    kind: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
) -> None:
    """Insert one row. ``kind`` is a reply, a summary, or a report."""
    if kind not in USAGE_KINDS:
        raise ValueError("unsupported usage kind")
    name = model.strip()[:_MODEL_NAME_MAX] if isinstance(model, str) else ""
    conn = open_common(data_dir)
    try:
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO usage_log (
                    group_id, kind, model, prompt_tokens, completion_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    group_id,
                    kind,
                    name or None,
                    _nonnegative(prompt_tokens),
                    _nonnegative(completion_tokens),
                    utc_timestamp(clock),
                ),
            )
    finally:
        conn.close()


def usage_totals(
    conn: sqlite3.Connection,
    *,
    group_id: str | None,
    day_start: str,
    day_end: str,
) -> tuple[int, int]:
    """Return ``(today_tokens, total_tokens)`` for one group, or for every group."""
    if group_id is None:
        row = conn.execute(
            f"""
            SELECT {_TOTALS}
            FROM usage_log
            """,
            (day_start, day_end),
        ).fetchone()
    else:
        row = conn.execute(
            f"""
            SELECT {_TOTALS}
            FROM usage_log
            WHERE group_id = ?
            """,
            (day_start, day_end, group_id),
        ).fetchone()
    return int(row["today"]), int(row["total"])


def usage_totals_by_group(
    conn: sqlite3.Connection,
    *,
    day_start: str,
    day_end: str,
) -> dict[str, tuple[int, int]]:
    """Map each group id that has usage to ``(today_tokens, total_tokens)``."""
    rows = conn.execute(
        f"""
        SELECT group_id, {_TOTALS}
        FROM usage_log
        GROUP BY group_id
        """,
        (day_start, day_end),
    ).fetchall()
    return {str(row["group_id"]): (int(row["today"]), int(row["total"])) for row in rows}


def list_usage_records(
    conn: sqlite3.Connection,
    *,
    group_id: str | None,
) -> list[dict]:
    """Newest records first, capped at ``_USAGE_LIST_LIMIT``. Totals ignore the cap."""
    if group_id is None:
        rows = conn.execute(
            f"""
            SELECT {_RECORD_COLUMNS}
            FROM usage_log
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (_USAGE_LIST_LIMIT,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {_RECORD_COLUMNS}
            FROM usage_log
            WHERE group_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (group_id, _USAGE_LIST_LIMIT),
        ).fetchall()
    return [usage_out(row) for row in rows]


def _limit(conn: sqlite3.Connection, group_id: str, default: int) -> int:
    row = conn.execute(
        "SELECT daily_token_limit FROM groups WHERE id = ?",
        (group_id,),
    ).fetchone()
    if row is None or row["daily_token_limit"] is None:
        return default
    value = int(row["daily_token_limit"])
    if value < 0:
        return default
    return value


def _used(conn: sqlite3.Connection, group_id: str, start: str, end: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total
        FROM usage_log
        WHERE group_id = ? AND created_at >= ? AND created_at < ?
        """,
        (group_id, start, end),
    ).fetchone()
    return int(row["total"])


def _nonnegative(value: int) -> int:
    number = int(value)
    if number < 0:
        return 0
    return number
