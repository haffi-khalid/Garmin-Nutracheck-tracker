"""Phase 0 discovery — find out what Garmin Connect actually returns for this account.

Run this on the HOST (Python 3.12+), not in a container. It answers the questions
the design spec cannot answer from documentation:

  1. Does non-interactive login work from this machine, and do tokens persist?
  2. Which API methods exist in the installed garminconnect version?
  3. Which endpoints return data for THIS watch, and which return empty or error?
  4. What is the real JSON shape, so db/models.py can be written against reality?
  5. Does `active + bmr == total` calories hold? (§10 of the spec depends on it.)
  6. What unit is weight in — kilograms or grams?

Everything it writes goes to discovery/, which is gitignored. The payloads contain
personal health data and must never be committed.

ACCOUNT SAFETY
--------------
Garmin's SSO rate limit is per-ACCOUNT, not per-IP, and lockouts have been observed
to last 48 hours or more — locking you out of the Garmin website and phone app too,
not just this script. Therefore this script:

  * attempts a credential login AT MOST ONCE per run,
  * never retries a failed login, ever,
  * saves tokens on success and prefers them on every later run,
  * aborts immediately and loudly on HTTP 429.

If it tells you to stop, stop. Waiting is cheaper than a two-day lockout.

Usage:
    python scripts/discover_garmin.py            # last 3 days
    python scripts/discover_garmin.py --days 7
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, timedelta
from getpass import getpass
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
DISCOVERY_DIR = REPO_ROOT / "discovery"
RAW_DIR = DISCOVERY_DIR / "raw"
TOKEN_DIR = DISCOVERY_DIR / "tokens"

# Delay between data requests. Politeness, and it keeps us clear of rate limiting.
REQUEST_DELAY_S = 1.0


def fail(message: str) -> None:
    print(f"\n  STOP: {message}\n", file=sys.stderr)
    sys.exit(1)


def import_garmin() -> tuple[Any, Any, Any]:
    try:
        from garminconnect import (
            Garmin,
            GarminConnectAuthenticationError,
            GarminConnectTooManyRequestsError,
        )
    except ImportError:
        fail(
            "garminconnect is not installed.\n"
            "  Set up the throwaway Phase 0 environment first:\n\n"
            "    python -m venv .venv-discovery\n"
            "    .venv-discovery\\Scripts\\python -m pip install "
            "garminconnect curl_cffi\n"
            "    .venv-discovery\\Scripts\\python scripts\\discover_garmin.py\n"
        )
    return Garmin, GarminConnectTooManyRequestsError, GarminConnectAuthenticationError


def is_rate_limited(exc: BaseException, rate_limit_exc: Any) -> bool:
    """Detect a 429. The library has a typed exception; fall back to text sniffing."""
    if isinstance(exc, rate_limit_exc):
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    if "429" in text or "too many requests" in text or "rate limit" in text:
        return True
    return getattr(getattr(exc, "response", None), "status_code", None) == 429


def authenticate(Garmin: Any, RateLimited: Any, AuthError: Any) -> Any:
    """Log in, strongly preferring cached tokens. At most ONE credential login.

    The library's `login(tokenstore)` both loads cached tokens and, after a
    successful credential login, persists them via `client.dump()`. Critically, if
    the cached tokens fail to load it falls through to a *credential* login
    automatically. That auto-fallback is exactly the behaviour that turns a routine
    run into an account lockout, so the token path below constructs the client with
    NO credentials: if the tokens are bad, the library raises "Username and password
    are required" instead of touching Garmin's SSO endpoint.

    `retry_attempts=1` overrides the library default of 3 — on an auth failure those
    retries multiply into repeated SSO hits.
    """
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)

    # --- Path 1: cached tokens only. Cannot fall through to a credential login. ---
    if any(TOKEN_DIR.iterdir()):
        print("Found cached tokens — resuming without a credential login.")
        try:
            client = Garmin(retry_attempts=1)  # no email/password on purpose
            client.login(str(TOKEN_DIR))
            print("  Token login OK.\n")
            return client
        except Exception as exc:  # noqa: BLE001 - classify, don't propagate
            if is_rate_limited(exc, RateLimited):
                fail(
                    "Rate limited (429) while using CACHED tokens.\n"
                    "  Do not re-run for at least 6 hours. Retrying now can extend\n"
                    "  the block to 48+ hours, including the website and phone app."
                )
            print(f"  Cached tokens unusable ({type(exc).__name__}).")
            print("  Falling back to a single credential login.\n")

    # --- Path 2: exactly one credential login. ---
    print("Garmin credential login. This is the only call that uses your password.")
    print("The password is read straight into memory — never written to disk, never")
    print("logged, and never sent anywhere except Garmin's login endpoint.\n")

    email = input("  Garmin email: ").strip()
    if not email:
        fail("No email entered.")
    password = getpass("  Garmin password: ")
    if not password:
        fail("No password entered.")

    def prompt_mfa() -> str:
        return input("  MFA code from your email/app: ").strip()

    try:
        client = Garmin(
            email=email,
            password=password,
            prompt_mfa=prompt_mfa,
            retry_attempts=1,
        )
        # Passing the tokenstore makes the library persist tokens on success.
        client.login(str(TOKEN_DIR))
    except Exception as exc:  # noqa: BLE001
        if is_rate_limited(exc, RateLimited):
            fail(
                "Rate limited (429) on login. Your account may now be temporarily\n"
                "  blocked — this affects the Garmin website and phone app too.\n"
                "  WAIT AT LEAST 6 HOURS. Do not re-run. Do not 'try once more'."
            )
        if isinstance(exc, AuthError):
            fail(
                f"Authentication failed: {exc}\n"
                "  This script will NOT retry. Repeated failed logins are precisely\n"
                "  what triggers multi-day account blocks. Check the credentials,\n"
                "  then try again later."
            )
        fail(f"Login failed ({type(exc).__name__}): {exc}\n  Not retrying.")

    saved = list(TOKEN_DIR.iterdir())
    if saved:
        print(f"\n  Login OK. Tokens cached to {TOKEN_DIR} ({len(saved)} file(s)).")
        print("  These files are credentials — the refresh token grants account")
        print("  access without MFA. discovery/ is gitignored; keep it that way.\n")
    else:
        print("\n  Login OK, but no token files appeared. Later runs will need")
        print("  another credential login — worth noting for the spec.\n")
    return client


def probe_methods(client: Any) -> list[str]:
    """Record the installed library's actual API surface (spec risk #1)."""
    methods = sorted(
        name
        for name in dir(client)
        if name.startswith("get_") and callable(getattr(client, name, None))
    )
    (DISCOVERY_DIR / "available_methods.txt").write_text(
        "\n".join(methods), encoding="utf-8"
    )
    print(f"Library exposes {len(methods)} get_* methods "
          f"-> discovery/available_methods.txt\n")
    return methods


