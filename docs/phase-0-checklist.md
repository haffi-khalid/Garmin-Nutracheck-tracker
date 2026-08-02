# Phase 0 — Discovery checklist

Four unknowns can invalidate large parts of the design. None need application code.
All are answerable in an afternoon. Do these **before** any model or parser is written.

Record answers at the bottom of this file and fold them into
`docs/superpowers/specs/2026-08-02-garmin-console-design.md`.

---

## 1. Garmin — does login work, and what does this watch report?

Automated. Run:

```bash
.venv-discovery/Scripts/python.exe scripts/discover_garmin.py --days 3
```

You will be asked for your Garmin email, password and (if enabled) an MFA code. The
password is read straight into memory — never written to disk, never logged.

**Read this before running.** Garmin's SSO rate limit is **per-account, not per-IP**.
Lockouts have been reported lasting 48+ hours and they lock you out of the Garmin
website and phone app too, not just the API. The script therefore attempts at most one
credential login and never retries. **If it tells you to stop, stop.** Waiting six
hours is cheaper than losing two days.

After the first success it caches tokens to `discovery/tokens/` and later runs reuse
them with no credential login at all.

Outputs (all gitignored):

| File | Answers |
|---|---|
| `discovery/REPORT.md` | The headline answers, human-readable |
| `discovery/available_methods.txt` | The installed library's real API surface |
| `discovery/raw/*.json` | Actual payloads — what `db/models.py` gets written against |
| `discovery/results.json` | Per-endpoint status: OK / EMPTY / ERROR / METHOD_ABSENT |

It specifically answers:

- **Does `active + bmr == total` calories hold?** Spec §10 depends on this. If it
  fails, the energy-balance maths needs rethinking before anything is built on it.
- **Is weight in kilograms or grams?** Several Garmin endpoints return grams. A
  70,000 vs 70 error makes the entire Energy page silently absurd.
- **Which metrics does this watch actually report?** Distinguishes "endpoint returned
  no data" from "endpoint errored" — the two look identical in the UI otherwise.

---

## 2. Nutracheck — does it write to Apple Health at all?

**Manual, on your iPhone. This is the highest-value check in Phase 0.**

No public source confirms Nutracheck *writes* nutrition to HealthKit. Everything
documented covers the inbound direction (activity and workouts *into* Nutracheck), and
the one documented outbound calorie flow goes to **Fitbit**, not Apple Health. If it
does not write, the entire automated nutrition bridge does not exist and Phase 2 must
be redesigned.

**Check A — permissions:**

> iOS Settings → Health → Data Access & Devices → Nutracheck → **"Allow Nutracheck to
> write data"**

Look for `Dietary Energy`, `Protein`, `Carbohydrates`, `Total Fat`. Note exactly which
appear. If `Dietary Energy` is absent, stop — the answer is no.

**Check B — prove it end to end:**

1. In Nutracheck, log a food with a distinctive calorie count (say 137 kcal).
2. Open Health → Browse → Nutrition → Dietary Energy.
3. Does 137 appear, with the source shown as Nutracheck?

Permission granted but nothing written is a real and common outcome — Check B is what
settles it.

**If it fails**, the fallbacks, in order of preference:

- `manual_nutrition` becomes the **primary** path, not a fallback. The dashboard still
  works; you type one number a day. The `NutritionSource` Protocol means this costs no
  rework.
- An iOS Shortcut reading the Nutracheck daily total and calling `Log Health Sample`.
- Parsing Nutracheck's weekly email summary.

---

## 3. Health Auto Export — where do files actually land, and what's in them?

**Manual, on your iPhone.** Requires the **Premium** tier — automations are not in the
free or Basic tiers. Do not buy it until check 2 passes.

1. Create one automation: JSON format, **Day** aggregation, iCloud Drive destination,
   nutrition metrics enabled.
