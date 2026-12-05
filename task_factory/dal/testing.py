"""Database fixtures for tests, shared by every package that needs a database.

Lives in the data layer so that the API's and the workers' tests can import
it without the data layer's own tests reaching upwards for it.

The tests need a real PostgreSQL because the schema uses PostgreSQL types; a
substitute would hide bugs. `make services` starts a throwaway one and
`make check` sets `TEST_DATABASE_URL` to it. Without that variable these tests
are skipped locally, but in CI a missing database is a failure: a green run
that silently skipped them would mean nothing.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal.session import make_engine


def _database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if url:
        return url
    if os.environ.get("CI"):
        pytest.fail("TEST_DATABASE_URL is not set in CI; database tests cannot run")
    pytest.skip("TEST_DATABASE_URL is not set; run `make check` or `make services`")


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """An engine on a database built from scratch by the migrations, so the
    migrations themselves are exercised by every test run.
    """
    url = _database_url()
    engine = make_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(engine: Engine) -> Iterator[sessionmaker[DbSession]]:
    """A session factory whose every session works inside one transaction
    that is rolled back when the test ends, including work the code under
    test commits. Tests cannot see each other's rows.

    For code that opens its own sessions (the workers). All sessions share
    one connection, so it must not be used from two threads at once.
    """
    connection = engine.connect()
    transaction = connection.begin()
    factory = sessionmaker(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield factory
    finally:
        transaction.rollback()
        connection.close()


@pytest.fixture
def db(session_factory: sessionmaker[DbSession]) -> Iterator[DbSession]:
    """One session from `session_factory`, for code that is handed a session."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
