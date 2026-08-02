"""Energy balance, weight trend and goal projection.

PURE. No database, no network, no clock. Dates and "today" are passed in. That
is what makes every branch below directly testable, and it is why the awkward
cases get handled properly rather than being papered over at the query layer.

Three rules run through the whole module:

1. `None` is never coerced to zero. A day with no food logged is not a day with
   zero calories. Coercing them would manufacture a ~2,500 kcal phantom deficit
   for every day the phone stayed locked, and the cumulative figure -- the one a
   user actually acts on -- would drift further from reality the longer the app
   ran.

2. Partial days are excluded, not included-and-hoped-for. Garmin's totals accrue
   through the current day, and a nutrition export written at 11:00 has only
   breakfast in it. Both are visible in live data.

3. Every function that cannot produce an honest answer returns `None` with a
   reason, rather than a number that looks authoritative. A projection built on
   two weigh-ins is not a projection.
"""

from __future__ import annotations

import enum
import statistics
from dataclasses import dataclass
from datetime import date as date_type
from datetime import timedelta

# The Wishnofsky rule (1958). It ignores the fall in energy expenditure as
# weight drops and so overestimates loss over long horizons; the UI says so
# rather than presenting the projection as precise.
KCAL_PER_KG = 7700.0

# Beyond this, extrapolation is fiction.
MAX_PROJECTION_DAYS = 730

# Plausible sustained rates of change, kg/week. Outside this band the input is
# noise rather than a trend.
MIN_PLAUSIBLE_RATE_KG_WEEK = 0.1
MAX_PLAUSIBLE_RATE_KG_WEEK = 1.5

MIN_TREND_SPAN_DAYS = 21


@dataclass(frozen=True)
class DayRecord:
    """One day of energy data. `calories_in` is None when nothing was logged."""

    date: date_type
    calories_out: float | None = None
    calories_in: float | None = None
    is_provisional: bool = False  # Garmin's day still accruing
    nutrition_complete: bool = False  # export covers the whole day

    @property
    def is_usable(self) -> bool:
        """Usable for aggregates: complete on both sides."""
        return (
            not self.is_provisional
            and self.calories_out is not None
            and self.calories_in is not None
            and self.nutrition_complete
        )

    @property
    def net(self) -> float | None:
        """calories_in - calories_out. Negative is a deficit."""
        if self.calories_in is None or self.calories_out is None:
            return None
        return self.calories_in - self.calories_out


@dataclass(frozen=True)
class WeightReading:
    date: date_type
    weight_kg: float
    is_carried_forward: bool = False


@dataclass(frozen=True)
class Coverage:
    """How much of a window actually had data. Always shown beside a figure so
    "-18,400 kcal" cannot be mistaken for a complete picture."""

    days_counted: int
    days_total: int

    @property
    def fraction(self) -> float:
        return self.days_counted / self.days_total if self.days_total else 0.0


@dataclass(frozen=True)
class CumulativeDeficit:
    deficit_kcal: float
    coverage: Coverage

    @property
    def implied_kg(self) -> float:
        """Weight change implied by the logged deficit alone."""
        return -self.deficit_kcal / KCAL_PER_KG


@dataclass(frozen=True)
class WeightTrend:
    slope_kg_per_day: float
    intercept_kg: float
    first_date: date_type
    last_date: date_type
    n_readings: int

    @property
    def kg_per_week(self) -> float:
        return self.slope_kg_per_day * 7

    def predict(self, on: date_type) -> float:
        return self.intercept_kg + self.slope_kg_per_day * on.toordinal()


class ProjectionReason(str, enum.Enum):
    OK = "ok"
    NO_TARGET = "no_target"
    NO_TREND = "no_trend"
    TARGET_REACHED = "target_reached"
    NO_PROGRESS = "no_progress"
    WRONG_DIRECTION = "wrong_direction"
    IMPLAUSIBLE_RATE = "implausible_rate"
    TOO_FAR = "too_far"


@dataclass(frozen=True)
class ProjectionResult:
    date: date_type | None
    reason: ProjectionReason
    days: int | None = None
    kg_per_week: float | None = None

    @property
    def ok(self) -> bool:
        return self.date is not None


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


def rolling_average_net(
    records: list[DayRecord],
    window: int = 7,
    min_coverage_days: int = 5,
) -> list[tuple[date_type, float | None]]:
    """Trailing rolling average of daily net energy.

    Returns None for a window with too little data rather than dividing by the
    window length. Dividing a 3-day sum by 7 does not produce a small average --
    it produces a wrong one, and on a chart it reads as a dramatic dip toward
    zero exactly when the user stopped logging.
    """
    if not records:
        return []
    ordered = sorted(records, key=lambda r: r.date)
    out: list[tuple[date_type, float | None]] = []
    for i, record in enumerate(ordered):
        window_slice = ordered[max(0, i - window + 1) : i + 1]
        nets = [r.net for r in window_slice if r.is_usable and r.net is not None]
        out.append(
            (record.date, statistics.fmean(nets) if len(nets) >= min_coverage_days else None)
        )
    return out


def cumulative_deficit(records: list[DayRecord]) -> CumulativeDeficit:
    """Total energy balance over the usable days only.

    Returns coverage alongside, because the denominator is the difference
    between a real figure and a misleading one.
    """
    usable = [r for r in records if r.is_usable and r.net is not None]
    total = sum(r.net for r in usable if r.net is not None)
    return CumulativeDeficit(
        deficit_kcal=float(total),
        coverage=Coverage(days_counted=len(usable), days_total=len(records)),
    )


