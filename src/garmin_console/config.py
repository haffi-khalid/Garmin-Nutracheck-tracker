"""Application configuration, validated at startup.

Fail loudly here rather than subtly later. The timezone assertion in particular
exists because a missing tzdata package degrades silently: TZ falls back to UTC,
and every sync run between 00:00 and 01:00 BST then writes to yesterday's date.
"""

from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @model_validator(mode="before")
    @classmethod
    def _empty_string_is_unset(cls, data: Any) -> Any:
        """Treat an empty env var as unset.

        `.env.example` ships optional values blank (TARGET_WEIGHT_KG=), and a
        blank line in a .env file arrives as "" rather than being absent. Without
        this, every optional number fails validation and the container will not
        start until the user fills in fields they may not want to set at all.
        """
        if isinstance(data, dict):
            return {k: (None if v == "" else v) for k, v in data.items()}
        return data

    # --- Database ---
    database_url: str = Field(
        default="postgresql+psycopg://garmin:garmin@db:5432/garmin_console"
    )

    # --- Garmin ---
    # Credentials are read only by `ingest login`. `sync` never sends them.
    garmin_email: str | None = None
    garmin_password: str | None = None
    garmintokens: str = "/tokens"

    # --- Sync windows, per trigger ---
    sync_window_days: int = 90
    cron_window_days: int = 7
    refresh_window_days: int = 3
    garmin_request_delay_s: float = 1.0

    # Circuit breaker. Garmin's SSO rate limit is per-account and lockouts have
    # been observed to last 48+ hours, affecting the website and phone app too.
    auth_cooldown_hours: int = 6

    # --- Nutrition (Phase 2) ---
    nutrition_drop_root: str = "/data/icloud"
    nutrition_automation_name: str | None = None

    # --- Domain thresholds ---
    rolling_min_coverage_days: int = 5
    min_weights_for_trend: int = 4

    # --- Targets ---
    target_weight_kg: float | None = None
    target_daily_deficit_kcal: float = 500.0
    target_protein_g: float | None = None
    target_carbs_g: float | None = None
    target_fat_g: float | None = None

    # --- Runtime ---
    log_level: str = "INFO"
    app_tz: str = "Europe/London"

    @field_validator("app_tz")
    @classmethod
    def _tz_must_resolve(cls, value: str) -> str:
        """Refuse to start if the timezone database is missing.

        Without tzdata installed, ZoneInfo() raises and a bare TZ env var
        silently falls back to UTC. That moves `today` by a day for late-night
        runs, which would corrupt date keys in a way that is very hard to spot
        after the fact.
        """
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:  # pragma: no cover - env-dependent
            raise ValueError(
                f"Timezone {value!r} could not be resolved: {exc}. "
                "Is the tzdata package installed in the image?"
            ) from exc
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_tz)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
