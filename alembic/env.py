"""Alembic environment: where migrations get their database and their schema.

The address comes from `DATABASE_URL`, or from the `sqlalchemy.url` option when
a caller sets it in code (the tests do, to migrate the test database).
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool

from task_factory.dal.models import Base
from task_factory.dal.session import normalise_url

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Set DATABASE_URL to the database to migrate.")
    return normalise_url(url)


def run_migrations_offline() -> None:
    """Write the SQL for the migrations without connecting to a database."""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # NullPool: a migration run is one short-lived connection.
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
