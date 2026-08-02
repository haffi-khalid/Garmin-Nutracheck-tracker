# Garmin Console — Design Spec

**Date:** 2026-08-02
**Revision:** v2 — revised after adversarial design review
**Status:** Awaiting review

## 1. Purpose

A self-hosted, containerised dashboard that joins Garmin Connect health data with
Nutracheck calorie data (routed via Apple Health) into a single local web console.

Two goals, weighted equally:

1. **Useful daily tool** — energy balance, training load and recovery at a glance.
2. **Learning vehicle** — Docker, Docker Compose, Kubernetes and Helm, built up in
   phases so each layer is understood before the next is added.

The second goal justifies decisions that would otherwise be over-engineering for a
single-user dashboard (separate database container, split ingest/web services). This
is deliberate and should not be "simplified away" during implementation.

## 2. Non-goals

- No per-activity detail views, `.FIT` file parsing, splits, or GPS maps.
- No multi-user support, authentication, or public exposure. Localhost only.
- No writing back to Garmin Connect. Read-only.
- No real-time streaming. Sync is on demand or scheduled.

## 3. Verified environment

All confirmed by direct check on 2026-08-02:

| Component | Version / state |
|---|---|
| Docker Engine | 29.5.2, daemon running, AutoStart enabled |
| Docker Compose | v5.1.4 (plugin) |
| Kubernetes | v1.34.1, `docker-desktop` context, node Ready |
| kubectl | v1.34.1 (+ kustomize v5.7.1) |
| Helm | v4.2.3 |
| StorageClass | `hostpath` (default), `allowVolumeExpansion: false` |
| Host resources | 32 logical cores, 31.7 GB RAM, 169 GB free disk |
| Host Python | 3.14.0 — sufficient for Phase 0 discovery without a container |
| iCloud Drive | Running. Bind-mount *mechanism* verified against a hand-created test folder. |
| Bind mount | **Verified for a normal file only.** Not verified for a dehydrated iCloud placeholder, nor against the real Health Auto Export output path. Both are Phase 0 items. |

Two known cluster gaps:

- **No ingress controller** (`kubectl get ingressclass` is empty). Access via
  `port-forward` until `ingress-nginx` is installed as a Phase 4 exercise.
- **No metrics-server.** `kubectl top` and HPAs will not work. Out of scope.

## 4. Architecture

```
┌──────────────┐      ┌──────────────┐      ┌──────────────┐
│   ingest     │─────▶│      db      │◀─────│     web      │
│ (short-lived)│      │  PostgreSQL  │      │FastAPI :8000 │
└──────────────┘      │  + volume    │      └──────────────┘
   ▲        ▲         └──────────────┘             ▲
Garmin   iCloud folder                          browser
 API     (read-only)
```

Three concerns, three containers.

**How `web` triggers a sync.** `web` never calls Garmin, but the Refresh button must
start an ingest. It does so by inserting a `sync_run` row with status `requested`;
`ingest sync --drain` consumes pending requests before doing its own window. `web`
therefore writes to exactly two tables: `nutrition_day` (manual entries) and
`sync_run`. Mounting the Docker socket into `web` is **explicitly rejected** — it is
root-equivalent on the host and has no Kubernetes analogue.

**One image, two entrypoints.** `web` and `ingest` are the same image with different
commands, mirroring how a Kubernetes Deployment and CronJob share an image.

| Service | Compose | Kubernetes |
|---|---|---|
| `db` | service + named volume + `healthcheck` | StatefulSet + PVC + Secret |
| `web` | service, port 8000, `restart: unless-stopped` | Deployment + Service + probes |
| `ingest` | `run --rm` (never `restart:`) | CronJob (`backoffLimit: 0`) + on-demand Job |
| migrations | `depends_on: condition: service_healthy` | initContainer on **every** DB-touching pod |

## 5. Technology choices

| Concern | Choice | Rationale |
|---|---|---|
| Language | Python 3.12 in-image; host 3.14 for tooling | `garminconnect` declares `requires_python >=3.12` |
| Web | FastAPI + Jinja2 + HTMX | Server-rendered; no JS framework |
| Charts | Plotly | Interactive, no build step |
| ORM | SQLAlchemy 2.0 + Alembic | Typed models, real migrations |
| Driver | psycopg 3 | Current Postgres driver |
| Database | PostgreSQL 16 (minor pinned) | Supported to Nov 2028 |
| Config | pydantic-settings | Validated at startup |
| Garmin | `garminconnect >=0.3.8` + `curl_cffi` | See below |
| Packaging | `uv`, `uv.lock` committed | Reproducible builds |
| Logging | `structlog`, JSON to stdout | Bound to `sync_run_id` |
| Tests | pytest | — |

