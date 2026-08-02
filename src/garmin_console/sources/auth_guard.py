"""The auth circuit breaker.

This is the most important defensive code in the project, and it exists because
of one fact: Garmin's SSO rate limit is applied per-ACCOUNT, not per-IP. Blocks
have been observed lasting 48+ hours and they lock the user out of the Garmin
website and phone app too, not merely this application. Changing IP address or
user agent does not clear them.

The consequence is that the usual instinct -- retry on failure, with backoff --
is actively harmful here. Backoff does not help against an account-scoped block,
and each retry deepens it. So instead: on any auth failure or 429, record a
cool-down and then refuse to make *any* network call until it expires.

Deliberately conservative in both directions:
  * an unknown/unclear failure still opens the breaker (fail closed)
  * only an explicit success closes it
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from garmin_console.db.models import AuthState
from garmin_console.sources.errors import CircuitOpen

SINGLETON_ID = 1


class AuthGuard:
    """Reads and writes the single `auth_state` row."""

    def __init__(self, session: Session, cooldown_hours: int) -> None:
        self._session = session
        self._cooldown = timedelta(hours=cooldown_hours)

    def _row(self) -> AuthState:
        state = self._session.get(AuthState, SINGLETON_ID)
        if state is None:
            state = AuthState(id=SINGLETON_ID, consecutive_failures=0)
            self._session.add(state)
            self._session.flush()
        return state

    def check(self, now: datetime | None = None) -> None:
        """Raise CircuitOpen if we are still cooling down.

        Call this BEFORE constructing a client or touching the network. The
        whole value of the breaker is that a blocked run costs zero requests.
        """
        now = now or datetime.now(UTC)
        state = self._row()
        if state.blocked_until is None:
            return
        blocked_until = state.blocked_until
        if blocked_until.tzinfo is None:
            blocked_until = blocked_until.replace(tzinfo=UTC)
        if blocked_until > now:
            raise CircuitOpen(blocked_until, state.last_failure_reason)

    def record_failure(self, reason: str, now: datetime | None = None) -> datetime:
        """Open the breaker and return the time it will reopen."""
        now = now or datetime.now(UTC)
        state = self._row()
        state.consecutive_failures += 1
        state.blocked_until = now + self._cooldown
        state.last_failure_reason = reason[:500]
        self._session.flush()
        return state.blocked_until

    def record_success(self, now: datetime | None = None) -> None:
        """Close the breaker. Only an actual success does this."""
        now = now or datetime.now(UTC)
        state = self._row()
        state.consecutive_failures = 0
        state.blocked_until = None
        state.last_failure_reason = None
        state.last_success_at = now
        self._session.flush()

    def status(self) -> dict[str, object]:
        """For the UI banner."""
        state = self._row()
        return {
            "consecutive_failures": state.consecutive_failures,
            "blocked_until": state.blocked_until,
            "last_failure_reason": state.last_failure_reason,
            "last_success_at": state.last_success_at,
        }


def is_rate_limit(exc: BaseException) -> bool:
    """Detect a 429 across the shapes the library can present it in."""
    from garminconnect import GarminConnectTooManyRequestsError

    if isinstance(exc, GarminConnectTooManyRequestsError):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    if "429" in text or "too many requests" in text or "rate limit" in text:
        return True
    return getattr(getattr(exc, "response", None), "status_code", None) == 429


def is_auth_failure(exc: BaseException) -> bool:
    from garminconnect import GarminConnectAuthenticationError

    if isinstance(exc, GarminConnectAuthenticationError):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(
        marker in text
        for marker in ("401", "unauthorized", "authentication", "login failed",
                       "username and password are required")
    )
