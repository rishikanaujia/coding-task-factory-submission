"""The migrations and the models must describe the same database."""

from __future__ import annotations

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine

from task_factory.dal.models import Base
from task_factory.dal.session import normalise_url


def test_the_migrations_produce_exactly_the_schema_the_models_describe(
    engine: Engine,
):
    """The test database was built by running every migration. If a model was
    changed without a migration, or the reverse, the two differ here.
    """
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        differences = compare_metadata(context, Base.metadata)

    assert differences == []


def test_database_addresses_are_rewritten_to_the_installed_driver():
    """Hosting providers give `postgres://` or `postgresql://`, which
    SQLAlchemy would read as a driver that is not installed.
    """
    assert normalise_url("postgres://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    assert normalise_url("postgresql://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    assert normalise_url("postgresql+psycopg://h/d") == "postgresql+psycopg://h/d"