**On the Garmin library:** `garminconnect` uses its own DI-OAuth flow
(`sso.garmin.com/mobile/api/login` → `diauth.garmin.com`) with auto-refreshing bearer
tokens and MFA via a `prompt_mfa` callback. **`garth` is deprecated as of 2026-03-27
and is no longer a dependency — do not add it.** Its PyPI page states Garmin changed
the auth flow and broke the mobile approach garth depended on. `curl_cffi` is required
for TLS impersonation and must be declared explicitly, not left to transitive
resolution.

## 6. Repository layout

```
garmin-console/
├── compose.yaml
├── compose.override.yaml           # auto-discovered by Compose
├── Dockerfile                      # multi-stage, one image, two entrypoints
├── .dockerignore                   # superset of .gitignore
├── .gitignore                      # MUST land in commit #1 — see §12
├── .env.example
├── pyproject.toml / uv.lock        # lockfile committed
├── src/garmin_console/
│   ├── config.py
│   ├── db/{models,session}.py + migrations/
│   ├── sources/
│   │   ├── garmin.py               # client + circuit breaker
│   │   └── nutrition/{base,folder,manual}.py
│   ├── ingest/{runner,__main__}.py
│   ├── domain/{energy,training,recovery}.py    # PURE — no I/O
│   └── web/{app,routes,charts,templates,static}
├── scripts/capture_fixtures.py     # gitignored output
├── k8s/                            # Phase 3
├── charts/garmin-console/          # Phase 4
└── tests/
```

### Boundary rules

- `sources/` owns all external I/O. Nothing else makes network or filesystem calls.
- `domain/` is pure: plain data in, plain data out. No database, no clock, no network.
  Dates and "today" are passed in.
- `web/` reads the database and calls `domain/`. It writes **only** manual nutrition
  entries and `sync_run` refresh requests.
- `ingest/` is the only writer of synced data.
- **No component derives a calendar date from a timestamp using the container's `TZ`.**
  Garmin's `calendarDate` and Health Auto Export's offset-bearing timestamps each
  already express the user's local day. Take the date as given. Converting
  `2026-08-02 00:30:00 +0100` to UTC before `.date()` moves that meal to the wrong day.

## 7. Data model

