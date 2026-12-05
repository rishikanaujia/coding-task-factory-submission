"""Health check: can the API reach what it depends on?

Used by Docker Compose and by monitoring. Needs no sign-in and reveals nothing
beyond which dependency is unreachable.
"""

from __future__ import annotations

import logging
from importlib import metadata

from fastapi import APIRouter, Request, Response
from sqlalchemy import text

from task_factory.server.schemas import HealthOut

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(request: Request, response: Response) -> HealthOut:
    database = redis_ok = True
    migration = None
    try:
        with request.app.state.session_factory() as db:
            db.execute(text("SELECT 1"))
            migration = _migration(db)
    except Exception:
        logger.exception("health check: database unreachable")
        database = False
    try:
        request.app.state.redis_ping()
    except Exception:
        logger.exception("health check: redis unreachable")
        redis_ok = False

    healthy = database and redis_ok
    if not healthy:
        response.status_code = 503
    return HealthOut(
        status="ok" if healthy else "degraded",
        database=database,
        redis=redis_ok,
        version=VERSION,
        migration=migration,
        deployment=request.app.state.settings.deployment,
    )


def _version() -> str:
    """The installed product's version, or "unknown": never a guess."""
    try:
        return metadata.version("coding-task-factory")
    except metadata.PackageNotFoundError:
        return "unknown"


VERSION = _version()


def _migration(db) -> str | None:
    """The migration the database is at, or None if that cannot be read
    (a database the migrations have never run on).
    """
    try:
        with db.begin_nested():
            return db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except Exception:
        return None
