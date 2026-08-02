"""Energy domain tests.

This is the headline feature and the place where a wrong answer is most likely
to look plausible, so the awkward cases get as much attention as the happy path:
missing days, partial days, sparse weigh-ins, outliers, and every way the
projection can produce nonsense.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from garmin_console.domain.energy import (
    KCAL_PER_KG,
    Coverage,
    DayRecord,
    ProjectionReason,
    WeightReading,
    average_daily_net,
    cumulative_deficit,
    deficit_implied_rate_kg_week,
    project_goal_date,
    rolling_average_net,
    theil_sen_slope,
    weight_trend,
)

TODAY = date(2026, 8, 2)


def day(offset: int, *, cin: float | None = 2000, cout: float | None = 2500,
        provisional: bool = False, complete: bool = True) -> DayRecord:
    return DayRecord(
        date=TODAY - timedelta(days=offset),
        calories_in=cin,
        calories_out=cout,
        is_provisional=provisional,
        nutrition_complete=complete,
    )


# ---------------------------------------------------------------------------
# Daily net
# ---------------------------------------------------------------------------


class TestDailyNet:
    def test_deficit_is_negative(self):
        assert day(1, cin=2000, cout=2500).net == -500

    def test_surplus_is_positive(self):
        assert day(1, cin=3000, cout=2500).net == 500

    def test_missing_intake_gives_none_not_a_deficit(self):
        """The single most consequential rule in the module. Treating a missing
        day as zero calories invents a ~2,500 kcal deficit out of nothing."""
        assert day(1, cin=None).net is None

    def test_missing_expenditure_gives_none(self):
        assert day(1, cout=None).net is None


class TestUsability:
    def test_complete_day_is_usable(self):
        assert day(1).is_usable is True

    def test_provisional_day_is_not_usable(self):
        """Garmin's totals accrue through the day; live data showed today's BMR
        at 2059 against 2684 for a full day."""
        assert day(0, provisional=True).is_usable is False

    def test_partial_nutrition_day_is_not_usable(self):
        """Worse than missing: a breakfast-only export looks like a valid 600
        kcal day."""
        assert day(1, cin=600, complete=False).is_usable is False


# ---------------------------------------------------------------------------
# Rolling average
# ---------------------------------------------------------------------------


class TestRollingAverage:
    def test_full_window_averages(self):
        records = [day(i, cin=2000, cout=2500) for i in range(10)]
        result = rolling_average_net(records, window=7, min_coverage_days=5)
        assert result[-1][1] == pytest.approx(-500)

    def test_sparse_window_returns_none_not_a_dip(self):
        """With 2 of 7 days logged, dividing by 7 would render as a collapse
        toward zero exactly when logging stopped."""
        records = [day(i, cin=None if i > 1 else 2000) for i in range(7)]
        result = rolling_average_net(records, window=7, min_coverage_days=5)
        assert result[-1][1] is None

    def test_averages_over_present_days_only(self):
        records = [day(i, cin=2000 if i < 5 else None) for i in range(7)]
        result = rolling_average_net(records, window=7, min_coverage_days=5)
        assert result[-1][1] == pytest.approx(-500)

    def test_provisional_day_excluded(self):
        records = [day(i) for i in range(1, 8)] + [day(0, cin=300, provisional=True)]
        result = rolling_average_net(records, window=7, min_coverage_days=5)
        assert result[-1][1] == pytest.approx(-500)

    def test_empty_input(self):
        assert rolling_average_net([]) == []

    def test_single_record(self):
        result = rolling_average_net([day(0)], window=7, min_coverage_days=5)
        assert result == [(TODAY, None)]

    def test_output_is_date_ordered(self):
        records = [day(3), day(1), day(2)]
        dates = [d for d, _ in rolling_average_net(records)]
        assert dates == sorted(dates)


# ---------------------------------------------------------------------------
# Cumulative deficit
# ---------------------------------------------------------------------------


class TestCumulativeDeficit:
    def test_sums_usable_days(self):
        result = cumulative_deficit([day(i) for i in range(10)])
        assert result.deficit_kcal == pytest.approx(-5000)
        assert result.coverage == Coverage(10, 10)

    def test_missing_days_excluded_and_reported(self):
        """The bug this prevents: 12 unlogged days silently adding ~30,000 kcal
        (about 3.9 kg) of phantom deficit."""
        records = [day(i, cin=2000 if i < 5 else None) for i in range(10)]
        result = cumulative_deficit(records)
        assert result.deficit_kcal == pytest.approx(-2500)
        assert result.coverage.days_counted == 5
        assert result.coverage.days_total == 10

    def test_coverage_fraction(self):
        records = [day(i, cin=2000 if i < 5 else None) for i in range(10)]
        assert cumulative_deficit(records).coverage.fraction == 0.5

    def test_implied_kg_from_deficit(self):
        result = cumulative_deficit([day(i) for i in range(10)])
        assert result.implied_kg == pytest.approx(5000 / KCAL_PER_KG)

    def test_empty_input_is_zero_not_an_error(self):
        result = cumulative_deficit([])
        assert result.deficit_kcal == 0
        assert result.coverage.fraction == 0.0


class TestAverageDailyNet:
    def test_ignores_unusable(self):
        records = [day(1), day(2), day(3, cin=None)]
        assert average_daily_net(records) == pytest.approx(-500)

    def test_none_when_nothing_usable(self):
        assert average_daily_net([day(1, cin=None)]) is None
        assert average_daily_net([]) is None


# ---------------------------------------------------------------------------
# Theil-Sen
# ---------------------------------------------------------------------------


class TestTheilSen:
    def test_perfect_line(self):
        points = [(float(i), 2.0 * i + 5) for i in range(5)]
        assert theil_sen_slope(points) == pytest.approx(2.0)

    def test_resists_a_single_outlier(self):
        """One clothed weigh-in should not move the trend much. OLS on this data
        is dragged roughly five times further."""
        points = [(float(i), 100.0 - 0.1 * i) for i in range(10)]
        points[5] = (5.0, 105.0)  # +5 kg spike
        assert theil_sen_slope(points) == pytest.approx(-0.1, abs=0.03)

    def test_needs_two_points(self):
        assert theil_sen_slope([(1.0, 2.0)]) is None
        assert theil_sen_slope([]) is None

    def test_identical_x_values_do_not_divide_by_zero(self):
        assert theil_sen_slope([(1.0, 2.0), (1.0, 3.0)]) is None


# ---------------------------------------------------------------------------
# Weight trend
# ---------------------------------------------------------------------------


def weights(n: int, *, step_days: int = 7, start_kg: float = 100.0,
            per_reading: float = -0.5, carried: bool = False) -> list[WeightReading]:
    return [
        WeightReading(
            date=TODAY - timedelta(days=step_days * (n - 1 - i)),
            weight_kg=start_kg + per_reading * i,
            is_carried_forward=carried,
        )
        for i in range(n)
    ]


class TestWeightTrend:
    def test_fits_weekly_readings(self):
        trend = weight_trend(weights(6))
        assert trend is not None
        assert trend.kg_per_week == pytest.approx(-0.5, abs=0.01)
        assert trend.n_readings == 6

    def test_too_few_readings_returns_none(self):
        """Your account currently has one weigh-in. A line through it is not a
        trend, and drawing one would be worse than drawing nothing."""
        assert weight_trend(weights(3)) is None

    def test_span_too_short_returns_none(self):
        """Four readings inside a week is daily noise, not a trend."""
        assert weight_trend(weights(4, step_days=2)) is None

    def test_carried_forward_readings_excluded(self):
        """These are copies of one real weigh-in. Including them would produce a
        confident flat trend from a single measurement."""
        assert weight_trend(weights(6, carried=True)) is None

    def test_regresses_on_dates_not_row_index(self):
        """Index-based regression compresses gaps: with weekly weigh-ins the
        slope comes out about 7x too steep."""
        trend = weight_trend(weights(6, step_days=7, per_reading=-0.5))
        assert trend is not None
        assert abs(trend.kg_per_week) < 1.0  # ~0.5, not ~3.5

    def test_multiple_readings_same_day_take_earliest(self):
        readings = weights(5)
        readings.append(WeightReading(date=readings[0].date, weight_kg=999.0))
        trend = weight_trend(readings)
        assert trend is not None
        assert trend.n_readings == 5

    def test_empty_input(self):
        assert weight_trend([]) is None


# ---------------------------------------------------------------------------
# Projection -- every way it can go wrong
# ---------------------------------------------------------------------------


class TestProjection:
    def test_projects_a_sensible_date(self):
        trend = weight_trend(weights(8, per_reading=-0.5))
        result = project_goal_date(96.5, 94.0, trend, TODAY)
        assert result.ok
        assert result.date > TODAY
        assert result.reason is ProjectionReason.OK

    def test_no_target_set(self):
        trend = weight_trend(weights(8))
        assert project_goal_date(100.0, None, trend, TODAY).reason is (
            ProjectionReason.NO_TARGET
        )

    def test_no_trend_available(self):
        """The current real state: one weigh-in, so no projection."""
        assert project_goal_date(100.0, 90.0, None, TODAY).reason is (
            ProjectionReason.NO_TREND
        )

    def test_target_already_reached(self):
        trend = weight_trend(weights(8))
        assert project_goal_date(90.0, 90.0, trend, TODAY).reason is (
            ProjectionReason.TARGET_REACHED
        )

    def test_gaining_while_trying_to_lose(self):
        """Naive arithmetic yields a negative day count and a goal date in the
        past, which would be rendered as fact."""
        trend = weight_trend(weights(8, per_reading=+0.5))
        result = project_goal_date(100.0, 90.0, trend, TODAY)
        assert result.reason is ProjectionReason.WRONG_DIRECTION
        assert result.date is None

    def test_no_change_does_not_divide_by_zero(self):
        trend = weight_trend(weights(8, per_reading=0.0))
        result = project_goal_date(100.0, 90.0, trend, TODAY)
        assert result.date is None
        assert result.reason is ProjectionReason.NO_PROGRESS

    def test_imperceptible_rate_rejected(self):
        """0.007 kg/week is noise. Naively it projects to roughly the year 2193."""
        trend = weight_trend(weights(8, per_reading=-0.001))
        result = project_goal_date(100.0, 90.0, trend, TODAY)
        assert result.reason is ProjectionReason.IMPLAUSIBLE_RATE

    def test_absurdly_fast_rate_rejected(self):
        trend = weight_trend(weights(8, per_reading=-3.0))
        result = project_goal_date(100.0, 90.0, trend, TODAY)
        assert result.reason is ProjectionReason.IMPLAUSIBLE_RATE

    def test_beyond_two_years_refused(self):
        trend = weight_trend(weights(8, per_reading=-0.15))
        result = project_goal_date(150.0, 90.0, trend, TODAY)
        assert result.reason is ProjectionReason.TOO_FAR
        assert result.days is not None and result.days > 730

    def test_gaining_toward_a_higher_target_is_valid(self):
        trend = weight_trend(weights(8, start_kg=60.0, per_reading=+0.4))
        result = project_goal_date(62.8, 65.0, trend, TODAY)
        assert result.ok

    def test_missing_current_weight(self):
        trend = weight_trend(weights(8))
        assert project_goal_date(None, 90.0, trend, TODAY).reason is (
            ProjectionReason.NO_TARGET
        )


class TestDeficitImpliedRate:
    def test_deficit_converts_to_weekly_rate(self):
        assert deficit_implied_rate_kg_week(-500) == pytest.approx(
            -500 * 7 / KCAL_PER_KG
        )

    def test_none_in_none_out(self):
        assert deficit_implied_rate_kg_week(None) is None
