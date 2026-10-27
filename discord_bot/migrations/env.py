from __future__ import annotations

import logging
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import Settings

config = context.config

# When Alembic runs inside the app (Database.initialize), the app has already
# configured logging. Letting fileConfig run would disable app/uvicorn loggers
# and reset the root level to WARNING. Only configure logging for standalone
# Alembic runs, and never disable loggers that already exist.
if config.config_file_name is not None and not logging.getLogger().hasHandlers():
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# The schema is defined by the migration files, not by an ORM metadata object.
target_metadata = None


def _database_url() -> str:
    url = config.get_main_option("sqlalchemy.url") or Settings().database_url
    if url.startswith("postgresql+psycopg://"):
        return url
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
