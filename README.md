# Garmin Console

A self-hosted dashboard joining Garmin Connect health data with Nutracheck calorie
data (routed via Apple Health) into a single local web console.

Built in phases as a working tool *and* as a way to learn Docker, Compose,
Kubernetes and Helm — the multi-container split is deliberate, not accidental.

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Discovery — what does Garmin actually return? Does Nutracheck write to HealthKit? | in progress |
| 1a | Compose + Postgres + Alembic + health endpoints, end to end | **current** |
| 1b | Full ingest, all endpoints, circuit breaker, backup/restore | |
| 1c | Energy domain + Energy page | |
| 1d | Training, Recovery, Overview, manual nutrition, Refresh | |
| 2 | Health Auto Export nutrition reader | |
| 3 | Kubernetes manifests | |
| 4 | Helm chart | |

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
