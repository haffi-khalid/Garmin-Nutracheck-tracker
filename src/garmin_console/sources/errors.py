"""Source-layer exceptions."""

from __future__ import annotations

from datetime import datetime


class SourceError(Exception):
    """Base for anything the sources layer raises."""


class AuthRequired(SourceError):
    """Cached tokens are missing or rejected and a human must run `login`.

    Raised INSTEAD of silently attempting a credential login. garminconnect's
    default behaviour is to discard rejected tokens and re-authenticate with
    credentials, trying several strategies in sequence; in a non-interactive
    container that either blocks on stdin or hammers Garmin's SSO endpoint.
    """


class NonInteractiveMFARequired(AuthRequired):
    """MFA was requested during a non-interactive run.

    This is wired in as the `prompt_mfa` callback for `sync`, so a credential
    login cannot complete by accident even if one is somehow attempted.
    """


class RateLimited(SourceError):
    """Garmin returned 429.

    Worth stating plainly: Garmin's SSO rate limit is per-ACCOUNT, not per-IP.
    Retrying, changing IP, or changing user agent does not help, and observed
    blocks have lasted 48 hours or more -- affecting the Garmin website and
    phone app, not just this application.
    """


class CircuitOpen(SourceError):
    """The breaker is open; we refuse to make any network call at all."""

    def __init__(self, blocked_until: datetime, reason: str | None = None) -> None:
        self.blocked_until = blocked_until
        self.reason = reason
        super().__init__(
            f"Auth circuit breaker open until {blocked_until:%Y-%m-%d %H:%M:%S %Z}"
            + (f" (last failure: {reason})" if reason else "")
        )