def average_daily_net(records: list[DayRecord]) -> float | None:
    usable = [r.net for r in records if r.is_usable and r.net is not None]
    return statistics.fmean(usable) if usable else None


# ---------------------------------------------------------------------------
# Weight trend
# ---------------------------------------------------------------------------


def theil_sen_slope(points: list[tuple[float, float]]) -> float | None:
    """Median of all pairwise slopes.

    Chosen over ordinary least squares deliberately. With ~12 sparse weigh-ins,
    a single clothed or post-meal reading has enough leverage under OLS to shift
    the slope by ~0.1 kg/week, which moves the projected goal date by months.
    Theil-Sen has a ~29% breakdown point, so one bad reading in four changes
    almost nothing.
    """
    if len(points) < 2:
        return None
    slopes = [
        (y2 - y1) / (x2 - x1)
        for i, (x1, y1) in enumerate(points)
        for (x2, y2) in points[i + 1 :]
        if x2 != x1
    ]
    return statistics.median(slopes) if slopes else None


def weight_trend(
    readings: list[WeightReading],
    min_readings: int = 4,
    min_span_days: int = MIN_TREND_SPAN_DAYS,
) -> WeightTrend | None:
    """Fit a robust trend, or return None and draw nothing.

    Carried-forward readings are excluded. They are copies of one real weigh-in
    repeated across days with no data, and fitting through them would
    manufacture a confident flat trend out of a single measurement.

    Regression is on `date.toordinal()`, not row index. With weekly weigh-ins,
    regressing on index compresses the gaps and yields a slope about 7x too
    steep -- which then feeds the projection.
    """
    real = [r for r in readings if not r.is_carried_forward]
    if len(real) < min_readings:
        return None

    by_date: dict[date_type, float] = {}
    for reading in sorted(real, key=lambda r: r.date):
        by_date.setdefault(reading.date, reading.weight_kg)  # earliest wins

    if len(by_date) < min_readings:
        return None

    dates = sorted(by_date)
    span = (dates[-1] - dates[0]).days
    if span < min_span_days:
        return None

    points = [(float(d.toordinal()), by_date[d]) for d in dates]
    slope = theil_sen_slope(points)
    if slope is None:
        return None

    # Theil-Sen intercept: median of y - slope*x, keeping the fit robust too.
    intercept = statistics.median(y - slope * x for x, y in points)

    return WeightTrend(
        slope_kg_per_day=slope,
        intercept_kg=intercept,
        first_date=dates[0],
        last_date=dates[-1],
        n_readings=len(by_date),
    )


# ---------------------------------------------------------------------------
# Projection
# ---------------------------------------------------------------------------


def project_goal_date(
    current_kg: float | None,
    target_kg: float | None,
    trend: WeightTrend | None,
    today: date_type,
) -> ProjectionResult:
    """Project when the target weight is reached, from the scale trend.

    The scale is authoritative rather than the logged deficit, because it
    self-corrects for everything the food log gets wrong -- under-reporting,
    missing days, and the fact that the 7,700 kcal/kg constant is only
    approximately true.

    Every way this can fail returns a reason instead of a number. Naively this
    is one division, and that division can produce a date in the past (user
    gaining), a ZeroDivisionError (no change), or the year 2193 (12 kcal/day of
    noise). All three would be rendered to the user as fact.
    """
    if target_kg is None or current_kg is None:
        return ProjectionResult(None, ProjectionReason.NO_TARGET)
    if trend is None:
        return ProjectionResult(None, ProjectionReason.NO_TREND)

    remaining = current_kg - target_kg
    if abs(remaining) < 0.05:
        return ProjectionResult(None, ProjectionReason.TARGET_REACHED)

    slope = trend.slope_kg_per_day
    kg_per_week = trend.kg_per_week

    if slope == 0:
        return ProjectionResult(
            None, ProjectionReason.NO_PROGRESS, kg_per_week=kg_per_week
        )

    # Losing weight needs a negative slope; gaining needs a positive one.
    if (remaining > 0 and slope > 0) or (remaining < 0 and slope < 0):
        return ProjectionResult(
            None, ProjectionReason.WRONG_DIRECTION, kg_per_week=kg_per_week
        )

    rate = abs(kg_per_week)
    if not (MIN_PLAUSIBLE_RATE_KG_WEEK <= rate <= MAX_PLAUSIBLE_RATE_KG_WEEK):
        return ProjectionResult(
            None, ProjectionReason.IMPLAUSIBLE_RATE, kg_per_week=kg_per_week
        )

    days = int(round(abs(remaining / slope)))
    if days > MAX_PROJECTION_DAYS:
        return ProjectionResult(
            None, ProjectionReason.TOO_FAR, days=days, kg_per_week=kg_per_week
        )

    return ProjectionResult(
        date=today + timedelta(days=days),
        reason=ProjectionReason.OK,
        days=days,
        kg_per_week=kg_per_week,
    )


def deficit_implied_rate_kg_week(average_net_kcal: float | None) -> float | None:
    """Rate implied by the food log alone, shown as a secondary figure.

    Presented beside the scale-derived rate rather than instead of it. When the
    two disagree materially that is information -- usually under-reporting -- and
    the UI says so rather than quietly picking one.
    """
    if average_net_kcal is None:
        return None
    return average_net_kcal * 7 / KCAL_PER_KG
