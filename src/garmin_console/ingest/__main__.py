"""Ingest CLI.

    python -m garmin_console.ingest login      # interactive, ONCE
    python -m garmin_console.ingest sync       # non-interactive
    python -m garmin_console.ingest backfill --from 2026-01-01
    python -m garmin_console.ingest backup

Phase 1a wires the entrypoint and the safety rails. The endpoint mappers land in
Phase 1b, once `discovery/REPORT.md` says what Garmin actually returns.

The split between `login` and `sync` is a safety boundary, not tidiness:
`login` is the ONLY code path permitted to send credentials. `sync` must never
attempt a credential login, because garminconnect's default behaviour on
rejected tokens is to silently retry with credentials -- and Garmin's SSO rate
limit is per-account, with observed lockouts of 48+ hours that also lock you out
of the Garmin website and phone app.
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="garmin_console.ingest")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="interactive Garmin login; caches OAuth tokens")

    p_sync = sub.add_parser("sync", help="non-interactive incremental sync")
    p_sync.add_argument("--days", type=int, default=None)
    p_sync.add_argument(
        "--drain",
        action="store_true",
        help="consume queued refresh requests from sync_run first",
    )

    p_backfill = sub.add_parser("backfill", help="wider historical pull")
    p_backfill.add_argument("--from", dest="from_date", required=True)

    sub.add_parser("backup", help="pg_dump to the host backup path")

    args = parser.parse_args(argv)

    print(f"[ingest] '{args.command}' is not implemented yet (Phase 1b).")
    print("[ingest] Phase 1a ships the container, config, schema and migrations.")
    print("[ingest] Run scripts/discover_garmin.py first -- the mappers are")
    print("[ingest] written against real payloads, not documentation.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
