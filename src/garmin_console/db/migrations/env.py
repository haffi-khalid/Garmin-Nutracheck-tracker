"""Alembic environment.

Two deliberate choices:

1. The database URL comes from Settings, not alembic.ini, so credentials never
   sit in a committed file.
2. Migrations take a Postgres advisory lock. Alembic does not lock by default,
   and every pod that touches the database runs `alembic upgrade head` -- web on
   boot, and the ingest CronJob. Two of them starting together would otherwise
   race on `alembic_version`. DDL-in-a-transaction usually saves you on
   Postgres, but not for CREATE INDEX CONCURRENTLY or data migrations.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from garmin_console.config import get_settings
from garmin_console.db.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Arbitrary but fixed: every migration runner must use the same key.
MIGRATION_LOCK_ID = 8_472_119_003


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(get_settings().database_url, future=True)
    with engine.connect() as connection:
        # Blocks until any other migration runner finishes, rather than racing.
        connection.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": MIGRATION_LOCK_ID}
        )
        try:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
        finally:
            connection.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK_ID}
            )
            connection.commit()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