def build_calls(days: int) -> list[tuple[str, str, Callable[[Any], Any]]]:
    """(label, method_name, invoker). Method names are probed, never assumed."""
    today = date.today()
    start = today - timedelta(days=days)
    d = lambda offset: (today - timedelta(days=offset)).isoformat()  # noqa: E731
    s, e = start.isoformat(), today.isoformat()

    calls: list[tuple[str, str, Callable[[Any], Any]]] = [
        ("devices", "get_devices", lambda c: c.get_devices()),
    ]

    # Per-day endpoints, sampled across the window.
    per_day = [
        ("stats", "get_stats"),
        ("user_summary", "get_user_summary"),
        ("stats_and_body", "get_stats_and_body"),
        ("sleep", "get_sleep_data"),
        ("hrv", "get_hrv_data"),
        ("rhr", "get_rhr_day"),
        ("training_status", "get_training_status"),
        ("training_readiness", "get_training_readiness"),
        ("stress", "get_stress_data"),
        ("respiration", "get_respiration_data"),
        ("spo2", "get_spo2_data"),
        ("max_metrics", "get_max_metrics"),
        ("steps", "get_steps_data"),
        ("floors", "get_floors"),
    ]
    for offset in range(1, days + 1):  # skip today: it is provisional
        day = d(offset)
        for label, method in per_day:
            calls.append(
                (f"{label}__{day}", method, (lambda m, dd: lambda c: getattr(c, m)(dd))(method, day))
            )

    # Range endpoints.
    calls += [
        ("body_composition__range", "get_body_composition",
         lambda c: c.get_body_composition(s, e)),
        ("body_battery__range", "get_body_battery",
         lambda c: c.get_body_battery(s, e)),
        ("activities__range", "get_activities_by_date",
         lambda c: c.get_activities_by_date(s, e)),
        ("weigh_ins__range", "get_weigh_ins",
         lambda c: c.get_weigh_ins(s, e)),
    ]
    return calls


