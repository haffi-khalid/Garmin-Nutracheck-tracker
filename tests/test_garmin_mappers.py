"""Mapper tests against scrubbed real Garmin payloads.

These fixtures were captured from the live API in Phase 0 and scrubbed. They are
here to pin down the response *shapes* -- specifically the several places where
the real structure differed from the documentation, each of which would have
been silent corruption rather than an obvious failure.

No network access. Ever.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from garmin_console.sources.garmin_mappers import (
    UnitError,
    calorie_components_consistent,
    grams_to_kg,
    map_activities,
    map_body_battery,
    map_daily_summary,
    map_hrv,
    map_sleep,
    map_training_status,
    map_weigh_ins,
)

FIXTURES = Path(__file__).parent / "fixtures" / "garmin"
SAMPLE_DAY = "2026-07-30"


def load(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Weight units -- the bug Phase 0 actually caught
# ---------------------------------------------------------------------------


class TestWeightUnits:
    def test_garmin_grams_convert_to_kilograms(self):
        assert grams_to_kg(116699.0) == pytest.approx(116.699)

    def test_none_passes_through(self):
        assert grams_to_kg(None) is None

    def test_value_already_in_kg_is_rejected(self):
        """A raw 116.7 means someone removed the conversion. 0.1 kg is not a
        person, and this must fail loudly rather than plot a flat line at zero."""
        with pytest.raises(UnitError):
            grams_to_kg(116.7)

    def test_absurdly_large_value_is_rejected(self):
        with pytest.raises(UnitError):
            grams_to_kg(1_166_990.0)

    @pytest.mark.parametrize("kg", [30.0, 300.0])
    def test_plausible_bounds_are_inclusive(self, kg):
        assert grams_to_kg(kg * 1000) == pytest.approx(kg)


# ---------------------------------------------------------------------------
# Daily summary
# ---------------------------------------------------------------------------


class TestDailySummary:
    def test_maps_real_payload(self):
        row = map_daily_summary(load(f"stats__{SAMPLE_DAY}"))
        assert row is not None
        assert row["date"] == date(2026, 7, 30)
        assert row["total_calories_out_kcal"] is not None
        assert row["total_steps"] is not None

    def test_calorie_components_are_consistent(self):
        """total == active + bmr. Verified exactly in Phase 0 (delta 0.0).

        If this ever fails, Garmin changed its semantics and the energy balance
        is wrong -- which is why the assertion also runs at ingest time.
        """
        row = map_daily_summary(load(f"stats__{SAMPLE_DAY}"))
        assert calorie_components_consistent(row) is True

    def test_missing_components_give_none_not_false(self):
        """Absence is not inconsistency."""
        assert calorie_components_consistent({"total_calories_out_kcal": 100}) is None

    def test_inconsistent_components_detected(self):
        assert (
            calorie_components_consistent(
                {
                    "total_calories_out_kcal": 3000.0,
                    "active_kcal": 200.0,
                    "bmr_kcal": 1000.0,
                }
            )
            is False
        )

    def test_empty_payload_returns_none(self):
        assert map_daily_summary({}) is None


# ---------------------------------------------------------------------------
# Sleep -- two paths that documentation got wrong
# ---------------------------------------------------------------------------


class TestSleep:
    def test_score_comes_from_nested_sleep_scores(self):
        row = map_sleep(load(f"sleep__{SAMPLE_DAY}"))
        assert row is not None
        assert row["sleep_score"] is not None
        assert row["sleep_score_qualifier"] is not None

    def test_overnight_hrv_is_top_level_not_inside_dto(self):
        """avgOvernightHrv sits beside dailySleepDTO, not within it. Reading it
        from the DTO returns None and the Recovery page silently loses HRV."""
        payload = load(f"sleep__{SAMPLE_DAY}")
        assert "avgOvernightHrv" in payload
        assert "avgOvernightHrv" not in payload["dailySleepDTO"]
        assert map_sleep(payload)["avg_overnight_hrv"] is not None

    def test_sleep_stages_present(self):
        row = map_sleep(load(f"sleep__{SAMPLE_DAY}"))
        for field in ("deep_seconds", "light_seconds", "rem_seconds", "awake_seconds"):
            assert row[field] is not None

    def test_missing_dto_returns_none(self):
        assert map_sleep({}) is None
        assert map_sleep({"dailySleepDTO": None}) is None


# ---------------------------------------------------------------------------
# HRV
# ---------------------------------------------------------------------------


class TestHrv:
    def test_maps_summary(self):
        row = map_hrv(load(f"hrv__{SAMPLE_DAY}"))
        assert row is not None
        assert row["date"] == date(2026, 7, 30)
        assert row["last_night_avg"] is not None
        assert row["status"] is not None

    def test_none_payload_returns_none(self):
        """get_hrv_data is typed as returning None on days with no reading."""
        assert map_hrv(None) is None
        assert map_hrv({}) is None


# ---------------------------------------------------------------------------
# Training status -- VO2 max is not where the docs said
# ---------------------------------------------------------------------------


class TestTrainingStatus:
    def test_vo2max_comes_from_training_status_not_max_metrics(self):
        row = map_training_status(
            load(f"training_status__{SAMPLE_DAY}"),
            load(f"training_readiness__{SAMPLE_DAY}"),
            date(2026, 7, 30),
        )
        assert row is not None
        assert row["vo2max"] is not None

    def test_max_metrics_really_is_empty(self):
        """Guards the reason get_max_metrics was dropped from the ingest set."""
        assert load(f"max_metrics__{SAMPLE_DAY}") == []

    def test_readiness_supplied_by_garmin(self):
        row = map_training_status(
            None, load(f"training_readiness__{SAMPLE_DAY}"), date(2026, 7, 30)
        )
        assert row is not None
        assert row["readiness_score"] is not None
        assert row["readiness_level"] is not None

    def test_device_keyed_data_read_positionally(self):
        """latestTrainingStatusData is keyed by device id, so it must not be
        looked up by a hard-coded key."""
        row = map_training_status(
            load(f"training_status__{SAMPLE_DAY}"), None, date(2026, 7, 30)
        )
        assert row is not None
        assert row["training_status"] is not None

    def test_no_data_at_all_returns_none(self):
        assert map_training_status(None, None, date(2026, 7, 30)) is None
        assert map_training_status({}, [], date(2026, 7, 30)) is None


# ---------------------------------------------------------------------------
# Body battery
# ---------------------------------------------------------------------------


class TestBodyBattery:
    def test_high_and_low_derived_from_value_array(self):
        rows = map_body_battery(load("body_battery__range"))
        assert rows
        row = rows[0]
        assert row["body_battery_high"] >= row["body_battery_low"]

    def test_empty_and_none_are_safe(self):
        assert map_body_battery([]) == []
        assert map_body_battery(None) == []


# ---------------------------------------------------------------------------
# Weigh-ins -- sparse, manual, and in grams
# ---------------------------------------------------------------------------


class TestWeighIns:
    def test_previous_weight_is_carried_forward(self):
        """Phase 0 found zero weigh-ins in the window. Without carrying the
        previous reading forward there would be no weight to show at all."""
        rows = map_weigh_ins(load("weigh_ins__range"))
        assert rows
        carried = [r for r in rows if r["is_carried_forward"]]
        assert carried, "previousDateWeight should be emitted"
        assert 30 < carried[0]["weight_kg"] < 300, "must be kilograms, not grams"

    def test_source_type_preserved(self):
        rows = map_weigh_ins(load("weigh_ins__range"))
        assert any(r["source_type"] == "MANUAL" for r in rows)

    def test_implausible_weight_is_dropped_not_raised(self):
        """One bad reading must not abort an entire sync."""
        rows = map_weigh_ins(
            {"previousDateWeight": {"calendarDate": "2026-07-28", "weight": 5.0}}
        )
        assert rows == []

    def test_empty_and_none_are_safe(self):
        assert map_weigh_ins(None) == []
        assert map_weigh_ins({}) == []


# ---------------------------------------------------------------------------
# Activities -- empty is not an error
# ---------------------------------------------------------------------------


class TestActivities:
    def test_empty_list_is_a_valid_result(self):
        """Phase 0 saw [] from a healthy endpoint because nothing was logged.
        This must not be treated as a failure, and must not hide the page."""
        assert map_activities(load("activities__range")) == []

    def test_none_is_safe(self):
        assert map_activities(None) == []

    def test_maps_a_synthetic_activity(self):
        rows = map_activities(
            [
                {
                    "activityId": 987654321,
                    "startTimeLocal": "2026-07-29 07:15:00",
                    "activityType": {"typeKey": "running"},
                    "activityName": "Morning Run",
                    "duration": 1800.0,
                    "distance": 5000.0,
                    "calories": 410.0,
                    "averageHR": 142.0,
                }
            ]
        )
        assert len(rows) == 1
        assert rows[0]["date"] == date(2026, 7, 29)
        assert rows[0]["activity_type"] == "running"

    def test_activity_without_id_is_skipped(self):
        assert map_activities([{"startTimeLocal": "2026-07-29 07:15:00"}]) == []
