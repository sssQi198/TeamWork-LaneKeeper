"""Scrypt hashes and the login limiter. Neither test waits on a wall clock."""

from datetime import UTC, datetime, timedelta

from harness.auth.passwords import hash_password, verify_password
from harness.auth.rate_limit import LoginRateLimiter


class MutableClock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.moment

    def advance(self, **kwargs: float) -> None:
        self.moment += timedelta(**kwargs)


def test_hash_round_trip_and_constant_time_mismatch() -> None:
    stored = hash_password("correct-horse")
    assert stored.startswith("scrypt$")
    assert "correct-horse" not in stored
    assert verify_password("correct-horse", stored)
    assert not verify_password("wrong-horse", stored)
    assert not verify_password("correct-horse", "scrypt$1$1$1$aa$bb")
    assert not verify_password("correct-horse", "not-a-hash")


def test_rate_limiter_is_keyed_by_username_and_address() -> None:
    clock = MutableClock()
    limiter = LoginRateLimiter(clock.now, max_failures=2, window=timedelta(minutes=10))
    limiter.record_failure("Alice", "1.1.1.1")
    assert not limiter.is_blocked("alice", "1.1.1.1")
    limiter.record_failure("alice", "1.1.1.1")
    assert limiter.is_blocked("ALICE", "1.1.1.1")
    assert not limiter.is_blocked("alice", "2.2.2.2")
    assert not limiter.is_blocked("bob", "1.1.1.1")
    limiter.clear("alice", "1.1.1.1")
    assert not limiter.is_blocked("alice", "1.1.1.1")
    limiter.record_failure("alice", "1.1.1.1")
    limiter.record_failure("alice", "1.1.1.1")
    clock.advance(minutes=10)
    assert not limiter.is_blocked("alice", "1.1.1.1")


def test_expired_keys_are_swept_and_the_table_cannot_grow_without_bound() -> None:
    clock = MutableClock()
    limiter = LoginRateLimiter(
        clock.now,
        max_failures=1,
        max_keys=3,
        window=timedelta(minutes=10),
    )
    limiter.record_failure("alice", "1.1.1.1")
    limiter.record_failure("bob", "2.2.2.2")
    limiter.record_failure("cara", "3.3.3.3")
    for index in range(50_000):
        limiter.record_failure(f"user{index}", "9.9.9.9")
    assert len(limiter._failures) == 3
    assert limiter.is_blocked("alice", "1.1.1.1")
    assert limiter.is_blocked("fresh", "8.8.8.8")
    clock.advance(hours=24)
    assert not limiter.is_blocked("alice", "1.1.1.1")
    assert limiter._failures == {}
    limiter.record_failure("fresh", "8.8.8.8")
    assert limiter.is_blocked("fresh", "8.8.8.8")
