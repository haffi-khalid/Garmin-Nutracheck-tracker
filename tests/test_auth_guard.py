"""Circuit breaker tests.

This is the code standing between a routine failed sync and a multi-day Garmin
account lockout, so its behaviour is pinned down explicitly rather than assumed.

Runs against in-memory SQLite: AuthState uses no Postgres-specific types, and the
logic under test is the state machine, not the dialect.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from garmin_console.db.models import AuthState, Base
from garmin_console.sources.auth_guard import (
    AuthGuard,
    is_auth_failure,
    is_rate_limit,
)
from garmin_console.sources.errors import CircuitOpen

COOLDOWN_HOURS = 6
NOW = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    AuthState.__table__.create(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def guard(session):
    return AuthGuard(session, COOLDOWN_HOURS)


class TestClosedByDefault:
    def test_fresh_install_is_not_blocked(self, guard):
        guard.check(now=NOW)  # must not raise

    def test_creates_its_row_on_demand(self, guard, session):
        guard.check(now=NOW)
        assert session.get(AuthState, 1) is not None


class TestOpensOnFailure:
    def test_failure_blocks_subsequent_checks(self, guard):
        guard.record_failure("429 from SSO", now=NOW)
        with pytest.raises(CircuitOpen):
            guard.check(now=NOW + timedelta(minutes=1))

    def test_cooldown_is_the_configured_length(self, guard):
        blocked_until = guard.record_failure("boom", now=NOW)
        assert blocked_until == NOW + timedelta(hours=COOLDOWN_HOURS)

    def test_still_blocked_just_before_expiry(self, guard):
        guard.record_failure("boom", now=NOW)
        with pytest.raises(CircuitOpen):
            guard.check(now=NOW + timedelta(hours=COOLDOWN_HOURS, seconds=-1))

    def test_reopens_after_expiry(self, guard):
        guard.record_failure("boom", now=NOW)
        guard.check(now=NOW + timedelta(hours=COOLDOWN_HOURS, seconds=1))

    def test_failures_accumulate(self, guard):
        guard.record_failure("one", now=NOW)
        guard.record_failure("two", now=NOW)
        assert guard.status()["consecutive_failures"] == 2

    def test_repeated_failures_extend_the_window(self, guard):
        """A second failure must not shorten the cool-down."""
        guard.record_failure("one", now=NOW)
        second = guard.record_failure("two", now=NOW + timedelta(hours=1))
        assert second == NOW + timedelta(hours=1 + COOLDOWN_HOURS)

    def test_reason_is_recorded_for_the_ui(self, guard):
        guard.record_failure("429 too many requests", now=NOW)
        assert "429" in guard.status()["last_failure_reason"]

    def test_long_reason_is_truncated_not_rejected(self, guard):
        guard.record_failure("x" * 5000, now=NOW)
        assert len(guard.status()["last_failure_reason"]) <= 500


class TestClosesOnSuccess:
    def test_success_clears_the_block(self, guard):
        guard.record_failure("boom", now=NOW)
        guard.record_success(now=NOW + timedelta(minutes=5))
        guard.check(now=NOW + timedelta(minutes=6))

    def test_success_resets_the_counter(self, guard):
        guard.record_failure("boom", now=NOW)
        guard.record_failure("boom", now=NOW)
        guard.record_success(now=NOW)
        assert guard.status()["consecutive_failures"] == 0

    def test_success_timestamp_recorded(self, guard):
        """Compared naive-to-naive because SQLite discards tzinfo on round-trip.

        Production uses Postgres TIMESTAMPTZ, which preserves it -- which is
        exactly why `check()` normalises a naive value to UTC rather than
        assuming one dialect's behaviour. See TestNaiveTimestampHandling.
        """
        guard.record_success(now=NOW)
        recorded = guard.status()["last_success_at"]
        assert recorded.replace(tzinfo=None) == NOW.replace(tzinfo=None)


class TestNaiveTimestampHandling:
    def test_naive_stored_value_is_treated_as_utc(self, guard, session):
        """SQLite drops tzinfo. A naive value must not crash the comparison, and
        must not silently read as 'not blocked'."""
        session.add(
            AuthState(
                id=1,
                consecutive_failures=1,
                blocked_until=datetime(2026, 8, 2, 18, 0),  # naive
            )
        )
        session.flush()
        with pytest.raises(CircuitOpen):
            guard.check(now=NOW)


class TestExceptionClassification:
    @pytest.mark.parametrize(
        "message",
        [
            "429 Client Error",
            "Too Many Requests",
            "rate limit exceeded",
        ],
    )
    def test_rate_limits_detected_by_text(self, message):
        assert is_rate_limit(Exception(message)) is True

    def test_response_status_code_detected(self):
        class Resp:
            status_code = 429

        exc = Exception("opaque")
        exc.response = Resp()
        assert is_rate_limit(exc) is True

    def test_ordinary_error_is_not_a_rate_limit(self):
        assert is_rate_limit(ValueError("something else")) is False

    @pytest.mark.parametrize(
        "message",
        [
            "401 Unauthorized",
            "Authentication failed",
            "Username and password are required",
            "login failed",
        ],
    )
    def test_auth_failures_detected(self, message):
        assert is_auth_failure(Exception(message)) is True

    def test_timeout_is_not_an_auth_failure(self):
        """Misclassifying a network blip as an auth failure would open the
        breaker for six hours over a transient problem."""
        assert is_auth_failure(TimeoutError("connection timed out")) is False
