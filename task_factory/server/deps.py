"""What a route can ask for: a database session, the caller, a workspace.

Routes declare these as FastAPI dependencies, so the rules for identifying a
caller and checking a workspace are in one place and cannot be forgotten on a
new route.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Role, User
from task_factory.server import identity, tokens
from task_factory.server.errors import ApiError, not_found, not_signed_in
from task_factory.server.jobs import JobQueue
from task_factory.server.ratelimit import AttemptLimiter, LimiterUnavailable
from task_factory.server.settings import Settings
from task_factory.utils.git_address import Resolver

logger = logging.getLogger(__name__)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_limiter(request: Request) -> AttemptLimiter:
    return request.app.state.limiter


def get_jobs(request: Request) -> JobQueue:
    return request.app.state.jobs


def get_resolver(request: Request) -> Resolver:
    return request.app.state.resolve_host


def get_db(request: Request) -> Iterator[DbSession]:
    """One database session per request: committed if the route returns,
    rolled back if it raises.
    """
    db: DbSession = request.app.state.session_factory()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


Db = Annotated[DbSession, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Limiter = Annotated[AttemptLimiter, Depends(get_limiter)]
Jobs = Annotated[JobQueue, Depends(get_jobs)]
HostResolver = Annotated[Resolver, Depends(get_resolver)]


def bearer_token(request: Request) -> str | None:
    """The API token a request carries in its Authorization header, if any.
    Read from the header alone: a token in an address would be written to
    request logs, so one there is never looked at.
    """
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def current_user(request: Request, db: Db, settings: AppSettings) -> User:
    """The signed-in user, or a 401.

    A session only. A request that carries an API token is not signed in
    here, even if it also has a session cookie: a token works on a
    workspace's routes and nowhere else, so nothing about an account can be
    reached with one.
    """
    if bearer_token(request) is not None:
        raise not_signed_in()
    token = request.cookies.get(identity.SESSION_COOKIE)
    user = identity.session_user(db, token, settings)
    if user is None:
        raise not_signed_in()
    return user


CurrentUser = Annotated[User, Depends(current_user)]

# Each role includes the ones after it.
_RANK = {Role.OWNER: 3, Role.EDITOR: 2, Role.VIEWER: 1}


def _token_access(
    request: Request, db: DbSession, limiter: AttemptLimiter, value: str
) -> identity.WorkspaceAccess:
    """The access an API token gives, or a 401. Wrong tokens are counted per
    address, like wrong passwords, and if they cannot be counted the request
    is refused: fail closed (SEC-07).
    """
    from task_factory.server.routers.auth import client_address

    key = f"token:{client_address(request)}"
    try:
        if limiter.blocked(key):
            raise ApiError(
                429, "too_many_attempts", "Too many wrong tokens. Try again later."
            )
        access = tokens.access_for(db, value)
        if access is None:
            limiter.record_failure(key)
            # One answer for unknown, expired, revoked and switched off.
            raise ApiError(401, "invalid_token", "That API token cannot be used.")
    except LimiterUnavailable as exc:
        logger.error("token refused: attempt limiter unavailable")
        raise ApiError(
            503, "unavailable", "API tokens are temporarily unavailable. Try again."
        ) from exc
    return access


def workspace_member(
    workspace_id: uuid.UUID,
    request: Request,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
) -> identity.WorkspaceAccess:
    """The caller's access to the workspace in the path, by session or by
    API token.

    This is the only place an API token is accepted, so a token reaches a
    workspace's routes and no others. A request that carries one is judged
    by it alone; its session cookie, if it has one, is not looked at.

    A workspace the caller does not belong to gives the same 404 as one that
    does not exist (ACC-08). So does a token used on another workspace than
    its own.
    """
    value = bearer_token(request)
    if value is not None:
        access = _token_access(request, db, limiter, value)
        if access.workspace.id != workspace_id:
            raise not_found()
        return access
    user = identity.session_user(
        db, request.cookies.get(identity.SESSION_COOKIE), settings
    )
    if user is None:
        raise not_signed_in()
    access = identity.workspace_access(db, user, workspace_id)
    if access is None:
        raise not_found()
    return access


WorkspaceMember = Annotated[identity.WorkspaceAccess, Depends(workspace_member)]


def require_role(minimum: Role):
    """A dependency that admits members with at least `minimum`."""

    def dependency(access: WorkspaceMember) -> identity.WorkspaceAccess:
        # A token's role is already capped below owner. Refused here by name
        # as well, so that what only an owner can do stays closed to tokens
        # whatever becomes of that cap.
        if access.token_id is not None and minimum is Role.OWNER:
            raise ApiError(
                403, "forbidden", "An API token cannot do what only an owner can."
            )
        if _RANK[access.role] < _RANK[minimum]:
            raise ApiError(
                403, "forbidden", "Your role in this workspace does not allow that."
            )
        return access

    return dependency


# Ready-made dependencies for the two levels above "member".
EditorAccess = Annotated[identity.WorkspaceAccess, Depends(require_role(Role.EDITOR))]
OwnerAccess = Annotated[identity.WorkspaceAccess, Depends(require_role(Role.OWNER))]
