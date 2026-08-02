"""Ingest CLI.

    python -m garmin_console.ingest login          # interactive, ONCE
    python -m garmin_console.ingest sync [--days N] [--drain]
    python -m garmin_console.ingest backfill --from 2026-01-01
    python -m garmin_console.ingest status

The split between `login` and `sync` is a safety boundary, not tidiness. `login`
is the only code path permitted to send credentials; `sync` constructs its client
with no credentials at all, so it cannot re-authenticate even accidentally.

Exit codes are meaningful, because a CronJob acts on them:
    0  success (or partial -- some endpoints failed, data still landed)
    1  unexpected error
    2  auth required; a human must run `login`
    3  rate limited; the circuit breaker is open
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from getpass import getpass

import structlog

from garmin_console.config import get_settings
from garmin_console.db.session import session_scope
from garmin_console.ingest.runner import Runner, today_local
from garmin_console.logging_config import configure_logging
from garmin_console.sources.auth_guard import AuthGuard
from garmin_console.sources.errors import AuthRequired, RateLimited
from garmin_console.sources.garmin import GarminSource

log = structlog.get_logger(__name__)


def cmd_login() -> int:
    settings = get_settings()

    email = settings.garmin_email or input("Garmin email: ").strip()
    password = settings.garmin_password or getpass("Garmin password: ")
    if not email or not password:
        print("Email and password are required.", file=sys.stderr)
        return 2

    print(
        "\nOne login attempt will be made. It will NOT be retried on failure:\n"
        "repeated failed logins are what trigger multi-day Garmin account\n"
        "blocks, which also lock you out of the website and phone app.\n"
    )

    def prompt_mfa() -> str:
        return input("MFA code: ").strip()

    source = GarminSource(settings)
    with session_scope() as session:
        guard = AuthGuard(session, settings.auth_cooldown_hours)
        try:
            source.login_interactive(email, password, prompt_mfa)
        except RateLimited as exc:
            guard.record_failure(f"login rate limited: {exc}")
            print(
                f"\nRate limited: {exc}\n"
                "Your account may be temporarily blocked. WAIT AT LEAST 6 HOURS.\n"
                "Do not re-run. Retrying makes the block longer.",
                file=sys.stderr,
            )
            return 3
        except AuthRequired as exc:
            guard.record_failure(f"login failed: {exc}")
            print(f"\nLogin failed: {exc}\nNot retrying.", file=sys.stderr)
            return 2

        # A successful login clears any cool-down from earlier failures.
        guard.record_success()

    print(f"\nLogin OK. Tokens cached to {settings.garmintokens}")
    print("That token store is a credential: the refresh token grants account")
    print("access without MFA. It lives on a Docker volume, not in the repo.")
    return 0


def cmd_sync(days: int | None, drain: bool) -> int:
    settings = get_settings()
    window = days or settings.cron_window_days
    with session_scope() as session:
        runner = Runner(session, settings)
        if drain:
            handled = runner.drain_requests()
            if handled:
                log.info("ingest.drained", runs=handled)
        result = runner.sync(window)

    print(
        f"run={result.run_id} status={result.status.value} rows={result.rows}"
        + (f" -- {result.message}" if result.message else "")
    )
    return result.exit_code


def cmd_backfill(from_date: str) -> int:
    settings = get_settings()
    try:
        start = date.fromisoformat(from_date)
    except ValueError:
        print(f"Invalid date {from_date!r}; expected YYYY-MM-DD.", file=sys.stderr)
        return 1

    days = (today_local(settings) - start).days + 1
    if days < 1:
        print("Start date is in the future.", file=sys.stderr)
        return 1

    print(
        f"Backfilling {days} days from {start}.\n"
        f"That is roughly {days * 5 + 3} sequential requests at "
        f"{settings.garmin_request_delay_s}s apart "
        f"(~{(days * 5 + 3) * settings.garmin_request_delay_s / 60:.0f} minutes)."
    )
    with session_scope() as session:
        result = Runner(session, settings).sync(days)
    print(f"run={result.run_id} status={result.status.value} rows={result.rows}")
    return result.exit_code


def cmd_status() -> int:
    """Report the breaker without making any network call."""
    settings = get_settings()
    with session_scope() as session:
        state = AuthGuard(session, settings.auth_cooldown_hours).status()

    blocked = state["blocked_until"]
    if blocked and blocked > datetime.now(blocked.tzinfo):
        print(f"Auth circuit breaker: OPEN until {blocked}")
        print(f"  last failure: {state['last_failure_reason']}")
        print("  sync will refuse to make any network call until then.")
    else:
        print("Auth circuit breaker: closed")
    print(f"  consecutive failures: {state['consecutive_failures']}")
    print(f"  last success: {state['last_success_at'] or 'never'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="garmin_console.ingest")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="interactive Garmin login; caches OAuth tokens")

    p_sync = sub.add_parser("sync", help="non-interactive incremental sync")
    p_sync.add_argument("--days", type=int, default=None)
    p_sync.add_argument("--drain", action="store_true",
                        help="consume queued refresh requests first")

    p_backfill = sub.add_parser("backfill", help="wider historical pull")
    p_backfill.add_argument("--from", dest="from_date", required=True)

    sub.add_parser("status", help="show circuit breaker state; makes no network call")

    args = parser.parse_args(argv)
    configure_logging(get_settings().log_level)

    if args.command == "login":
        return cmd_login()
    if args.command == "sync":
        return cmd_sync(args.days, args.drain)
    if args.command == "backfill":
        return cmd_backfill(args.from_date)
    if args.command == "status":
        return cmd_status()
    return 1


if __name__ == "__main__":
    sys.exit(main())
