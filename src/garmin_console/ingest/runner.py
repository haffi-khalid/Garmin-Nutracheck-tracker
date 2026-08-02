"""Ingest orchestration: endpoints -> mappers -> upserts, with per-step records.

Structure of a run:
  1. Check the circuit breaker. If open, exit having made zero network calls.
  2. Connect using cached tokens only.
  3. Walk the window: per-day endpoints, then range endpoints.
  4. Record a sync_run_step per call, distinguishing OK / EMPTY / ERROR.
  5. Close or open the breaker depending on how it went.

Step 4 carries more weight than it looks. Phase 0 showed the activities endpoint
returning [] from a perfectly healthy call simply because nothing was logged.
Without recording EMPTY separately from ERROR, the dashboard's own
capability-adaptation logic would hide a broken endpoint and present it as "your
device doesn't support this".
"""

from __future__ import annotations

import time
from datetime import UTC, date as date_type, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from garmin_console.config import Settings
from garmin_console.db.models import (
    Activity,
    BodyComposition,
    DailySummary,
    Hrv,
    Sleep,
    StepStatus,
    SyncRun,
    SyncRunStep,
    SyncStatus,
    SyncTrigger,
    TrainingStatus,
)
from garmin_console.ingest.upsert import upsert, upsert_daily_summary
from garmin_console.sources.auth_guard import AuthGuard
from garmin_console.sources.errors import AuthRequired, CircuitOpen, RateLimited
from garmin_console.sources.garmin import GarminSource
from garmin_console.sources.garmin_mappers import (
    UnitError,
    calorie_components_consistent,
    map_activities,
    map_body_battery,
    map_daily_summary,
    map_hrv,
    map_sleep,
    map_training_status,
    map_weigh_ins,
)

log = structlog.get_logger(__name__)


class IngestResult:
    def __init__(self, run_id: int, status: SyncStatus, rows: int, message: str = ""):
        self.run_id = run_id
        self.status = status
        self.rows = rows
        self.message = message

    @property
    def exit_code(self) -> int:
        return {
            SyncStatus.SUCCESS: 0,
            SyncStatus.PARTIAL: 0,
            SyncStatus.AUTH_REQUIRED: 2,
            SyncStatus.RATE_LIMITED: 3,
        }.get(self.status, 1)


def today_local(settings: Settings) -> date_type:
    """"What is today" is the ONLY use of the application timezone.

    It is never used to re-derive a calendar date from a source's timestamp --
    Garmin's calendarDate already expresses the user's local day.
    """
    return datetime.now(settings.tz).date()


