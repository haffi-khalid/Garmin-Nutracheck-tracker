"""Pure mappers: raw Garmin JSON -> model keyword arguments.

No I/O, no clock, no database. Every function takes a payload and returns a
plain dict, which is what makes them testable against the Phase 0 discovery
fixtures without touching the network.

Field paths here were read off real responses on 2026-08-02. Where the API
disagreed with the documentation, the API won.
"""

from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from typing import Any

# A weight outside this range after conversion is a unit error, not a person.
MIN_PLAUSIBLE_WEIGHT_KG = 30.0
MAX_PLAUSIBLE_WEIGHT_KG = 300.0

GRAMS_PER_KG = 1000.0


class UnitError(ValueError):
    """Raised when a converted value is outside any plausible range."""


def _dig(payload: Any, *path: str | int) -> Any:
    """Walk a nested structure, returning None instead of raising."""
    node = payload
    for key in path:
        if node is None:
            return None
        if isinstance(key, int):
            if not isinstance(node, list) or len(node) <= key:
                return None
            node = node[key]
        else:
            if not isinstance(node, dict):
                return None
            node = node.get(key)
    return node


def _parse_date(value: Any) -> date_type | None:
    """Parse Garmin's `calendarDate` ("YYYY-MM-DD").

    Deliberately does NOT go via a timestamp. calendarDate already expresses the
    user's local day; deriving it from a UTC instant would move late-night data
    to the previous day.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        return date_type.fromisoformat(value[:10])
    except ValueError:
        return None


def grams_to_kg(grams: float | int | None) -> float | None:
    """Garmin returns weight in GRAMS. Phase 0: 116699.0 == 116.7 kg.

    Range-checked after conversion, because the failure mode this guards against
    is silent: a gram value treated as kilograms does not crash anything, it just
    makes every weight chart and the goal-date projection quietly absurd.
    """
    if grams is None:
        return None
    kg = float(grams) / GRAMS_PER_KG
    if not (MIN_PLAUSIBLE_WEIGHT_KG <= kg <= MAX_PLAUSIBLE_WEIGHT_KG):
        raise UnitError(
            f"Weight {kg:.1f} kg (raw {grams}) is outside "
            f"{MIN_PLAUSIBLE_WEIGHT_KG}-{MAX_PLAUSIBLE_WEIGHT_KG} kg. "
            "Has the unit changed?"
        )
    return round(kg, 3)


def map_daily_summary(payload: dict[str, Any]) -> dict[str, Any] | None:
    """get_stats(date) -> daily_summary fields.

    This single call also supplies steps, distance, floors, intensity minutes,
    heart rate and stress, which is why get_steps_data, get_floors, get_rhr_day
    and get_stress_data are not called at all.
    """
    day = _parse_date(payload.get("calendarDate"))
    if day is None:
        return None
    return {
        "date": day,
        "total_calories_out_kcal": payload.get("totalKilocalories"),
        "active_kcal": payload.get("activeKilocalories"),
        "bmr_kcal": payload.get("bmrKilocalories"),
        "total_steps": payload.get("totalSteps"),
        "step_goal": payload.get("dailyStepGoal"),
        "total_distance_m": payload.get("totalDistanceMeters"),
        "floors_ascended": payload.get("floorsAscended"),
        "floors_descended": payload.get("floorsDescended"),
        "moderate_intensity_minutes": payload.get("moderateIntensityMinutes"),
        "vigorous_intensity_minutes": payload.get("vigorousIntensityMinutes"),
        "min_heart_rate": payload.get("minHeartRate"),
        "max_heart_rate": payload.get("maxHeartRate"),
        "resting_heart_rate": payload.get("restingHeartRate"),
        "avg_stress_level": payload.get("averageStressLevel"),
        "max_stress_level": payload.get("maxStressLevel"),
    }


def calorie_components_consistent(
    row: dict[str, Any], tolerance: float = 5.0
) -> bool | None:
    """Check total == active + bmr.

    Phase 0 verified this holds exactly (2898.0 == 214.0 + 2684.0). The check
    stays so that a change in Garmin's semantics surfaces on the day it happens
    rather than months later as an inexplicably wrong energy balance.

    Returns None when any component is missing -- absence is not a failure.
    """
    total = row.get("total_calories_out_kcal")
    active = row.get("active_kcal")
    bmr = row.get("bmr_kcal")
    if None in (total, active, bmr):
        return None
    return abs(float(total) - (float(active) + float(bmr))) <= tolerance


def map_sleep(payload: dict[str, Any]) -> dict[str, Any] | None:
    """get_sleep_data(date) -> sleep fields.

    Two non-obvious paths, both found by inspecting a real response:
      * score  -> dailySleepDTO.sleepScores.overall.value
      * HRV    -> TOP-level avgOvernightHrv, not inside dailySleepDTO
    """
    dto = payload.get("dailySleepDTO")
    if not isinstance(dto, dict):
        return None
    day = _parse_date(dto.get("calendarDate"))
    if day is None:
        return None
    return {
        "date": day,
        "sleep_time_seconds": dto.get("sleepTimeSeconds"),
        "nap_time_seconds": dto.get("napTimeSeconds"),
        "deep_seconds": dto.get("deepSleepSeconds"),
        "light_seconds": dto.get("lightSleepSeconds"),
        "rem_seconds": dto.get("remSleepSeconds"),
        "awake_seconds": dto.get("awakeSleepSeconds"),
        "awake_count": dto.get("awakeCount"),
        "restless_moments": payload.get("restlessMomentsCount"),
        "sleep_score": _dig(dto, "sleepScores", "overall", "value"),
        "sleep_score_qualifier": _dig(dto, "sleepScores", "overall", "qualifierKey"),
        "avg_spo2": dto.get("averageSpO2Value"),
        "lowest_spo2": dto.get("lowestSpO2Value"),
        "avg_respiration": dto.get("averageRespirationValue"),
        "avg_sleep_stress": dto.get("avgSleepStress"),
        "avg_heart_rate": dto.get("avgHeartRate"),
        "avg_overnight_hrv": payload.get("avgOvernightHrv"),
        "hrv_status": payload.get("hrvStatus"),
    }


def map_hrv(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """get_hrv_data(date).hrvSummary -> hrv fields. Returns None for no data."""
    summary = _dig(payload, "hrvSummary")
    if not isinstance(summary, dict):
        return None
    day = _parse_date(summary.get("calendarDate"))
    if day is None:
        return None
    return {
        "date": day,
        "last_night_avg": summary.get("lastNightAvg"),
        "last_night_5min_high": summary.get("lastNight5MinHigh"),
        "weekly_avg": summary.get("weeklyAvg"),
        "status": summary.get("status"),
        "baseline_low_upper": _dig(summary, "baseline", "lowUpper"),
        "baseline_balanced_low": _dig(summary, "baseline", "balancedLow"),
        "baseline_balanced_upper": _dig(summary, "baseline", "balancedUpper"),
    }


def map_training_status(
    status_payload: dict[str, Any] | None,
    readiness_payload: list[dict[str, Any]] | dict[str, Any] | None,
    fallback_date: date_type,
) -> dict[str, Any] | None:
    """Combine get_training_status() and get_training_readiness().

    VO2 max is at mostRecentVO2Max.generic.vo2MaxPreciseValue. get_max_metrics
    returns [] for this account and is not called.

    latestTrainingStatusData is keyed by device id, so the device entry is taken
    positionally rather than by a hard-coded id.
    """
    out: dict[str, Any] = {"date": fallback_date}
    found = False

    if isinstance(status_payload, dict):
        vo2 = _dig(status_payload, "mostRecentVO2Max", "generic", "vo2MaxPreciseValue")
        if vo2 is None:
            vo2 = _dig(status_payload, "mostRecentVO2Max", "generic", "vo2MaxValue")
        if vo2 is not None:
            out["vo2max"] = vo2
            found = True

        by_device = _dig(
            status_payload, "mostRecentTrainingStatus", "latestTrainingStatusData"
        )
        if isinstance(by_device, dict) and by_device:
            entry = next(iter(by_device.values()))
            if isinstance(entry, dict):
                out["training_status"] = entry.get("trainingStatus")
                out["weekly_training_load"] = entry.get("weeklyTrainingLoad")
                out["load_tunnel_min"] = entry.get("loadTunnelMin")
                out["load_tunnel_max"] = entry.get("loadTunnelMax")
                out["acute_training_load"] = _dig(
                    entry, "acuteTrainingLoadDTO", "acwrCurrent"
                )
                day = _parse_date(entry.get("calendarDate"))
                if day is not None:
                    out["date"] = day
                found = True

    readiness = readiness_payload
    if isinstance(readiness, list):
        readiness = readiness[0] if readiness else None
    if isinstance(readiness, dict):
        out["readiness_score"] = readiness.get("score")
        out["readiness_level"] = readiness.get("level")
        out["recovery_time_hours"] = readiness.get("recoveryTime")
        out["hrv_weekly_average"] = readiness.get("hrvWeeklyAverage")
        if out.get("acute_training_load") is None:
            out["acute_training_load"] = readiness.get("acuteLoad")
        day = _parse_date(readiness.get("calendarDate"))
        if day is not None:
            out["date"] = day
        found = True

    return out if found else None


def map_body_battery(payload: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """get_body_battery(start, end) -> per-day charged/drained/high/low.

    `bodyBatteryValuesArray` is a list of [timestamp_ms, level] pairs; high and
    low are derived from the level column.
    """
    if not isinstance(payload, list):
        return []
    rows: list[dict[str, Any]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        day = _parse_date(entry.get("date"))
        if day is None:
            continue
        levels = [
            pair[1]
            for pair in entry.get("bodyBatteryValuesArray") or []
            if isinstance(pair, list) and len(pair) > 1 and pair[1] is not None
        ]
        rows.append(
            {
                "date": day,
                "body_battery_charged": entry.get("charged"),
                "body_battery_drained": entry.get("drained"),
                "body_battery_high": max(levels) if levels else None,
                "body_battery_low": min(levels) if levels else None,
            }
        )
    return rows


def map_weigh_ins(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """get_weigh_ins(start, end) -> body_composition rows, weight in KILOGRAMS.

    Also emits `previousDateWeight` when present, flagged with
    `is_carried_forward=True`. Phase 0 found zero weigh-ins in a 3-day window,
    so without this the dashboard could not show a last-known weight at all.
    Carried-forward rows are excluded from trend fitting -- a line through
    repeated copies of one reading would manufacture a flat trend out of nothing.
    """
    if not isinstance(payload, dict):
        return []

    rows: list[dict[str, Any]] = []

    def emit(entry: dict[str, Any], carried: bool) -> None:
        day = _parse_date(entry.get("calendarDate"))
        if day is None or entry.get("weight") is None:
            return
        try:
            weight_kg = grams_to_kg(entry.get("weight"))
        except UnitError:
            return  # caller logs; a bad reading must not abort the run
        rows.append(
            {
                "date": day,
                "weight_kg": weight_kg,
                "bmi": entry.get("bmi"),
                "body_fat_pct": entry.get("bodyFat"),
                "body_water_pct": entry.get("bodyWater"),
                "bone_mass_kg": grams_to_kg_safe(entry.get("boneMass")),
                "muscle_mass_kg": grams_to_kg_safe(entry.get("muscleMass")),
                "source_type": entry.get("sourceType"),
                "is_carried_forward": carried,
            }
        )

    for summary in payload.get("dailyWeightSummaries") or []:
        if not isinstance(summary, dict):
            continue
        # Multiple weigh-ins in a day: take the earliest, so the value is
        # deterministic rather than depending on iteration order.
        metrics = summary.get("allWeightMetrics") or []
        chosen = None
        if isinstance(metrics, list) and metrics:
            chosen = min(
                (m for m in metrics if isinstance(m, dict)),
                key=lambda m: m.get("timestampGMT") or 0,
                default=None,
            )
        emit(chosen or summary.get("latestWeight") or summary, carried=False)

    previous = payload.get("previousDateWeight")
    if isinstance(previous, dict) and previous.get("weight") is not None:
        emit(previous, carried=True)

    return rows


def grams_to_kg_safe(grams: float | int | None) -> float | None:
    """Convert without range-checking, for masses that are legitimately small
    (bone mass, muscle mass) and would fail a bodyweight plausibility check."""
    if grams is None:
        return None
    return round(float(grams) / GRAMS_PER_KG, 3)


def map_activities(payload: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """get_activities_by_date(start, end) -> activity rows.

    An empty list is a legitimate result meaning "nothing logged", not a
    failure -- Phase 0 saw exactly that from a healthy endpoint. The caller
    records EMPTY rather than ERROR so the UI can tell the two apart.
    """
    if not isinstance(payload, list):
        return []
    rows: list[dict[str, Any]] = []
    for act in payload:
        if not isinstance(act, dict):
            continue
        activity_id = act.get("activityId")
        if activity_id is None:
            continue
        start_local = act.get("startTimeLocal")
        parsed_start: datetime | None = None
        day: date_type | None = None
        if isinstance(start_local, str):
            try:
                parsed_start = datetime.fromisoformat(start_local)
                day = parsed_start.date()
            except ValueError:
                day = _parse_date(start_local)
        if day is None:
            continue
        rows.append(
            {
                "garmin_activity_id": int(activity_id),
                "date": day,
                "start_time_local": parsed_start,
                "activity_type": _dig(act, "activityType", "typeKey"),
                "activity_name": act.get("activityName"),
                "duration_seconds": act.get("duration"),
                "distance_m": act.get("distance"),
                "calories": act.get("calories"),
                "avg_heart_rate": act.get("averageHR"),
                "max_heart_rate": act.get("maxHR"),
                "aerobic_training_effect": act.get("aerobicTrainingEffect"),
                "anaerobic_training_effect": act.get("anaerobicTrainingEffect"),
                "activity_training_load": act.get("activityTrainingLoad"),
            }
        )
    return rows