def run_calls(client: Any, calls: list[tuple[str, str, Callable[[Any], Any]]],
              available: list[str], rate_limit_exc: Any) -> list[dict[str, Any]]:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for label, method, invoke in calls:
        if method not in available:
            results.append({"label": label, "method": method,
                            "status": "METHOD_ABSENT"})
            print(f"  [absent ] {label:<38} ({method} not in this version)")
            continue

        try:
            payload = invoke(client)
        except Exception as exc:  # noqa: BLE001
            if is_rate_limited(exc, rate_limit_exc):
                print("\n  429 received. Stopping immediately and keeping what we have.")
                results.append({"label": label, "method": method,
                                "status": "RATE_LIMITED", "error": str(exc)})
                break
            results.append({"label": label, "method": method,
                            "status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
            print(f"  [ERROR  ] {label:<38} {type(exc).__name__}: {exc}")
            time.sleep(REQUEST_DELAY_S)
            continue

        empty = payload in (None, [], {}, "")
        out = RAW_DIR / f"{label}.json"
        out.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        results.append({
            "label": label,
            "method": method,
            "status": "EMPTY" if empty else "OK",
            "top_level_keys": sorted(payload)[:40] if isinstance(payload, dict) else None,
            "list_length": len(payload) if isinstance(payload, list) else None,
        })
        print(f"  [{'empty  ' if empty else 'ok     '}] {label}")
        time.sleep(REQUEST_DELAY_S)

    return results


def answer_spec_questions(results: list[dict[str, Any]]) -> list[str]:
    """Answer the specific questions the design spec flagged as unverified."""
    notes: list[str] = []

    # Q1: does active + bmr == total? Spec §10 asserts this and tests for it.
    for path in sorted(RAW_DIR.glob("stats__*.json")) + \
                sorted(RAW_DIR.glob("user_summary__*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        total = data.get("totalKilocalories")
        active = data.get("activeKilocalories")
        bmr = data.get("bmrKilocalories")
        if None not in (total, active, bmr):
            delta = total - (active + bmr)
            verdict = "HOLDS" if abs(delta) <= 5 else "DOES NOT HOLD"
            notes.append(
                f"CALORIES ({path.name}): total={total} active={active} bmr={bmr} "
                f"-> total-(active+bmr)={delta:.1f} -> assumption {verdict}"
            )
            break
    else:
        notes.append(
            "CALORIES: could not find totalKilocalories/activeKilocalories/"
            "bmrKilocalories together. Inspect discovery/raw/stats__*.json by hand — "
            "spec §10 depends on this."
        )

    # Q2: weight in kg or grams? A 70000 vs 70 error silently wrecks the Energy page.
    for name in ("weigh_ins__range.json", "body_composition__range.json"):
        path = RAW_DIR / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text)
        except Exception:  # noqa: BLE001
            continue
        found: list[float] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if "weight" in k.lower() and isinstance(v, (int, float)):
                        found.append(float(v))
                    else:
                        walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(data)
        if found:
            sample = found[0]
            unit = "GRAMS" if sample > 1000 else "KILOGRAMS"
            notes.append(
                f"WEIGHT ({name}): first weight-like value = {sample} -> looks like "
                f"{unit}. Values seen: {sorted(set(found))[:5]}"
            )
            break
    else:
        notes.append(
            "WEIGHT: no weight values found. Either you have no weigh-ins in this "
            "window, or the endpoint is unavailable. Weigh yourself and re-run."
        )

    # Q3: which metrics does this watch actually report?
    empty = [r["label"].split("__")[0] for r in results if r.get("status") == "EMPTY"]
    ok = [r["label"].split("__")[0] for r in results if r.get("status") == "OK"]
    errored = [r["label"].split("__")[0] for r in results if r.get("status") == "ERROR"]
    absent = [r["method"] for r in results if r.get("status") == "METHOD_ABSENT"]

    notes.append(f"REPORTING metrics (data returned): {sorted(set(ok))}")
    notes.append(f"EMPTY metrics (endpoint fine, no data — watch may not support): "
                 f"{sorted(set(empty) - set(ok))}")
    notes.append(f"ERRORED endpoints (investigate — NOT the same as unsupported): "
                 f"{sorted(set(errored))}")
    notes.append(f"METHODS ABSENT from this library version: {sorted(set(absent))}")
    return notes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=3,
                        help="days of history to sample (default 3)")
    args = parser.parse_args()

    DISCOVERY_DIR.mkdir(parents=True, exist_ok=True)
    print("=" * 72)
    print("Phase 0 — Garmin discovery")
    print("Output: discovery/  (gitignored — contains personal health data)")
    print("=" * 72 + "\n")

    Garmin, RateLimited, AuthError = import_garmin()
    client = authenticate(Garmin, RateLimited, AuthError)
    available = probe_methods(client)

    print(f"Sampling {args.days} day(s) of history...\n")
    results = run_calls(client, build_calls(args.days), available, RateLimited)

    notes = answer_spec_questions(results)

    (DISCOVERY_DIR / "results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8"
    )
    report = "\n".join(f"- {n}" for n in notes)
    (DISCOVERY_DIR / "REPORT.md").write_text(
        "# Phase 0 discovery report\n\n"
        f"Generated: {date.today().isoformat()}\n\n"
        "## Answers to open spec questions\n\n" + report + "\n\n"
        "## Next\n\n"
        "Fold these findings into "
        "`docs/superpowers/specs/2026-08-02-garmin-console-design.md` "
        "before writing any model code.\n",
        encoding="utf-8",
    )

    print("\n" + "=" * 72)
    print("FINDINGS")
    print("=" * 72)
    for note in notes:
        print(f"- {note}")
    print("\nWritten: discovery/REPORT.md, results.json, raw/, available_methods.txt")
    print("Reminder: discovery/ is gitignored. Do not commit it.")


if __name__ == "__main__":
    main()
