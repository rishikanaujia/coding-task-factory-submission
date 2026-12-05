"""Build the API application.

`create_app` takes its settings and dependencies as arguments, so tests build
an application around a test database and an in-memory attempt limiter, and
production builds one from the environment (`app_from_env`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import redis
from fastapi import FastAPI, Request
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal.session import make_engine, make_session_factory
from task_factory.server import errors
from task_factory.server.deps import bearer_token
from task_factory.server.jobs import CeleryQueue, JobQueue
from task_factory.server.ratelimit import AttemptLimiter, RedisLimiter
from task_factory.server.routers import (
    account,
    audit,
    auth,
    credentials,
    evaluations,
    generation_defaults,
    health,
    home,
    members,
    models,
    notifications,
    repositories,
    runs,
    schedules,
    search,
    task_history,
    task_sets,
    tasks,
    usage,
    workspace_settings,
    workspaces,
)
from task_factory.server.routers import (
    tokens as token_routes,
)
from task_factory.server.settings import Settings
from task_factory.utils import git_address
from task_factory.utils.git_address import Resolver

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
# Where an API token is accepted.
_WORKSPACE_ROUTES = f"{API_PREFIX}/workspaces/"

# Methods that do not change anything, so need no origin check.
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_app(
    settings: Settings,
    session_factory: sessionmaker[DbSession],
    limiter: AttemptLimiter,
    redis_ping: Callable[[], object],
    jobs: JobQueue,
    resolve_host: Resolver = git_address.resolve_host,
) -> FastAPI:
    app = FastAPI(
        title="Task Factory API",
        version="0.1.0",
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.limiter = limiter
    app.state.redis_ping = redis_ping
    app.state.jobs = jobs
    # How a Git host name is turned into addresses. Replaceable so that tests
    # need no network.
    app.state.resolve_host = resolve_host

    errors.install(app)

    @app.middleware("http")
    async def _reference_and_origin(request: Request, call_next):
        request.state.reference = errors.new_reference()
        # A request that changes anything must come from the application's own
        # origin. Browsers always send Origin on such requests, and another
        # site cannot forge it, so with SameSite=Lax cookies this stops a
        # different site acting as a signed-in user (docs/TDD.md, 8.1). A
        # missing Origin is refused too: fail closed.
        # A request that carries an API token is a script's, not a
        # browser's: it has no Origin to check, and it is judged by the
        # token alone, never by a session cookie (`server/deps.py`), so
        # there is no signed-in user for another site to act as.
        token = bearer_token(request) is not None
        if token and not request.url.path.startswith(_WORKSPACE_ROUTES):
            # A token works on a workspace's routes and nowhere else. Said
            # here, before any route runs, so that no route outside a
            # workspace can be reached with one, whatever it depends on and
            # whatever cookie came with it.
            return errors.error_response(
                request, 401, "not_signed_in", "Sign in to continue."
            )
        if request.method not in _SAFE_METHODS and not token:
            if request.headers.get("origin") != settings.app_origin:
                return errors.error_response(
                    request,
                    403,
                    "bad_origin",
                    "This request did not come from the application.",
                )
        response = await call_next(request)
        response.headers[errors.REFERENCE_HEADER] = request.state.reference
        return response

    for router in (
        health.router,
        auth.router,
        workspaces.router,
        repositories.router,
        credentials.router,
        runs.router,
        tasks.router,
        task_history.router,
        members.router,
        account.router,
        models.router,
        generation_defaults.router,
        search.router,
        home.router,
        notifications.router,
        token_routes.router,
        task_sets.router,
        evaluations.router,
        schedules.router,
        usage.router,
        workspace_settings.router,
        audit.router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    return app


def app_from_env() -> FastAPI:
    """The application for a real deployment, configured from the environment.

    Used as `uvicorn --factory task_factory.server.app:app_from_env`.
    """
    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    client = redis.Redis.from_url(settings.redis_url, socket_timeout=2)
    limiter = RedisLimiter(
        client,
        settings.sign_in_max_failures,
        int(settings.sign_in_window.total_seconds()),
    )
    return create_app(
        settings,
        make_session_factory(engine),
        limiter,
        client.ping,
        CeleryQueue(settings.redis_url),
    )
