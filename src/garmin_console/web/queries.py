"""Database -> domain objects.

The only place the web layer reads tables. Everything downstream works on the
plain dataclasses in `domain/`, which is what keeps the maths free of SQLAlchemy.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_type
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from garmin_console.db.models import (
    BodyComposition,
    DailySummary,
    NutritionDay,
    StepStatus,
    SyncRun,
    SyncRunStep,
    SyncStatus,
)
from garmin_console.domain.energy import DayRecord, WeightReading


def load_day_records(
    session: Session, start: date_type, end: date_type
) -> list[DayRecord]:
    """Join daily expenditure with logged intake.

    A LEFT JOIN, deliberately: days with no nutrition row must still appear,
    carrying `calories_in=None`. An inner join would silently drop them, and the
    coverage figures that make the cumulative deficit honest would then report
    a full window.
    """
    stmt = (
        select(
            DailySummary.date,
            DailySummary.total_calories_out_kcal,
            DailySummary.is_provisional,
            NutritionDay.calories_in_kcal,
            NutritionDay.is_complete,
        )
        .select_from(DailySummary)
        .outerjoin(NutritionDay, NutritionDay.date == DailySummary.date)
        .where(DailySummary.date.between(start, end))
        .order_by(DailySummary.date)
    )
    return [
        DayRecord(
            date=row.date,
            calories_out=row.total_calories_out_kcal,
            calories_in=row.calories_in_kcal,
            is_provisional=row.is_provisional,
            nutrition_complete=bool(row.is_complete),
        )
        for row in session.execute(stmt)
    ]


def load_weights(
    session: Session, start: date_type, end: date_type
) -> list[WeightReading]:
    stmt = (
        select(
            BodyComposition.date,
            BodyComposition.weight_kg,
            BodyComposition.is_carried_forward,
        )
        .where(
            BodyComposition.date.between(start, end),
            BodyComposition.weight_kg.is_not(None),
        )
        .order_by(BodyComposition.date)
    )
    return [
        WeightReading(
            date=row.date,
            weight_kg=row.weight_kg,
            is_carried_forward=row.is_carried_forward,
        )
        for row in session.execute(stmt)
    ]


def latest_weight(session: Session) -> tuple[date_type, float, bool] | None:
    """Most recent weight of any kind, including carried-forward.

    Separate from `load_weights` because "what do I weigh" and "what is my
    trend" have different rules: the first should answer even from a single
    manual reading, the second must not.
    """
    row = session.execute(
        select(
            BodyComposition.date,
            BodyComposition.weight_kg,
            BodyComposition.is_carried_forward,
        )
        .where(BodyComposition.weight_kg.is_not(None))
        .order_by(BodyComposition.date.desc())
        .limit(1)
    ).first()
    return (row.date, row.weight_kg, row.is_carried_forward) if row else None


@dataclass
class SyncInfo:
    last_success: SyncRun | None
    last_run: SyncRun | None
    failed_endpoints: list[str]
    empty_endpoints: list[str]

    @property
    def has_ever_synced(self) -> bool:
        return self.last_success is not None


def load_sync_info(session: Session) -> SyncInfo:
    """State for the banner and for telling empty states apart.

    `failed_endpoints` versus `empty_endpoints` is the distinction that lets the
    UI say "your device doesn't report this" only when it is actually true,
    rather than whenever a table happens to be empty.
    """
    last_success = session.execute(
        select(SyncRun)
        .where(SyncRun.status.in_([SyncStatus.SUCCESS, SyncStatus.PARTIAL]))
        .order_by(SyncRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    last_run = session.execute(
        select(SyncRun)
        .where(SyncRun.started_at.is_not(None))
        .order_by(SyncRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    failed: list[str] = []
    empty: list[str] = []
    if last_success is not None:
        rows = session.execute(
            select(SyncRunStep.endpoint, SyncRunStep.status, func.count())
            .where(SyncRunStep.sync_run_id == last_success.id)
            .group_by(SyncRunStep.endpoint, SyncRunStep.status)
        ).all()
        for endpoint, status, _ in rows:
            if status is StepStatus.ERROR:
                failed.append(endpoint)
            elif status is StepStatus.EMPTY:
                empty.append(endpoint)

    return SyncInfo(last_success, last_run, sorted(set(failed)), sorted(set(empty)))


def has_any_data(session: Session) -> bool:
    return (
        session.execute(select(func.count()).select_from(DailySummary)).scalar_one()
        > 0
    )


def window_bounds(today: date_type, days: int) -> tuple[date_type, date_type]:
    return today - timedelta(days=days - 1), today
