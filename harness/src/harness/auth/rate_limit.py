"""In-memory login failure limiter keyed by username and client address.

The clock is injected so tests can expire a window without sleeping. This is
per process, which matches the single-process deployment.

Every check drops every expired key, not only the key being accessed. The
number of stored keys is capped. Once the cap is reached, a new key is not
inserted and that attempt is treated as blocked. Existing keys are never
removed to make room, so flooding fresh usernames cannot lift a lock that is
already recorded.
"""

import hashlib
import threading
from datetime import datetime, timedelta

from harness.timeutil import Clock

DEFAULT_MAX_FAILURES = 5
DEFAULT_WINDOW = timedelta(minutes=10)
DEFAULT_MAX_KEYS = 4096
_KEY_HASH_LEN = 256


class LoginRateLimiter:
    def __init__(
        self,
        clock: Clock,
        *,
        max_failures: int = DEFAULT_MAX_FAILURES,
        window: timedelta = DEFAULT_WINDOW,
        max_keys: int = DEFAULT_MAX_KEYS,
    ) -> None:
        self._clock = clock
        self._max_failures = max_failures
        self._window = window
        self._max_keys = max_keys
        self._failures: dict[tuple[str, str], list[datetime]] = {}
        self._lock = threading.Lock()

    def is_blocked(self, username: str, ip: str) -> bool:
        key = _key(username, ip)
        with self._lock:
            now = self._clock()
            self._sweep(now)
            events = self._failures.get(key)
            if events is not None:
                return len(events) >= self._max_failures
            return len(self._failures) >= self._max_keys

    def record_failure(self, username: str, ip: str) -> None:
        key = _key(username, ip)
        with self._lock:
            now = self._clock()
            self._sweep(now)
            events = self._failures.get(key)
            if events is None:
                if len(self._failures) >= self._max_keys:
                    return
                events = []
                self._failures[key] = events
            events.append(now)

    def clear(self, username: str, ip: str) -> None:
        key = _key(username, ip)
        with self._lock:
            self._sweep(self._clock())
            self._failures.pop(key, None)

    def _sweep(self, now: datetime) -> None:
        cutoff = now - self._window
        stale: list[tuple[str, str]] = []
        for key, events in self._failures.items():
            kept = [moment for moment in events if moment > cutoff]
            if kept:
                self._failures[key] = kept
            else:
                stale.append(key)
        for key in stale:
            del self._failures[key]


def _key(username: str, ip: str) -> tuple[str, str]:
    return _bounded(username.casefold().strip()), _bounded(ip.strip() or "unknown")


def _bounded(value: str) -> str:
    if len(value) <= _KEY_HASH_LEN:
        return value
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
