"""FastAPI application.

`web` reads the database and calls `domain/`. It never calls Garmin. Its only
writes are manual nutrition entries and `sync_run` refresh requests.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from garmin_console.config import get_settings
from garmin_console.db.session import get_engine

app = FastAPI(title="Garmin Console", docs_url="/api/docs")


@app.get("/health/live")
def health_live() -> dict[str, str]:
    """Liveness: is the process up?

    Deliberately does NOT touch the database. A web container that cannot reach
    Postgres should render a banner, not crash-loop -- restarting it fixes
    nothing and makes the failure harder to see.
    """
    return {"status": "alive"}


@app.get("/health/ready")
def health_ready() -> JSONResponse:
    """Readiness: can we reach the database?

    A failure here removes the pod from Service endpoints in Kubernetes. It does
    not, and should not, trigger a restart.
    """
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - report, never propagate
        return JSONResponse(
            status_code=503,
            content={"status": "not ready", "database": f"{type(exc).__name__}"},
        )
    return JSONResponse(content={"status": "ready", "database": "ok"})


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    """Phase 1a placeholder: prove the stack is wired end to end.

    Replaced by the Overview page in Phase 1d.
    """
    settings = get_settings()
    db_state = "connected"
    try:
        with get_engine().connect() as conn:
            version = conn.execute(text("SHOW server_version")).scalar_one()
            migration: Any = conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001
        db_state = f"unavailable ({type(exc).__name__})"
        version = migration = None

    return f"""<!doctype html>
<title>Garmin Console</title>
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 44rem; margin: 4rem auto;
         padding: 0 1rem; line-height: 1.6; }}
  code {{ background: #8881; padding: .15em .4em; border-radius: 3px; }}
  .ok {{ color: #0a7; }} .bad {{ color: #c33; }}
</style>
<h1>Garmin Console</h1>
<p>Phase 1a &mdash; thin vertical slice. The dashboard pages arrive in Phase 1c/1d.</p>
<ul>
  <li>Database: <span class="{"ok" if db_state == "connected" else "bad"}">{db_state}</span></li>
  <li>Postgres version: <code>{version or "n/a"}</code></li>
  <li>Schema revision: <code>{migration or "no migrations applied"}</code></li>
  <li>Timezone: <code>{settings.app_tz}</code></li>
</ul>
<p><a href="/health/live">/health/live</a> &middot;
   <a href="/health/ready">/health/ready</a> &middot;
   <a href="/api/docs">API docs</a></p>
"""
