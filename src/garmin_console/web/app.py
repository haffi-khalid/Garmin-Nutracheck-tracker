"""FastAPI application.

`web` reads the database and calls `domain/`. It never calls Garmin. Its only
writes are manual nutrition entries and `sync_run` refresh requests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

from garmin_console.config import get_settings
from garmin_console.db.session import get_engine, session_scope
from garmin_console.domain.energy import (
    ProjectionReason,
    average_daily_net,
    cumulative_deficit,
    deficit_implied_rate_kg_week,
    project_goal_date,
    rolling_average_net,
    weight_trend,
)
from garmin_console.web import charts, queries

app = FastAPI(title="Garmin Console", docs_url="/api/docs")

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

PROJECTION_EXPLANATIONS = {
    ProjectionReason.NO_TARGET: "set TARGET_WEIGHT_KG to enable this",
    ProjectionReason.NO_TREND: "needs more weigh-ins before a trend exists",
    ProjectionReason.TARGET_REACHED: "target reached",
    ProjectionReason.NO_PROGRESS: "weight is flat — no rate to project from",
    ProjectionReason.WRONG_DIRECTION: "currently moving away from the target",
    ProjectionReason.IMPLAUSIBLE_RATE: "current rate is noise, not a trend",
    ProjectionReason.TOO_FAR: "more than two years out — too far to be meaningful",
}


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/health/live")
def health_live() -> dict[str, str]:
    """Liveness: is the process up?

    Deliberately does not touch the database. A web container that cannot reach
    Postgres should render a banner, not crash-loop.
    """
    return {"status": "alive"}


@app.get("/health/ready")
def health_ready() -> JSONResponse:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - report, never propagate
        return JSONResponse(
            status_code=503,
            content={"status": "not ready", "database": type(exc).__name__},
        )
    return JSONResponse(content={"status": "ready", "database": "ok"})


@app.get("/static/plotly.min.js")
def plotly_js() -> FileResponse:
    """Served from the installed package rather than a CDN.

    The dashboard is local-first: it must work with no internet connection, and
    it should not announce its existence to a third party on every page load.
    """
    import plotly

    path = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
    return FileResponse(path, media_type="application/javascript")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def _sync_caption(info: queries.SyncInfo) -> str:
    if info.last_success is None:
        return "never synced"
    when = info.last_success.finished_at or info.last_success.started_at
    if when is None:
        return "synced"
    delta = datetime.now(UTC) - when
    if delta < timedelta(minutes=2):
        ago = "just now"
    elif delta < timedelta(hours=1):
        ago = f"{int(delta.total_seconds() // 60)} min ago"
    elif delta < timedelta(days=1):
        ago = f"{int(delta.total_seconds() // 3600)} h ago"
    else:
        ago = f"{delta.days} d ago"
    return f"last sync {ago}"


@app.get("/energy", response_class=HTMLResponse)
def energy(request: Request) -> Any:
    settings = get_settings()
    today = datetime.now(settings.tz).date()
    start, end = queries.window_bounds(today, settings.sync_window_days)

    with session_scope() as session:
        has_data = queries.has_any_data(session)
        info = queries.load_sync_info(session)
        records = queries.load_day_records(session, start, end)
        readings = queries.load_weights(session, start, end)
        latest = queries.latest_weight(session)
        breaker = session.execute(
            text(
                "SELECT blocked_until FROM auth_state "
                "WHERE id = 1 AND blocked_until > now()"
            )
        ).scalar_one_or_none()

    rolling = rolling_average_net(
        records, window=7, min_coverage_days=settings.rolling_min_coverage_days
    )
    cumulative = cumulative_deficit(records)
    trend = weight_trend(readings, min_readings=settings.min_weights_for_trend)
    projection = project_goal_date(
        latest[1] if latest else None, settings.target_weight_kg, trend, today
    )

    yesterday = next(
        (r for r in reversed(records) if r.date == today - timedelta(days=1)), None
    )
    rolling_latest = next((v for _, v in reversed(rolling) if v is not None), None)

    return TEMPLATES.TemplateResponse(
        request,
        "energy.html",
        {
            "page": "energy",
            "sync_caption": _sync_caption(info),
            "has_data": has_data,
            "has_nutrition": any(r.calories_in is not None for r in records),
            "failed_endpoints": info.failed_endpoints,
            "breaker_open": breaker is not None,
            "breaker_until": breaker.strftime("%H:%M on %d %b") if breaker else None,
            "yesterday_net": yesterday.net if yesterday else None,
            "rolling_latest": rolling_latest,
            "min_coverage": settings.rolling_min_coverage_days,
            "cumulative": cumulative,
            "coverage": cumulative.coverage,
            "latest_weight": (
                {"kg": latest[1], "date": latest[0], "carried": latest[2]}
                if latest
                else None
            ),
            "trend": trend,
            "trend_span_days": (
                (trend.last_date - trend.first_date).days if trend else None
            ),
            "min_weights": settings.min_weights_for_trend,
            "min_span": 21,
            "projection": projection,
            "projection_explanation": PROJECTION_EXPLANATIONS.get(
                projection.reason, "not available"
            ),
            "deficit_rate": deficit_implied_rate_kg_week(average_daily_net(records)),
            "energy_figure": json.dumps(
                charts.energy_balance_figure(records, rolling)
            ),
            "weight_figure": json.dumps(charts.weight_figure(readings, trend)),
        },
    )


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> Any:
    """Overview lands in Phase 1d; Energy is the finished page."""
    return energy(request)
