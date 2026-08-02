"""Database models, written against real Garmin payloads from Phase 0 discovery.

Field names and units here are what the API actually returned on 2026-08-02, not
what the documentation claims. Two of those differed and both would have been
silent corruption rather than crashes:

  * Weight arrives in GRAMS (116699.0 == 116.7 kg). Converted on ingest.
  * VO2 max is NOT in get_max_metrics (which returns []). It lives under
    training_status.mostRecentVO2Max.generic.vo2MaxPreciseValue.

Conventions, applied throughout:
  * Every timestamp column is TIMESTAMP WITH TIME ZONE.
  * Every day key is DATE, treated as an opaque local calendar day. Garmin's
    `calendarDate` already expresses the user's local day; re-deriving it from a
    UTC timestamp would move late-night data to the wrong day.
  * Nothing is coerced to zero. NULL means "no data" and is never conflated with
    a genuine zero.
"""

from __future__ import annotations

import enum
from datetime import date as date_type
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Sync bookkeeping
# ---------------------------------------------------------------------------


class SyncTrigger(str, enum.Enum):
    MANUAL = "manual"
    CRON = "cron"
    STARTUP = "startup"
    REQUESTED = "requested"


class SyncStatus(str, enum.Enum):
    REQUESTED = "requested"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"


class StepStatus(str, enum.Enum):
    OK = "ok"
    EMPTY = "empty"  # endpoint healthy, genuinely no data
    ERROR = "error"  # endpoint failed -- NOT the same as EMPTY
    SKIPPED = "skipped"


class SyncRun(Base):
    """One ingest invocation. Doubles as the refresh work queue.

    `web` inserts a row with status REQUESTED and returns immediately;
    `ingest sync --drain` consumes pending rows before its own window. That is
    how the Refresh button starts work without `web` ever calling Garmin or
    needing the Docker socket.
    """

    __tablename__ = "sync_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trigger: Mapped[SyncTrigger] = mapped_column(
        Enum(SyncTrigger, name="sync_trigger"), nullable=False
    )
    status: Mapped[SyncStatus] = mapped_column(
        Enum(SyncStatus, name="sync_status"), nullable=False
    )
    requested_window_days: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    steps: Mapped[list[SyncRunStep]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )


