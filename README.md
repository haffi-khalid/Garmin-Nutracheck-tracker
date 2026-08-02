# Garmin Console

A self-hosted dashboard joining Garmin Connect health data with Nutracheck calorie
data (routed via Apple Health) into a single local web console.

Built in phases as a working tool *and* as a way to learn Docker, Compose,
Kubernetes and Helm — the multi-container split is deliberate, not accidental.

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Discovery — what Garmin actually returns; does Nutracheck write to HealthKit? | ✅ done (2 optional checks outstanding) |
| 1a | Compose + Postgres + Alembic + health endpoints, end to end | ✅ done |
| 1b | Ingest, mappers, auth circuit breaker, `sync_run_step` | ✅ done |
| 1c | Energy domain + Energy page | ✅ done |
| 1d | Overview, Training, Recovery, manual nutrition, Refresh button | **next** |
| 2 | Health Auto Export nutrition reader | blocked on Phase 0 item 3 |
| 3 | Kubernetes manifests | |
| 4 | Helm chart | |

### Where to pick up

**Working today:** `docker compose up` serves the Energy page at
<http://localhost:8000/energy> with real Garmin data. `docker compose run --rm
ingest sync` pulls fresh data. 101 tests pass.

**Phase 1d is the next code:** the Overview, Training and Recovery pages, manual
nutrition entry, and wiring the Refresh button to the `sync_run` queue
(`web` inserts a `requested` row; `ingest sync --drain` consumes it).

**Two things only you can do**, neither blocking Phase 1d:

1. **Run one Health Auto Export automation** and check the real output path,
   whether the JSON is nested, and whether it emits carbohydrates. This is the
   last thing gating Phase 2 — see [docs/phase-0-checklist.md](docs/phase-0-checklist.md).
2. **Weigh yourself, and set `TARGET_WEIGHT_KG` in `.env`.** The weight trend
   needs 4 real weigh-ins spanning 21 days before it will draw a line, and the
   goal projection needs a target. Both correctly show "—" until then.

## Quick start

```bash
cp .env.example .env
```

Edit `.env`, then:

```bash
docker compose up --build
```

Open <http://localhost:8000>. Health endpoints are `/health/live` (process up) and
`/health/ready` (database reachable).

Ingest is short-lived and runs on demand:

```bash
docker compose run --rm ingest sync
```

## Phase 0 first

The schema and parsers are written against **real payloads**, not documentation.
Before Phase 1b, run:

```bash
.venv-discovery/Scripts/python.exe scripts/discover_garmin.py --days 3
```

See [docs/phase-0-checklist.md](docs/phase-0-checklist.md) for the phone-side
checks that go with it.

> **Garmin account safety.** Garmin's SSO rate limit is per-**account**, not
> per-IP, and lockouts have been observed to last 48+ hours — locking you out of
> the Garmin website and phone app too. The discovery script and the ingest
> service both refuse to retry failed logins for this reason. If a tool tells you
> to stop, stop.

## Documentation

- [Design spec](docs/superpowers/specs/2026-08-02-garmin-console-design.md)
- [Phase 0 checklist](docs/phase-0-checklist.md)

## Security

This repository is public. It never contains: `.env`, the Garmin OAuth token store
(the refresh token grants account access *without* MFA), un-scrubbed API
recordings, real Health Auto Export files, Kubernetes Secret manifests, or
database dumps. See `.gitignore` and the design spec's "Secrets and the public
repository" section.
