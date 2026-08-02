# One image, two entrypoints. `web` and `ingest` are the same image with
# different commands -- which is exactly how a Kubernetes Deployment and CronJob
# share an image, so the pattern learned here transfers directly to Phase 3.
#
# Base images are pinned by digest, not tag. A floating `postgres:16` bumping
# its minor version mid-project, on a PVC that cannot be expanded, is an
# avoidable outage.

# --- Stage 1: build the virtualenv ------------------------------------------
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim@sha256:e5b65587bce7de595f299855d7385fe7fca39b8a74baa261ba1b7147afa78e58 AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, in their own layer: they change far less often than source,
# so editing a .py file does not re-resolve the dependency tree.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

COPY src/ ./src/
COPY README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# --- Stage 2: runtime -------------------------------------------------------
FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de AS runtime

# tzdata is not reliably present in slim images. Without it TZ silently falls
# back to UTC and ZoneInfo() raises -- which would move date.today() to the
# previous day for any sync running between 00:00 and 01:00 BST.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata curl \
    && rm -rf /var/lib/apt/lists/*

# Non-root. The container reads a bind-mounted iCloud folder and holds an OAuth
# refresh token; neither needs root.
RUN groupadd --system --gid 1001 app \
    && useradd --system --uid 1001 --gid app --create-home app

WORKDIR /app

COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/src /app/src

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER app

EXPOSE 8000

# Liveness only: "is the process up". Readiness (can it reach the database) is a
# separate endpoint, because a web container that cannot reach Postgres should
# show a banner, not crash-loop.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD curl -fsS http://localhost:8000/health/live || exit 1

CMD ["uvicorn", "garmin_console.web.app:app", "--host", "0.0.0.0", "--port", "8000"]
