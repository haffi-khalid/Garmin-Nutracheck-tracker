"""Database models.

Phase 1a deliberately defines only the tables that do NOT depend on Phase 0
discovery. `sync_run` and `sync_run_step` are our own audit tables, so their
shape is known; the Garmin metric tables are written against real payloads once
`discovery/REPORT.md` exists, rather than guessed from documentation.

Conventions, applied everywhere:
  * Every timestamp column is TIMESTAMP WITH TIME ZONE.
  * Every day key is DATE, treated as an opaque local calendar day with no
    timezone attached -- Garmin and Health Auto Export each already express the
    user's local day, and re-deriving it through UTC moves late-night entries.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class SyncTrigger(str, enum.Enum):
    MANUAL = "manual"
    CRON = "cron"
    STARTUP = "startup"
    REQUESTED = "requested"  # queued by the web Refresh button


class SyncStatus(str, enum.Enum):
    REQUESTED = "requested"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"


class SyncRun(Base):
    """One ingest invocation.

    Also serves as the work queue: `web` inserts a row with status REQUESTED and
    returns immediately; `ingest sync --drain` consumes pending rows before doing
    its own window. This is how the Refresh button starts work without `web`
    ever calling Garmin or needing access to the Docker socket.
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

    This exists so the dashboard can tell "your watch does not report HRV"
    (endpoint returned 200 with no data) apart from "the HRV endpoint errored".
    With only a single status per run those two are indistinguishable, and the
    capability-adaptation logic would hide real failures -- the most likely way
    for this dashboard to be quietly wrong.
    """

    __tablename__ = "sync_run_step"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sync_run_id: Mapped[int] = mapped_column(
        ForeignKey("sync_run.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    rows_written: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(Text)

    run: Mapped[SyncRun] = relationship(back_populates="steps")
