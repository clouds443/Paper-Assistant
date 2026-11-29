"""Alembic environment.

URL resolution order (first non-empty wins):
1. ``-x db_url=...`` command line argument,
2. ``DATABASE_URL`` environment variable,
3. ``sqlalchemy.url`` from alembic.ini / programmatic config,
4. application settings default (``DATA_DIR/app.db``).

Tests always pass an explicit URL so they never touch the developer's data.
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from paper_assistant.core.config import Settings
from paper_assistant.infra import models  # noqa: F401  (registers table metadata)
from paper_assistant.infra.database import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def resolve_database_url() -> str:
    x_arguments = context.get_x_argument(as_dictionary=True)
    if x_arguments.get("db_url"):
        return x_arguments["db_url"]
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return Settings().resolved_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=resolve_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = resolve_database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