class Runner:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.guard = AuthGuard(session, settings.auth_cooldown_hours)

    # -- step bookkeeping ---------------------------------------------------

    def _step(
        self,
        run: SyncRun,
        endpoint: str,
        status: StepStatus,
        *,
        target: date_type | None = None,
        rows: int = 0,
        duration_ms: int | None = None,
        error: str | None = None,
    ) -> None:
        self.session.add(
            SyncRunStep(
                sync_run_id=run.id,
                source="garmin",
                endpoint=endpoint,
                target_date=target,
                status=status,
                rows_written=rows,
                duration_ms=duration_ms,
                error_message=error[:2000] if error else None,
            )
        )

    def _fetch(
        self, run: SyncRun, endpoint: str, fn, target: date_type | None = None
    ):
        """Call one endpoint and record the outcome.

        Returns (payload, ok). Raises only for RateLimited and AuthRequired,
        which must abort the whole run rather than be recorded and skipped.
        """
        started = time.monotonic()
        try:
            payload = fn()
        except (RateLimited, AuthRequired):
            raise
        except Exception as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            self._step(
                run, endpoint, StepStatus.ERROR, target=target,
                duration_ms=elapsed, error=f"{type(exc).__name__}: {exc}",
            )
            log.warning("ingest.step_failed", endpoint=endpoint, date=str(target),
                        error=str(exc))
            return None, False
        return payload, True

    # -- the run ------------------------------------------------------------

    def sync(
        self, days: int, trigger: SyncTrigger = SyncTrigger.MANUAL
    ) -> IngestResult:
        run = SyncRun(
            trigger=trigger,
            status=SyncStatus.RUNNING,
            requested_window_days=days,
            started_at=datetime.now(UTC),
        )
        self.session.add(run)
        self.session.flush()

        structlog.contextvars.bind_contextvars(sync_run_id=run.id)
        log.info("ingest.start", days=days, trigger=trigger.value)

        # Zero network calls if the breaker is open.
        try:
            self.guard.check()
        except CircuitOpen as exc:
            run.status = SyncStatus.RATE_LIMITED
            run.error_message = str(exc)
            run.finished_at = datetime.now(UTC)
            self.session.commit()
            log.error("ingest.circuit_open", blocked_until=str(exc.blocked_until))
            return IngestResult(run.id, run.status, 0, str(exc))

        source = GarminSource(self.settings)
        try:
            source.connect()
        except (AuthRequired, RateLimited) as exc:
            return self._abort(run, exc)

        today = today_local(self.settings)
        start = today - timedelta(days=days - 1)
        total_rows = 0
        errors = 0

        try:
            total_rows += self._sync_days(run, source, start, today)
            total_rows += self._sync_ranges(run, source, start, today)
        except (AuthRequired, RateLimited) as exc:
            return self._abort(run, exc)

        errors = sum(
            1 for s in self.session.execute(
                select(SyncRunStep).where(
                    SyncRunStep.sync_run_id == run.id,
                    SyncRunStep.status == StepStatus.ERROR,
                )
            ).scalars()
        )

        self.guard.record_success()
        run.status = SyncStatus.PARTIAL if errors else SyncStatus.SUCCESS
        run.finished_at = datetime.now(UTC)
        self.session.commit()

        log.info("ingest.done", status=run.status.value, rows=total_rows,
                 failed_steps=errors)
        structlog.contextvars.clear_contextvars()
        return IngestResult(run.id, run.status, total_rows)

    def _abort(self, run: SyncRun, exc: Exception) -> IngestResult:
        """Record the failure, open the breaker, stop.

        Opening the breaker on an auth failure is the point: without it the next
        scheduled run tries again, and a handful of those is what produces a
        multi-day account block.
        """
        blocked_until = self.guard.record_failure(f"{type(exc).__name__}: {exc}")
        run.status = (
            SyncStatus.RATE_LIMITED
            if isinstance(exc, RateLimited)
            else SyncStatus.AUTH_REQUIRED
        )
        run.error_message = str(exc)[:2000]
        run.finished_at = datetime.now(UTC)
        self.session.commit()
        log.error("ingest.aborted", status=run.status.value, error=str(exc),
                  cooldown_until=str(blocked_until))
        structlog.contextvars.clear_contextvars()
        return IngestResult(run.id, run.status, 0, str(exc))

    # -- per-day endpoints --------------------------------------------------

    def _sync_days(
        self, run: SyncRun, source: GarminSource, start: date_type, today: date_type
    ) -> int:
        rows_written = 0
        day = start
        while day <= today:
            provisional = day == today

            payload, ok = self._fetch(run, "get_stats", lambda d=day: source.daily_stats(d), day)
            if ok:
                row = map_daily_summary(payload or {})
                if row:
                    row["is_provisional"] = provisional
                    consistent = calorie_components_consistent(row)
                    if consistent is False:
                        # Not fatal, but it means the energy balance rests on a
                        # changed assumption and someone should look.
                        log.warning(
                            "ingest.calorie_components_inconsistent",
                            date=str(day),
                            total=row.get("total_calories_out_kcal"),
                            active=row.get("active_kcal"),
                            bmr=row.get("bmr_kcal"),
                        )
                    n = upsert_daily_summary(self.session, [row])
                    rows_written += n
                    self._step(run, "get_stats", StepStatus.OK, target=day, rows=n)
                else:
                    self._step(run, "get_stats", StepStatus.EMPTY, target=day)

            payload, ok = self._fetch(run, "get_sleep_data", lambda d=day: source.sleep(d), day)
            if ok:
                row = map_sleep(payload or {})
                if row:
                    n = upsert(self.session, Sleep, [row])
                    rows_written += n
                    self._step(run, "get_sleep_data", StepStatus.OK, target=day, rows=n)
                else:
                    self._step(run, "get_sleep_data", StepStatus.EMPTY, target=day)

            payload, ok = self._fetch(run, "get_hrv_data", lambda d=day: source.hrv(d), day)
            if ok:
                row = map_hrv(payload)
                if row:
                    n = upsert(self.session, Hrv, [row])
                    rows_written += n
                    self._step(run, "get_hrv_data", StepStatus.OK, target=day, rows=n)
                else:
                    self._step(run, "get_hrv_data", StepStatus.EMPTY, target=day)

            status_payload, ok_s = self._fetch(
                run, "get_training_status", lambda d=day: source.training_status(d), day
            )
            readiness_payload, ok_r = self._fetch(
                run, "get_training_readiness",
                lambda d=day: source.training_readiness(d), day,
            )
            if ok_s or ok_r:
                row = map_training_status(status_payload, readiness_payload, day)
                if row:
                    n = upsert(self.session, TrainingStatus, [row])
                    rows_written += n
                    self._step(run, "training_status+readiness", StepStatus.OK,
                               target=day, rows=n)
                else:
                    self._step(run, "training_status+readiness", StepStatus.EMPTY,
                               target=day)

            self.session.commit()
            day += timedelta(days=1)
        return rows_written

    # -- range endpoints ----------------------------------------------------

    def _sync_ranges(
        self, run: SyncRun, source: GarminSource, start: date_type, today: date_type
    ) -> int:
        rows_written = 0

        payload, ok = self._fetch(
            run, "get_body_battery", lambda: source.body_battery(start, today)
        )
        if ok:
            bb_rows = map_body_battery(payload)
            # Body battery updates existing daily_summary rows rather than
            # creating them, so it must not clear the fields get_stats supplied.
            for row in bb_rows:
                self.session.query(DailySummary).filter(
                    DailySummary.date == row["date"]
                ).update({k: v for k, v in row.items() if k != "date"})
            rows_written += len(bb_rows)
            self._step(run, "get_body_battery",
                       StepStatus.OK if bb_rows else StepStatus.EMPTY,
                       rows=len(bb_rows))

        payload, ok = self._fetch(
            run, "get_weigh_ins", lambda: source.weigh_ins(start, today)
        )
        if ok:
            try:
                weight_rows = map_weigh_ins(payload)
            except UnitError as exc:
                weight_rows = []
                log.error("ingest.weight_unit_error", error=str(exc))
            n = upsert(self.session, BodyComposition, weight_rows)
            rows_written += n
            self._step(run, "get_weigh_ins",
                       StepStatus.OK if n else StepStatus.EMPTY, rows=n)

        payload, ok = self._fetch(
            run, "get_activities_by_date", lambda: source.activities(start, today)
        )
        if ok:
            act_rows = map_activities(payload)
            n = upsert(self.session, Activity, act_rows)
            rows_written += n
            # EMPTY here means "nothing logged", which is a normal outcome and
            # explicitly NOT an error.
            self._step(run, "get_activities_by_date",
                       StepStatus.OK if n else StepStatus.EMPTY, rows=n)

        self.session.commit()
        return rows_written

    # -- refresh queue ------------------------------------------------------

    def drain_requests(self) -> list[int]:
        """Consume refresh requests queued by the web UI.

        The web service inserts a sync_run row with status REQUESTED and returns
        immediately; this is how the Refresh button starts work without `web`
        ever calling Garmin or being handed the Docker socket.
        """
        pending = list(
            self.session.execute(
                select(SyncRun)
                .where(SyncRun.status == SyncStatus.REQUESTED)
                .order_by(SyncRun.created_at)
            ).scalars()
        )
        handled: list[int] = []
        for request in pending:
            days = request.requested_window_days or self.settings.refresh_window_days
            request.status = SyncStatus.SUCCESS
            request.finished_at = datetime.now(UTC)
            self.session.commit()
            result = self.sync(days, trigger=SyncTrigger.REQUESTED)
            handled.append(result.run_id)
        return handled