2. Run it once.
3. On the PC, look in `C:\Users\ASDF\iCloudDrive\`.

Answer these:

- **What is the real path?** Vendor docs say `iCloud Drive > AutoExport >
  {automation name}/`. The hand-created `HealthExport` folder is almost certainly
  wrong. Record the actual path and the automation name — both become config values.
- **Is it nested?** Files may sit in per-date-range subfolders. If so the reader must
  walk recursively.
- **Is carbohydrates present?** It is absent from the vendor's published 34-metric
  nutrition list. `grep` the JSON. If missing, `carbs_g` stays null from this source.
- **kJ or kcal?** Check the `units` field on the dietary energy metric. The parser
  converts based on this field and must never assume.
- **What timestamp format?** Expect `yyyy-MM-dd HH:mm:ss Z`. Exports have been
  observed emitting ISO-8601 elsewhere, so record exactly what you see.
- **Does the file-level JSON match the documented REST shape?** The vendor documents
  `{"data": {"metrics": [...]}}` for the *REST API* export. The iCloud *file* export is
  a separate feature and its shape is not separately documented.

Copy one file to `tests/fixtures/nutrition/real/` (gitignored) for parser development.

---

## 4. iCloud placeholder hydration through a WSL2 bind mount

**Deferred — needs a file iCloud has had time to dehydrate.**

iCloud for Windows uses on-demand placeholders. A dehydrated file read through a WSL2
bind mount may return `ENOENT`, a small stub, or hang. The bind mount is already proven
for a *normal* file; this is about *dehydrated* ones.

Mitigation is already in the design: treat zero-length files, files under 200 bytes,
and names ending `.icloud` as "not yet materialised — retry", never as rejects. Also
enable **Always Keep on This Device** on the export folder.

To confirm later: leave an export file untouched for a few days, then read it from a
container.

---

## Findings

Fill in as you go.

| # | Question | Answer | Date |
|---|---|---|---|
| 1 | Garmin login works non-interactively | **YES** — login succeeded, tokens cached, all 19 methods present in 0.3.8 | 2026-08-02 |
| 1 | `active + bmr == total` holds | **YES, exactly.** 2898.0 = 214.0 + 2684.0, delta 0.0. Use `totalKilocalories` as `calories_out` | 2026-08-02 |
| 1 | Weight unit (kg / g) | **GRAMS.** `116699.0` = 116.7 kg. Divide by 1000 on ingest | 2026-08-02 |
| 1 | Metrics this watch reports | All of: stats, sleep, hrv, rhr, stress, spo2, respiration, steps, floors, body_battery, training_status, training_readiness, devices | 2026-08-02 |
| 1 | VO2 max source | **NOT `get_max_metrics` (returns `[]`).** It is at `training_status.mostRecentVO2Max.generic.vo2MaxPreciseValue` = 35.3 | 2026-08-02 |
| 1 | Readiness source | Garmin supplies it directly — `get_training_readiness` returns `score`, `level`, `acuteLoad`, `hrvWeeklyAverage`, `recoveryTime`. No need to compute a composite | 2026-08-02 |
| 1 | Weigh-in cadence | **Sparse and MANUAL.** Zero weigh-ins in the 3-day window; last was 2026-07-28, `sourceType: "MANUAL"`. See the note below — this affects the projection feature | 2026-08-02 |
| 1 | Activities in window | `[]` — endpoint healthy, simply no activities logged in 3 days. **Not** an unsupported metric | 2026-08-02 |
| 2 | Nutracheck writes to HealthKit | **YES — `Dietary Energy` present in the write list** | 2026-08-02 |
| 2 | Which nutrition types it writes | **All enabled:** Active Energy, Carbohydrates, Dietary Energy, Dietary Sugar, Fiber, Protein, Saturated Fat, Sodium, Total Fat, Water, Workouts. Macros are fully viable | 2026-08-02 |
| 2 | End-to-end proof (log 137 kcal, see it in Health) | *pending — permission granted is not the same as data written* | |
| 3 | Real export path | | |
| 3 | Automation name | | |
| 3 | Carbohydrates present | | |
| 3 | Energy units (kJ / kcal) | | |
| 3 | Timestamp format | | |
| 4 | Placeholder reads work in-container | | |

**Gate:** Phase 1b does not start until rows 1–3 are filled in. Row 4 can trail.

### Note — the weight projection needs weigh-ins to exist

Discovery found **no weigh-ins at all** in the sampled window; the only weight value
came from `previousDateWeight` (2026-07-28, entered manually). The design requires at
least 4 weigh-ins spanning 21 days before it will draw a trend line, and it returns
`None` rather than guessing when that is not met.

That threshold is correct and should not be lowered — a trend fitted to two manual
weigh-ins is noise presented as fact. But it does mean the Energy page's weight trend
and projected goal date stay blank until weigh-ins accumulate. Roughly weekly is the
practical minimum; more often is better, since Theil–Sen tolerates the day-to-day
noise that makes daily weighing feel useless.

Everything else on the Energy page — calories in, calories out, net, rolling average,
cumulative deficit — works without any weigh-ins.

### Note — Nutracheck also writes Active Energy and Workouts. Never ingest those.

Nutracheck's write list includes **Active Energy** and **Workouts**, and its own
description says it sends "daily nutrient and energy expenditure data". That is
Nutracheck's *own* estimate of calories burned, derived from its exercise diary.

Calories out comes from Garmin's `totalKilocalories` and from nowhere else. If the
nutrition reader ever ingested Active Energy from the export it would create a second,
competing calories-out figure — and any attempt to reconcile them would produce an
energy balance that is wrong in a way that looks plausible.

**The parser allow-lists the metrics it reads** rather than consuming everything in the
file. Dietary Energy, Carbohydrates, Protein, Total Fat, Saturated Fat, Dietary Sugar,
Fiber and Sodium are in. Active Energy, Workouts and Water are explicitly out.

### Note — carbohydrates: half the question is answered

Nutracheck **does** write `Carbohydrates` into HealthKit, so the data exists. Whether
Health Auto Export can *export* it is still open — carbohydrates is absent from the
vendor's published 34-metric nutrition list. HealthKit having the data does not mean
the exporter surfaces it.

This is still a Phase 0 item 3 check: run one export and grep the JSON. If it is
missing, `carbs_g` stays null from the folder source and can be filled by manual entry.

### Note — sodium, not salt

The write list confirms **Sodium**, matching HealthKit's native type. Nutracheck's own
UI reports salt. The design stores `sodium_mg` and derives salt for display via
`salt_g = sodium_mg × 2.5 / 1000`. Storing the sodium figure into a "salt" column would
understate it by 2.5×.

### Note — `previousDateWeight` is a useful fallback

The weigh-in endpoint returns `previousDateWeight` alongside the window. The ingester
should record it so "last known weight" is available even when the window is empty,
distinguishing "no weight ever" from "no weight recently".