All tables are keyed on date or Garmin ID, so re-running a sync over an overlapping
window never duplicates rows. **This is deduplication, not idempotency** — sources that
emit *partial* days (today's Garmin summary; an export written before the day ended)
require the explicit merge rules in §9. Rows for the current local day carry
`is_provisional = true` and never overwrite a finalised past day.

| Table | Key | Contents |
|---|---|---|
| `daily_summary` | `date` | steps, distance, floors, `active_kcal`, `bmr_kcal`, `total_calories_out_kcal`, resting HR, body battery, avg stress, intensity minutes, `is_provisional` |
| `sleep` | `date` | duration, deep/light/REM/awake, score, avg SpO2, respiration, overnight HRV |
| `hrv` | `date` | last-night avg, weekly avg, status, baseline band |
| `body_composition` | `date` | weight kg, BMI, body fat %, muscle mass. **Earliest sample of the day wins** |
| `activity` | `garmin_activity_id` | start, type, duration, distance, HR, calories, training effect, load |
| `training_status` | `date` | VO2 max, status, acute/chronic load, ratio |
| `nutrition_sample` | `(date, metric, sample_ts)` | raw per-sample quantities in canonical units. Source of truth for the folder path |
| `nutrition_day` | `date` | `calories_in_kcal`, `protein_g`, `carbs_g` (nullable), `fat_g`, `sat_fat_g`, `sugar_g`, `sodium_mg`, `fibre_g`, `source ENUM('folder','manual')`, `is_complete`, `overridden_at` |
| `nutrition_file` | `relative_path` | `size_bytes`, `mtime_ns`, `sha256`, status, reason, `ingested_at` |
| `sync_run` | `id` | `trigger ENUM('manual','cron','startup','requested')`, status, started/finished, error |
| `sync_run_step` | `id` | `sync_run_id`, source, endpoint, date range, status, http_status, rows_written, error, duration_ms |
| `auth_state` | singleton | consecutive failures, `blocked_until` — the circuit breaker |

**Nutrition precedence is row-level.** A manual entry replaces the whole day and sets
`overridden_at`; the form is pre-filled from synced values so the user edits rather
than starts blank, and a "revert to synced" action clears the override. A missing row
means "no data"; `calories_in_kcal = 0` means "logged as zero". These are never
conflated. Salt is stored as `sodium_mg` (HealthKit's native type) and displayed via
`salt_g = sodium_mg × 2.5 / 1000`.

**Why `sync_run_step` exists.** A single sync touches ~7 endpoints. Per-step rows are
what let capability adaptation distinguish "your device doesn't report HRV" (endpoint
returned 200, no data) from "the HRV endpoint errored". Without them the two are
indistinguishable and the dashboard silently hides real failures — the most likely
source of "the dashboard is quietly wrong" in this project.

### Capability adaptation

A panel renders only if its table holds non-null data in the window, *and*
`sync_run_step` says the endpoint succeeded. Three distinct empty states, three
distinct renderings — see §11.

## 8. Ingestion

`python -m garmin_console.ingest` with subcommands: `login`, `sync [--drain]`,
`backfill --from DATE`, `backup`, `restore`.

### Garmin authentication — the highest-risk area in the project

`garminconnect` caches an OAuth `access_token`/`refresh_token` pair to `GARMINTOKENS`
(default `~/.garminconnect/garmin_tokens.json`, mode 0600), on a persistent volume.
Access tokens auto-refresh; a full credential login is needed only if the refresh token
expires or is revoked.

**`sync` must never attempt a credential login.** The library's default behaviour is to
discard rejected cached tokens and *silently perform a fresh credential login*, trying
up to six strategy/transport combinations. In a non-interactive container that either
blocks on stdin or hammers Garmin's SSO endpoint. Garmin's SSO rate limit is
**per-account, not per-IP**, and has been observed to block accounts — including the
Garmin website and phone app — for 48 hours or more.

Therefore:

- `sync` sets `prompt_mfa` to a callable that raises `NonInteractiveMFARequired`.
- The `auth_state` **circuit breaker**: on any 429 or auth rejection, set
  `blocked_until = now + AUTH_COOLDOWN_HOURS`. Subsequent runs exit immediately
  **without any network call** until it expires. This is the single most important
  defensive code in the project and is not optional.
- CronJob uses `concurrencyPolicy: Forbid`, `backoffLimit: 0`, `restartPolicy: Never`.
  The default `backoffLimit: 6` turns one failed sync into six login attempts.
- Only `login` may send credentials: `docker compose run --rm ingest login`.

The CronJob works fine under MFA as long as the refresh token stays valid, which is
indefinite in normal use. It fails only on revocation — and then it must fail *inertly*.

### Rate limiting and windows

Sequential requests with `GARMIN_REQUEST_DELAY_S` (default 1.0) and exponential backoff
on 429 **for data endpoints only**. A 429 from an *auth* endpoint is never retried — it
trips the breaker, because that block is account-scoped and retrying worsens it.

Windows differ by trigger: `REFRESH_WINDOW_DAYS=3` (button), `CRON_WINDOW_DAYS=7`
(scheduled), `SYNC_WINDOW_DAYS=90` (backfill). A 90-day window across seven endpoints
is ~630 sequential requests — over ten minutes per click, and exactly the traffic
pattern that draws rate limiting. Date-range endpoints are used where the library
offers them. Dates already present and non-provisional are skipped unless `--force`.

## 9. Nutrition bridge

**Route:** Nutracheck → Apple Health → Health Auto Export (iOS, **Premium tier** —
automations are not in the free or Basic tiers) → iCloud Drive →
`C:\Users\ASDF\iCloudDrive\AutoExport\<automation name>\` → bind-mounted into `ingest`
**read-only**.

**Link 1 — RESOLVED (Phase 0, 2026-08-02).** Nutracheck *does* write nutrition to
HealthKit, contrary to all public documentation. Its write list, all enabled:
Active Energy, **Carbohydrates**, **Dietary Energy**, Dietary Sugar, Fiber, Protein,
Saturated Fat, **Sodium**, Total Fat, Water, Workouts. The app's own description reads:
it sends Apple Health daily nutrient and energy expenditure data from the diary. Macros
are fully viable, and `sodium` (not salt) is confirmed as the native type.

**Link 2 — still open.** HealthKit *holding* carbohydrates does not mean Health Auto
Export *emits* it; carbohydrates is absent from the vendor's published 34-metric
nutrition list. `carbs_g` stays nullable and no UI element may require it. Settled by
inspecting one real export.

**The parser allow-lists metrics; it does not consume the whole file.** Nutracheck also
writes **Active Energy** and **Workouts** — its own estimate of calories burned from its
exercise diary. Calories out comes from Garmin's `totalKilocalories` and nowhere else.
Ingesting Active Energy would create a second, competing calories-out figure and yield
an energy balance that is wrong in a way that looks plausible. In: Dietary Energy,
Carbohydrates, Protein, Total Fat, Saturated Fat, Dietary Sugar, Fiber, Sodium.
Out: Active Energy, Workouts, Water.

Nutracheck offers no public API and refuses data export, so Apple Health is the only
viable automated path. Recorded here so the constraint is not rediscovered later.

### Reader behaviour

- **Poll, don't watch.** Filesystem events do not propagate across the Windows/WSL2
  bind-mount boundary.
- **The mount is read-only and the reader never writes to the iCloud folder.** Creating
  `processed/` and `rejected/` inside a synced folder would upload them to Apple, sync
  them back to the phone, and fight the exporter's own file regeneration. Instead
  `nutrition_file` records `(relative_path, size, mtime_ns, sha256, status, reason)`;
  unchanged files are skipped and rejects are surfaced in the UI.
- **Walk recursively.** The exporter creates per-automation and per-date-range
  subfolders; a flat listing misses files.
- **Process in ascending `(date-range, mtime)` order**, and derive daily totals by
  summing `nutrition_sample` rather than overwriting `nutrition_day`. Otherwise an
  out-of-order scan lets a stale breakfast-only file overwrite a complete day.
- **Placeholders are not rejects.** A zero-length file, one under 200 bytes, or a name
  ending `.icloud` is an unmaterialised iCloud placeholder: log and retry next run. Set
  "Always Keep on This Device" on the export folder in iCloud for Windows.
- **Strip a UTF-8 BOM** before parsing.
- **Normalise units.** The exporter emits energy in kJ or kcal depending on the user's
  Health app locale. Read the declared `units` field and convert (`kcal = kJ / 4.184`);
  never assume. Unknown units are a reject, not a silent pass-through. Sodium → mg.
- **Normalise dates without changing the day.** Timestamps are `yyyy-MM-dd HH:mm:ss Z`
  (space separator, offset without a colon — not strict ISO 8601), and real exports have
  been observed emitting both that and `yyyy-MM-ddTHH:mm:ss±HH:MM`. Accept both. The
  offset is the phone's local offset at logging time, so the day key is `dt.date()` from
  the **offset-preserved** datetime. Never `astimezone(UTC)` first.
- The shape `{"data": {"metrics": [{"name","units","data":[{"qty","date"}]}]}}` is
  vendor-documented for the **REST API** export. The iCloud **file** export is a
  separate feature whose file-level JSON is not separately documented — assumed
  identical, **must be confirmed in Phase 0**.

### Interface seam

`NutritionSource` is a Protocol. `folder.py` implements it; a REST-push variant can
replace it without touching `ingest/`, `domain/` or `web/`. Given the unverified links
above, this seam may prove load-bearing.

## 10. Domain calculations

All pure functions in `domain/`.

### Energy

`net = calories_in − daily_summary.total_calories_out_kcal`, where total = active + BMR.

**`activity.calories` is never summed into the energy balance** — per-activity figures
already include resting expenditure for that period, and adding them to BMR
double-counts. (This exact bug has been open on Cronometer's Garmin integration for
years.) An ingest-time assertion checks `|active + bmr − total| ≤ 5` for every day, so a
change in Garmin's semantics surfaces on day one rather than month three.

`calories_in` is `float | None` throughout and is **never coerced to zero**:

- Cumulative deficit is computed only over days with complete nutrition and returns
  `(deficit_kcal, days_counted, days_total)`. The UI shows the denominator —
  "−18,400 kcal over 71 of 90 days".
- The 7-day rolling average returns `None` when coverage is below
  `ROLLING_MIN_COVERAGE_DAYS` (default 5); the chart renders a gap, not a dip to zero.
- Provisional (current-day) rows are excluded from all rolling and cumulative figures.

**Weight trend** uses Theil–Sen regression on `date.toordinal()` — not row index, which
with weekly weigh-ins yields a slope ~7× too steep. Requires ≥ `MIN_WEIGHTS_FOR_TREND`
(4) weigh-ins spanning ≥ 21 days, else returns `None`. OLS is rejected: with ~12 sparse
points one clothed weigh-in shifts the slope enough to move the goal date by months.

**Confirmed in Phase 0: Garmin returns weight in GRAMS.** A sampled value of
`116699.0` is 116.7 kg. The ingester divides by 1000, and weights outside 30–300 kg
*after* conversion are rejected as unit errors. Had this gone unnoticed the entire
Energy page would have been silently absurd.

Also confirmed: weigh-ins are **sparse and manually entered** — zero in the sampled
3-day window, the most recent carrying `sourceType: "MANUAL"`. The trend and
projection therefore stay `None` until enough weigh-ins accumulate, which is the
correct behaviour rather than a bug. The weigh-in endpoint's `previousDateWeight`
field is ingested separately so "last known weight" survives an empty window.

**Projected goal date** returns `ProjectionResult(date | None, reason)`. Explicit
`None` cases: `NO_TARGET`, `TARGET_REACHED`, `NO_DEFICIT` (no division by zero),
`WRONG_DIRECTION`, `IMPLAUSIBLE` (implied rate outside 0.1–1.5 kg/week, or beyond 730
days). The **scale-derived slope is authoritative**; the deficit-derived figure is shown
as a secondary "at your logged deficit" estimate, and the UI states when the two
disagree materially.

The 7,700 kcal/kg figure is the 1958 Wishnofsky rule. It ignores the fall in energy
expenditure as weight drops and systematically overestimates loss over long horizons.
The UI caveat says so, rather than merely calling the projection "indicative".

### Training

Weekly volume and load aggregates, acute:chronic ratio, VO2 max trend.

**Phase 0 correction: VO2 max does not come from `get_max_metrics`.** That endpoint
returns `[]` for this account. VO2 max lives at
`training_status.mostRecentVO2Max.generic.vo2MaxPreciseValue` (35.3 when sampled).
`get_max_metrics` is dropped from the ingest set.

### Recovery

HRV against its baseline band, resting HR trend, and sleep-stage distribution.

**Phase 0 correction: readiness is not computed.** Garmin supplies it directly —
`get_training_readiness` returns `score`, `level`, `acuteLoad`, `hrvWeeklyAverage`,
`recoveryTime` and per-factor contributions. Using Garmin's own figure is both less
code and more consistent with what the watch and phone app show, so the planned
composite of HRV + sleep score + body battery is dropped.

Sleep score is at `dailySleepDTO.sleepScores.overall.value`; overnight HRV is at the
sleep payload's top-level `avgOvernightHrv`, not inside `dailySleepDTO`.

## 11. Web UI

1. **Overview** — **yesterday's complete net energy** vs target as the headline, with
   today shown separately and explicitly labelled partial ("so far today: 400 in /
   900 out, 38% of day elapsed"). Garmin's `totalKilocalories` accrues through the day,
   so a today-first Overview shows a large fake deficit every morning. Plus sleep score,
   body battery, readiness, last-sync banner, Refresh button.
2. **Energy** — in/out bars, net line, rolling average with gaps, weight trend with
   Theil–Sen line and projection, macros vs targets.
3. **Training** — weekly volume and load, sortable activity table, VO2 max trend.
4. **Recovery** — sleep stages, HRV with baseline band, resting HR, stress.

Plus `/health/live` (process up) and `/health/ready` (DB reachable, 2 s timeout).

**Empty states are first-class.** Three different renderings, distinguished using
`sync_run_step`:

- *No data ever* → "Run your first sync", with the exact command.
- *Data exists, metric always null* → "Your device doesn't report Body Battery."
- *Metric errored last run* → warning banner.

Without this, first run shows four blank pages indistinguishable from total failure.
Every Plotly figure needs an empty-series path.

**Admin actions** (minimum viable): delete a day's nutrition; re-sync a date range.

## 12. Configuration

```
GARMIN_EMAIL, GARMIN_PASSWORD          # login only; never read by web or sync
GARMINTOKENS=/tokens                   # library-native name; persistent volume
DATABASE_URL
NUTRITION_DROP_ROOT=/data/icloud       # read-only bind of the iCloud AutoExport folder
NUTRITION_AUTOMATION_NAME              # subfolder the exporter creates
SYNC_WINDOW_DAYS=90                    # backfill
CRON_WINDOW_DAYS=7                     # scheduled sync
REFRESH_WINDOW_DAYS=3                  # Refresh button
GARMIN_REQUEST_DELAY_S=1.0
AUTH_COOLDOWN_HOURS=6                  # circuit breaker
ROLLING_MIN_COVERAGE_DAYS=5
MIN_WEIGHTS_FOR_TREND=4
TARGET_WEIGHT_KG, TARGET_DAILY_DEFICIT_KCAL
TARGET_PROTEIN_G, TARGET_CARBS_G, TARGET_FAT_G
LOG_LEVEL=INFO
APP_TZ=Europe/London                   # only for "what is today"; never to re-derive
                                       # a source's calendar date
```

`TZ` is deliberately **not** set on the `db` container — a container-local `TZ` changes
`now()` and `AT TIME ZONE` semantics and makes `TIMESTAMP WITHOUT TIME ZONE` ambiguous
across the October DST fallback, when 01:30 occurs twice. All timestamp columns are
`TIMESTAMPTZ`; all day keys are `DATE`, treated as opaque local calendar days.

The application image **must install `tzdata`**. `python:3.12-slim` does not reliably
ship it, and without it `ZoneInfo("Europe/London")` raises and `TZ` silently falls back
to UTC — moving `date.today()` to the previous day for any sync between 00:00 and 01:00
BST. `config.py` asserts the zone resolves at startup.

### Secrets and the public repository

This repository is public (`github.com/haffi-khalid/Garmin-Nutracheck-tracker`).
**`.gitignore` must land in commit #1**, excluding:

```gitignore
.env
.env.*
!.env.example
tokens/
.garminconnect/
garmin_tokens.json
tests/cassettes/
tests/fixtures/**/real/
discovery/
k8s/**/secret*.yaml
charts/**/values-local.yaml
*.dump
backups/
docs/screenshots/
.venv/
__pycache__/
```

- The **token store is a credential**: the refresh token grants persistent account
  access without MFA.
- **Recorded API responses must never be committed un-scrubbed.** The `garminconnect`
  README states Garmin responses contain sensitive health, activity, location and
  account data. `vcrpy` captures `Authorization: Bearer` headers by default.
- `.dockerignore` is a **superset** — a `COPY . .` with `.env` present bakes credentials
  into an image layer recoverable via `docker history`.
- Committed fixtures are synthetic or scrubbed by a gitignored
  `scripts/capture_fixtures.py` stripping `Authorization`/`Cookie` headers,
  `userProfilePK`/`displayName`/`userProfileId`, GPS and device serials.
- Kubernetes `Secret`s are created at apply time from `.env`
  (`kubectl create secret generic … --from-env-file=.env --dry-run=client -o yaml |
  kubectl apply -f -`). Only a placeholder `secret.example.yaml` is committed. **base64
  is encoding, not encryption.**
- A `gitleaks` pre-commit hook is mandatory.
- If a credential leaks, changing the Garmin password is insufficient — revoke sessions
  from Garmin account security. The library's `logout()` deletes only the local token
  file and does not revoke an issued token.

## 13. Error handling

Governing rule: **the web app never breaks because a sync did** — extended to the
database.

| Failure | Behaviour |
|---|---|
| Garmin auth expired | `sync` refuses to re-authenticate, exits 2, records `AUTH_REQUIRED`, sets the cool-down. Banner says re-run `login`. |
| Garmin **data** endpoint 429/5xx | Backoff and retry; partial progress retained |
| Garmin **auth** endpoint 429 | Never retried — account-scoped, 48h+. Trips the breaker and exits. |
| Malformed export JSON | Recorded in `nutrition_file` as rejected with a reason; run continues |
| Unmaterialised iCloud placeholder | Skipped, retried next run; not a reject |
| Partial nutrition day | `is_complete = false`; excluded from rolling/cumulative; shown as partial, never as a fast |
| DB unreachable at web start | `/health/ready` fails (pod leaves Service endpoints); `/health/live` still passes so it is **not** restarted. UI shows a banner rather than crash-looping. `pool_pre_ping=True`, `pool_recycle=1800`. |
| Migration lock contention | `alembic env.py` takes a Postgres advisory lock; concurrent runners wait rather than race on `alembic_version` |

Stale data is always shown with the timestamp of the last successful sync.

## 14. Testing

- **Unit** — all of `domain/`. Pure functions, plain data.
- **Empty and degenerate inputs** — every domain function has explicit cases for an
  empty list, one element, all-`None`, and a zero denominator. First run exercises all
  of these.
- **Parser** — export fixtures including BOM, kJ/kcal, both timestamp formats, and
  malformed files.
- **Timezone** — assert `2026-08-02 00:30:00 +0100` maps to `date(2026, 8, 2)`, not
  `2026-08-01`; plus the DST transition days (2026-03-29, 2026-10-25).
- **Unit sanity** — weights within 30–300 kg; `|active + bmr − total| ≤ 5`.
- **Garmin client** — scrubbed recorded fixtures. **No live API calls in the default
  test run, ever.** Live tests sit behind `-m integration`. `vcrpy` uses
  `record_mode="none"` with a `before_record_request` filter stripping auth headers.
- **Integration** — ingest against a throwaway Postgres, asserting dedup by running the
  same sync twice.
- **Smoke** — `docker compose up`, assert `/health/live` returns 200.

## 15. Kubernetes (Phase 3)

Objects: `Namespace` · `ConfigMap` · `Secret` · `PVC` · `StatefulSet` (Postgres) ·
`Deployment` (web) · `Service` · `CronJob` + on-demand `Job` · `initContainer` ·
probes · resource limits.

**hostPath path translation.** Docker Desktop's Kubernetes runs in its own
`docker-desktop` WSL2 distro — a different filesystem namespace from both Windows and
any user WSL distro. The Windows path must be written as
`/run/desktop/mnt/host/c/Users/ASDF/iCloudDrive/AutoExport`, with
`type: DirectoryOrCreate` (plain `Directory` fails the pod if iCloud has not yet created
it). Compose does this translation automatically, so the mismatch surfaces only in
Phase 3 and **will look like a Kubernetes bug when it is a path bug**.

**PVC sizing and loss.** `hostpath` has `allowVolumeExpansion: false` — size Postgres at
5–10 Gi from the start, because growing it means deleting it. Its data is destroyed by
Docker Desktop's "Reset Kubernetes cluster" and by Troubleshoot → Clean/Purge data,
both of which you will use while learning. **`pg_dump` before every reset.**

**Migrations** run as an initContainer on *every* DB-touching pod, or as a dedicated Job
with a Helm `pre-upgrade` hook. Putting it only on `web` lets a CronJob run against an
un-migrated schema.

**The token store is a `ReadWriteOnce` PVC, not a Secret** — the library rewrites the
token file on every refresh and Secret mounts are read-only. `login` runs as
`kubectl run -it --rm` attached to that PVC, so it cannot run while the CronJob holds
the volume.

## 16. Helm (Phase 4)

`charts/garmin-console/` wrapping Phase 3: `Chart.yaml`, `values.yaml` (image tags,
targets, schedule, resources), templates, `NOTES.txt` printing the port-forward command.
Migrations become a `pre-upgrade` hook. Installing `ingress-nginx` as a dependency is
the natural follow-on and gives the `Ingress` object something to do.

## 17. Build order

| Phase | Delivers |
|---|---|
| **0 — Discovery** (½ day, no app code) | `login` once by hand on host Python 3.14; dump raw JSON from every candidate endpoint for 3 days into gitignored `discovery/`; check the Nutracheck→Health **write** permission list; run one Health Auto Export automation and inspect the real path, folder nesting and JSON. Fold findings back into this spec. |
| **1a — Thin vertical slice** (1 day) | Compose with `db` + one app container. One table (`daily_summary`). `ingest sync --days 7`. One FastAPI route rendering one number. `/health/live`. |
| **1b — Full ingest** | All tables, all endpoints, `sync_run` + `sync_run_step`, backfill, circuit breaker, backup/restore. |
| **1c — Domain + Energy page** | `domain/energy.py` fully unit-tested, plus the Energy page. |
| **1d — Remaining UI** | Training, Recovery, Overview, manual nutrition CRUD, Refresh queue. |
| **2** | Health Auto Export folder reader, iOS setup guide. |
| **3** | Kubernetes manifests. |
| **4** | Helm chart. |

**Why Phase 0 exists.** Four things can invalidate large parts of this spec, none
require a line of application code, and all are discoverable in an afternoon: whether
Garmin login works non-interactively from this machine; what the JSON actually looks
like for this specific watch; whether Nutracheck writes to HealthKit at all; and where
the exporter really puts its files. Phase 1a is deliberately the smallest thing that
proves Docker, Compose, Postgres, Alembic and the Garmin client end to end — the real
containers lesson, uncontaminated by Plotly.

### Operational notes

- `web` and `db` get `restart: unless-stopped`; **`ingest` never does** — a restarting
  ingest container is the account-lockout scenario.
- Compose and a `kubectl port-forward` both binding 8000 will collide. Stop one before
  starting the other.
- `ingest backup` wraps `pg_dump -Fc` to a host path **outside the repo and outside
  iCloud** (e.g. `C:\Users\ASDF\garmin-console-backups\`). Garmin data is re-syncable;
  manual nutrition entries are not.

### Reproducibility

`uv.lock` is committed; the Dockerfile uses `uv sync --frozen --no-dev`; base images are
pinned **by digest** (`python:3.12-slim@sha256:…`, `postgres:16.9-…@sha256:…` — a
floating `postgres:16` bumping minor mid-project on a non-expandable PVC is an avoidable
outage); `garminconnect` is pinned exactly, with a documented upgrade-test procedure.

CI: a GitHub Actions workflow running `ruff`, `mypy`, `pytest` and `gitleaks` on push.

Database growth is a non-issue — ~10 rows/day, under 100 MB for a decade. No
partitioning, archival or retention policy. Stated only to keep the question closed.

## 18. Risks

0. ~~**Nutracheck may not write nutrition to Apple Health**~~ — **RESOLVED (Phase 0).**
   It does, including Dietary Energy, Carbohydrates, Protein, Total Fat, Saturated Fat,
   Sugar, Fiber and Sodium. The published documentation was simply wrong. Phase 2
   proceeds as designed. New sub-risk: Nutracheck also writes Active Energy and
   Workouts, which must never be ingested — see §9.
0a. **Garmin account lockout is the highest-impact risk.** SSO rate limiting is
   per-account and has blocked accounts — website and phone app included — for 48h+
   after a handful of failed logins. The §8 circuit breaker is not optional.
0b. **`garth` is deprecated** (2026-03-27) and is no longer a `garminconnect`
   dependency. Any tutorial or LLM suggestion involving it is out of date.
0c. **Health Auto Export automations need Premium and an unlocked phone**, and iOS
   decides when they actually run. A day's nutrition may not land until the next
   morning, or at all if the phone stayed locked.
1. ~~**`garminconnect` API surface drift**~~ — **RESOLVED (Phase 0).** All 19 method
   names verified present in 0.3.8. Two mapping corrections found: VO2 max comes from
   `training_status`, not `get_max_metrics` (which returns `[]`); readiness comes from
   `get_training_readiness` rather than being computed.
1a. **`calories_out` semantics — RESOLVED.** `totalKilocalories` = `activeKilocalories`
   + `bmrKilocalories` exactly (2898.0 = 214.0 + 2684.0, delta 0.0). The ingest-time
   assertion stays, to catch a future change in Garmin's semantics.
1b. **Weight unit — RESOLVED: grams.** See §10. Also note `consumedKilocalories` is
   `null` in Garmin's daily summary, confirming Garmin holds no nutrition data for this
   account — the Nutracheck bridge really is the only route for calories in.
1c. **Empty ≠ unsupported — demonstrated.** `activities` returned `[]` simply because
   no activity was logged in the sampled window, while the endpoint was healthy. This
   is exactly the case `sync_run_step` exists to distinguish; without it the Training
   page would hide itself and look broken.
2. **Export JSON shape, file path and metric coverage unconfirmed** — the vendor
   documents the *REST API* shape; the iCloud *file* export is a separate feature.
   Carbohydrates is absent from the published metric list. Phase 0 checks.
3. **Which Garmin metrics this watch reports** is unknown until first sync. Capability
   adaptation plus `sync_run_step` handles it without code changes.
4. **iCloud placeholder hydration through a WSL2 bind mount is unverified.** A
   dehydrated file may return `ENOENT` or a stub. Mitigated by the placeholder guard and
   "Always Keep on This Device"; confirm by leaving a file until iCloud dehydrates it,
   then reading it from a container.
5. **90-day window** is config, not an assumption. Widening costs a backfill run.
6. **`hostPath` in Kubernetes** is the known-ugly part. Mitigated by the
   `NutritionSource` seam.
