"""Garmin Connect client wrapper.

Owns all Garmin I/O. Nothing above this module makes a network call.

The central rule: `sync` NEVER sends credentials. Only `login` may. This is not
tidiness -- garminconnect's documented behaviour on rejected cached tokens is to
discard them and perform a fresh credential login automatically, trying several
strategy and transport combinations in sequence. Against Garmin's per-account
SSO rate limit, an unattended job doing that is an account-lockout machine.

The guarantee is enforced structurally rather than by discipline: the sync path
constructs `Garmin()` with no email or password at all, so the library raises
"Username and password are required" before any SSO request is made. Verified.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date as date_type
from typing import Any

import structlog

from garmin_console.config import Settings
from garmin_console.sources.auth_guard import is_auth_failure, is_rate_limit
from garmin_console.sources.errors import (
    AuthRequired,
    NonInteractiveMFARequired,
    RateLimited,
)

log = structlog.get_logger(__name__)

# Overrides the library default of 3. On an auth failure those retries multiply
# into repeated SSO hits, which is exactly the wrong behaviour here.
RETRY_ATTEMPTS = 1


def _refuse_mfa() -> str:
    raise NonInteractiveMFARequired(
        "Garmin asked for an MFA code during a non-interactive sync. "
        "Run `docker compose run --rm ingest login` instead."
    )


class GarminSource:
    """Thin wrapper over garminconnect with the safety rails attached."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any | None = None

    # -- connection ---------------------------------------------------------

    def connect(self) -> None:
        """Connect using cached tokens ONLY.

        Constructed without credentials on purpose: if the tokens are missing or
        rejected, the library cannot fall through to a credential login, and we
        surface AuthRequired instead of touching Garmin's SSO endpoint.
        """
        from garminconnect import Garmin

        try:
            client = Garmin(retry_attempts=RETRY_ATTEMPTS, prompt_mfa=_refuse_mfa)
            client.login(self._settings.garmintokens)
        except Exception as exc:
            if is_rate_limit(exc):
                raise RateLimited(str(exc)) from exc
            raise AuthRequired(
                f"Could not authenticate from cached tokens ({type(exc).__name__}). "
                "Run `docker compose run --rm ingest login`."
            ) from exc

        self._client = client
        log.info("garmin.connected", tokenstore=self._settings.garmintokens)

    def login_interactive(
        self,
        email: str,
        password: str,
        mfa_prompt: Callable[[], str],
    ) -> None:
        """The ONLY code path permitted to send credentials.

        Makes exactly one attempt. It does not retry, because repeated failed
        logins are precisely what triggers multi-day account blocks.
        """
        from garminconnect import Garmin

        try:
            client = Garmin(
                email=email,
                password=password,
                prompt_mfa=mfa_prompt,
                retry_attempts=RETRY_ATTEMPTS,
            )
            # Passing the tokenstore makes the library persist tokens on success.
            client.login(self._settings.garmintokens)
        except Exception as exc:
            if is_rate_limit(exc):
                raise RateLimited(str(exc)) from exc
            raise AuthRequired(f"Login failed: {exc}") from exc

        self._client = client
        log.info("garmin.login_ok", tokenstore=self._settings.garmintokens)

    # -- calling ------------------------------------------------------------

    def _call(self, method: str, *args: Any) -> Any:
        """Invoke one endpoint, translating failures into our own exceptions.

        A 429 is never retried here. Backoff cannot help against an
        account-scoped block, and the caller trips the breaker instead.
        """
        if self._client is None:
            raise AuthRequired("Not connected. Call connect() first.")
        fn = getattr(self._client, method, None)
        if fn is None:
            raise SourceMethodMissing(method)

        try:
            result = fn(*args)
        except Exception as exc:
            if is_rate_limit(exc):
                raise RateLimited(f"{method}: {exc}") from exc
            if is_auth_failure(exc):
                raise AuthRequired(f"{method}: {exc}") from exc
            raise

        time.sleep(self._settings.garmin_request_delay_s)
        return result

    # -- endpoints ----------------------------------------------------------
    #
    # get_steps_data, get_floors, get_rhr_day and get_stress_data are
    # deliberately absent: get_stats already returns steps, distance, floors,
    # intensity minutes, heart rate and every stress field. Four fewer requests
    # per day is four fewer chances to hit a rate limit.
    #
    # get_max_metrics is absent because Phase 0 found it returns [] for this
    # account; VO2 max comes from get_training_status instead.

    def daily_stats(self, day: date_type) -> Any:
        return self._call("get_stats", day.isoformat())

    def sleep(self, day: date_type) -> Any:
        return self._call("get_sleep_data", day.isoformat())

    def hrv(self, day: date_type) -> Any:
        return self._call("get_hrv_data", day.isoformat())

    def training_status(self, day: date_type) -> Any:
        return self._call("get_training_status", day.isoformat())

    def training_readiness(self, day: date_type) -> Any:
        return self._call("get_training_readiness", day.isoformat())

    def body_battery(self, start: date_type, end: date_type) -> Any:
        return self._call("get_body_battery", start.isoformat(), end.isoformat())

    def weigh_ins(self, start: date_type, end: date_type) -> Any:
        return self._call("get_weigh_ins", start.isoformat(), end.isoformat())

    def activities(self, start: date_type, end: date_type) -> Any:
        return self._call(
            "get_activities_by_date", start.isoformat(), end.isoformat()
        )


class SourceMethodMissing(AttributeError):
    """The installed garminconnect version lacks a method we rely on.

    Surfaced explicitly rather than as a bare AttributeError, because library
    drift is a known risk and this should read as a version problem.
    """

    def __init__(self, method: str) -> None:
        super().__init__(
            f"garminconnect has no method {method!r}. "
            "The installed version may have changed its API surface."
        )