class SyncRunStep(Base):
    """One endpoint call within a run.

    Exists so the UI can tell "your watch does not report this" (EMPTY) from
    "this endpoint failed" (ERROR). Phase 0 proved the distinction is real: the
    activities endpoint returned [] from a perfectly healthy call simply because
    nothing had been logged. Without this table the Training page would hide
    itself and look broken.
    """

    __tablename__ = "sync_run_step"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sync_run_id: Mapped[int] = mapped_column(
        ForeignKey("sync_run.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(64), nullable=False)
    target_date: Mapped[date_type | None] = mapped_column(Date)
    status: Mapped[StepStatus] = mapped_column(
        Enum(StepStatus, name="step_status"), nullable=False
    )
    http_status: Mapped[int | None] = mapped_column(Integer)
    rows_written: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(Text)

    run: Mapped[SyncRun] = relationship(back_populates="steps")


class AuthState(Base):
    """The circuit breaker. Single row, id == 1.

    Garmin's SSO rate limit is per-ACCOUNT, not per-IP, and lockouts have been
    observed to last 48+ hours -- locking the user out of the Garmin website and
    phone app too. When an auth failure or 429 occurs, `blocked_until` is set and
    every subsequent sync exits immediately WITHOUT any network call until it
    passes. This is the most important defensive code in the project.
    """

    __tablename__ = "auth_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure_reason: Mapped[str | None] = mapped_column(Text)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------------------
# Garmin metrics
# ---------------------------------------------------------------------------


class DailySummary(Base):
    """From get_stats(). Phase 0 confirmed this one call covers what four
    separate endpoints would otherwise supply -- steps, distance, floors,
    intensity minutes, heart rate and every stress field -- so get_steps_data,
    get_floors, get_rhr_day and get_stress_data are not called at all. Fewer
    requests per day is also less rate-limit exposure.
    """

    __tablename__ = "daily_summary"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)

    # Energy. Phase 0 verified total == active + bmr exactly (delta 0.0).
    # `total_calories_out_kcal` is THE calories-out figure. activity.calories is
    # never summed into the energy balance -- it already includes resting
    # expenditure for its period and would double-count against bmr.
    total_calories_out_kcal: Mapped[float | None] = mapped_column(Float)
    active_kcal: Mapped[float | None] = mapped_column(Float)
    bmr_kcal: Mapped[float | None] = mapped_column(Float)

    total_steps: Mapped[int | None] = mapped_column(Integer)
    step_goal: Mapped[int | None] = mapped_column(Integer)
    total_distance_m: Mapped[int | None] = mapped_column(Integer)
    floors_ascended: Mapped[float | None] = mapped_column(Float)
    floors_descended: Mapped[float | None] = mapped_column(Float)

    moderate_intensity_minutes: Mapped[int | None] = mapped_column(Integer)
    vigorous_intensity_minutes: Mapped[int | None] = mapped_column(Integer)

    min_heart_rate: Mapped[int | None] = mapped_column(Integer)
    max_heart_rate: Mapped[int | None] = mapped_column(Integer)
    resting_heart_rate: Mapped[int | None] = mapped_column(Integer)

    avg_stress_level: Mapped[int | None] = mapped_column(Integer)
    max_stress_level: Mapped[int | None] = mapped_column(Integer)

    # From get_body_battery() -- a separate range endpoint.
    body_battery_charged: Mapped[int | None] = mapped_column(Integer)
    body_battery_drained: Mapped[int | None] = mapped_column(Integer)
    body_battery_high: Mapped[int | None] = mapped_column(Integer)
    body_battery_low: Mapped[int | None] = mapped_column(Integer)

    # True while `date` is the current local day. Garmin's totals accrue through
    # the day, so a provisional row must never overwrite a finalised past day and
    # must be excluded from rolling averages and cumulative deficits.
    is_provisional: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Sleep(Base):
    """From get_sleep_data(). Note the two awkward paths Phase 0 uncovered:
    the score is at dailySleepDTO.sleepScores.overall.value, and overnight HRV
    is at the payload's TOP level as `avgOvernightHrv`, not inside dailySleepDTO.
    """

    __tablename__ = "sleep"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    sleep_time_seconds: Mapped[int | None] = mapped_column(Integer)
    nap_time_seconds: Mapped[int | None] = mapped_column(Integer)
    deep_seconds: Mapped[int | None] = mapped_column(Integer)
    light_seconds: Mapped[int | None] = mapped_column(Integer)
    rem_seconds: Mapped[int | None] = mapped_column(Integer)
    awake_seconds: Mapped[int | None] = mapped_column(Integer)
    awake_count: Mapped[int | None] = mapped_column(Integer)
    restless_moments: Mapped[int | None] = mapped_column(Integer)

    sleep_score: Mapped[int | None] = mapped_column(Integer)
    sleep_score_qualifier: Mapped[str | None] = mapped_column(String(24))

    avg_spo2: Mapped[float | None] = mapped_column(Float)
    lowest_spo2: Mapped[int | None] = mapped_column(Integer)
    avg_respiration: Mapped[float | None] = mapped_column(Float)
    avg_sleep_stress: Mapped[float | None] = mapped_column(Float)
    avg_heart_rate: Mapped[float | None] = mapped_column(Float)
    avg_overnight_hrv: Mapped[float | None] = mapped_column(Float)
    hrv_status: Mapped[str | None] = mapped_column(String(24))

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Hrv(Base):
    """From get_hrv_data().hrvSummary."""

    __tablename__ = "hrv"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    last_night_avg: Mapped[int | None] = mapped_column(Integer)
    last_night_5min_high: Mapped[int | None] = mapped_column(Integer)
    weekly_avg: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(String(24))
    baseline_low_upper: Mapped[float | None] = mapped_column(Float)
    baseline_balanced_low: Mapped[float | None] = mapped_column(Float)
    baseline_balanced_upper: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BodyComposition(Base):
    """Weight and body composition.

    WEIGHT IS STORED IN KILOGRAMS. Garmin returns grams; the mapper divides by
    1000 and rejects anything outside 30-300 kg after conversion.

    Phase 0 found weigh-ins are sparse and manually entered, with none in a
    3-day window. `is_carried_forward` marks a row derived from the endpoint's
    `previousDateWeight` rather than an actual weigh-in on that date, so the
    trend calculation can ignore carried-forward values -- fitting a line
    through repeated copies of one reading would manufacture a flat trend out of
    no data.
    """

    __tablename__ = "body_composition"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    weight_kg: Mapped[float | None] = mapped_column(Float)
    bmi: Mapped[float | None] = mapped_column(Float)
    body_fat_pct: Mapped[float | None] = mapped_column(Float)
    body_water_pct: Mapped[float | None] = mapped_column(Float)
    bone_mass_kg: Mapped[float | None] = mapped_column(Float)
    muscle_mass_kg: Mapped[float | None] = mapped_column(Float)
    source_type: Mapped[str | None] = mapped_column(String(24))
    is_carried_forward: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Activity(Base):
    """From get_activities_by_date(). Keyed on Garmin's own activity id."""

    __tablename__ = "activity"

    garmin_activity_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    date: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    start_time_local: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    activity_type: Mapped[str | None] = mapped_column(String(48))
    activity_name: Mapped[str | None] = mapped_column(String(255))
    duration_seconds: Mapped[float | None] = mapped_column(Float)
    distance_m: Mapped[float | None] = mapped_column(Float)
    # Informational only. NEVER summed into the energy balance.
    calories: Mapped[float | None] = mapped_column(Float)
    avg_heart_rate: Mapped[float | None] = mapped_column(Float)
    max_heart_rate: Mapped[float | None] = mapped_column(Float)
    aerobic_training_effect: Mapped[float | None] = mapped_column(Float)
    anaerobic_training_effect: Mapped[float | None] = mapped_column(Float)
    activity_training_load: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TrainingStatus(Base):
    """From get_training_status() and get_training_readiness().

    VO2 max comes from training_status.mostRecentVO2Max.generic, NOT from
    get_max_metrics -- Phase 0 found that endpoint returns [] for this account.

    Readiness comes straight from Garmin rather than being computed from HRV,
    sleep and body battery: get_training_readiness supplies score, level,
    acuteLoad and recoveryTime directly, which is less code and matches what the
    watch itself displays.
    """

    __tablename__ = "training_status"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    vo2max: Mapped[float | None] = mapped_column(Float)
    # Garmin returns a numeric code here, not a label -- a live sync produced
    # "5". The raw value is stored as-is; translating codes to names ("Productive",
    # "Maintaining", ...) is a display concern for the Training page, and the
    # mapping should be built from observed values rather than guessed.
    training_status: Mapped[str | None] = mapped_column(String(48))
    weekly_training_load: Mapped[float | None] = mapped_column(Float)
    load_tunnel_min: Mapped[float | None] = mapped_column(Float)
    load_tunnel_max: Mapped[float | None] = mapped_column(Float)
    acute_training_load: Mapped[float | None] = mapped_column(Float)

    readiness_score: Mapped[int | None] = mapped_column(Integer)
    readiness_level: Mapped[str | None] = mapped_column(String(24))
    recovery_time_hours: Mapped[float | None] = mapped_column(Float)
    hrv_weekly_average: Mapped[float | None] = mapped_column(Float)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ---------------------------------------------------------------------------
# Nutrition (Phase 2 -- schema defined now so migrations stay linear)
# ---------------------------------------------------------------------------


class NutritionSource(str, enum.Enum):
    FOLDER = "folder"
    MANUAL = "manual"


class NutritionSample(Base):
    """Raw per-sample quantities from the Health Auto Export files.

    Source of truth for the folder path. Daily totals are derived by summing
    these rather than by overwriting a daily row, which is what makes partial
    exports safe: a breakfast-only file written at 11:00 cannot clobber the
    complete day written at 22:00 regardless of the order files are scanned in.
    """

    __tablename__ = "nutrition_sample"
    __table_args__ = (
        UniqueConstraint("date", "metric", "sample_ts", name="uq_nutrition_sample"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    metric: Mapped[str] = mapped_column(String(32), nullable=False)
    sample_ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # Canonical units: kcal for energy, g for macros, mg for sodium.
    qty: Mapped[float] = mapped_column(Float, nullable=False)
    source_file: Mapped[str | None] = mapped_column(Text)


class NutritionDay(Base):
    """Daily nutrition totals.

    Precedence is row-level: a manual entry replaces the whole day and sets
    `overridden_at`. A missing row means "no data"; calories_in_kcal == 0 means
    "logged as zero". These are never conflated.

    Sodium is stored, not salt -- HealthKit's native type is sodium in mg, which
    Phase 0 confirmed against Nutracheck's write list. Salt is derived for
    display as sodium_mg * 2.5 / 1000; storing sodium into a "salt" column would
    understate it by 2.5x.
    """

    __tablename__ = "nutrition_day"

    date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    calories_in_kcal: Mapped[float | None] = mapped_column(Float)
    protein_g: Mapped[float | None] = mapped_column(Float)
    # Nullable on purpose: Nutracheck writes carbohydrates to HealthKit, but it
    # is absent from Health Auto Export's published metric list. No UI element
    # may require it.
    carbs_g: Mapped[float | None] = mapped_column(Float)
    fat_g: Mapped[float | None] = mapped_column(Float)
    sat_fat_g: Mapped[float | None] = mapped_column(Float)
    sugar_g: Mapped[float | None] = mapped_column(Float)
    sodium_mg: Mapped[float | None] = mapped_column(Float)
    fibre_g: Mapped[float | None] = mapped_column(Float)

    source: Mapped[NutritionSource] = mapped_column(
        Enum(NutritionSource, name="nutrition_source"), nullable=False
    )
    # False for a day still accruing. Partial days are excluded from rolling
    # averages and cumulative deficits, and shown as partial rather than as a
    # fast -- otherwise a phone that stayed locked looks like a 2,500 kcal
    # deficit.
    is_complete: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    overridden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class NutritionFile(Base):
    """Ledger of processed export files.

    The iCloud folder is mounted read-only and is never written to. Creating
    processed/ and rejected/ folders inside a synced directory would upload them
    to Apple, sync them back to the phone, and fight the exporter's own file
    regeneration. Tracking state here instead is idempotent, survives container
    recreation, and gives the UI a "why was this rejected" view for free.
    """

    __tablename__ = "nutrition_file"

    relative_path: Mapped[str] = mapped_column(Text, primary_key=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime_ns: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
