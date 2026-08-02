"""Postgres upsert helpers.

Re-running a sync over an overlapping window must never duplicate rows. That is
deduplication, not idempotency -- see `upsert_daily_summary` for the case where
the distinction has teeth.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from garmin_console.db.models import Base, DailySummary


def _updatable_columns(model: type[Base], row: dict[str, Any]) -> list[str]:
    pk = {c.name for c in inspect(model).primary_key}
    return [k for k in row if k not in pk]


def upsert(session: Session, model: type[Base], rows: list[dict[str, Any]]) -> int:
    """Insert or update by primary key. Returns the number of rows sent."""
    if not rows:
        return 0
    table = model.__table__
    stmt = insert(table).values(rows)
    updatable = _updatable_columns(model, rows[0])
    if updatable:
        stmt = stmt.on_conflict_do_update(
            index_elements=[c.name for c in inspect(model).primary_key],
            set_={k: getattr(stmt.excluded, k) for k in updatable},
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    session.execute(stmt)
    return len(rows)


def upsert_daily_summary(session: Session, rows: list[dict[str, Any]]) -> int:
    """Upsert daily summaries, refusing to let a provisional row overwrite a
    finalised one.

    Garmin's totals accrue through the current day: at 09:00 `totalKilocalories`
    covers nine hours, not twenty-four. If a re-run for "today" later overwrote a
    completed past day with a partial figure, the energy balance for that day
    would silently become wrong. The guard permits the write only when the
    existing row is itself provisional, or the incoming row is final.
    """
    if not rows:
        return 0
    table = DailySummary.__table__
    stmt = insert(table).values(rows)
    updatable = [k for k in rows[0] if k != "date"]
    stmt = stmt.on_conflict_do_update(
        index_elements=["date"],
        set_={k: getattr(stmt.excluded, k) for k in updatable},
        where=(table.c.is_provisional.is_(True))
        | (stmt.excluded.is_provisional.is_(False)),
    )
    session.execute(stmt)
    return len(rows)
