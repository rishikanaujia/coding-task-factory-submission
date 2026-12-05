"""Database engine and session factory.

One engine per process, created from a database address. The API opens one
session per request and commits or rolls back at its end; nothing else in the
application manages transactions.
"""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def normalise_url(url: str) -> str:
    """Make a PostgreSQL address use the psycopg 3 driver.

    Hosting providers hand out addresses beginning `postgres://` or
    `postgresql://`. SQLAlchemy reads the second as the older psycopg2 driver,
    which is not installed, so both are rewritten.
    """
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def make_engine(url: str) -> Engine:
    # pool_pre_ping: a connection the database closed while idle is replaced
    # instead of failing the first request that picks it up.
    return create_engine(normalise_url(url), pool_pre_ping=True)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit off: objects stay readable after the request's commit,
    # when the response is being built from them.
    return sessionmaker(bind=engine, expire_on_commit=False)
