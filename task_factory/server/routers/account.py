"""A person's own account: their name, their password, and where they are
signed in (docs/PLATFORM_SLICES.md, P6b).

These routes concern the signed-in person, not a workspace. Each acts only on
the caller: there is no user id in any of them, and another person's session
answers like one that does not exist.
"""

from __future__ import annotations

import hmac
import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, select

from task_factory.dal.models import PasswordReset, Session
from task_factory.server import identity, tokens
from task_factory.server.deps import AppSettings, CurrentUser, Db, Limiter
from task_factory.server.errors import ApiError, not_found
from task_factory.server.ratelimit import LimiterUnavailable, attempt_key
from task_factory.server.routers.auth import client_address, start_session
from task_factory.server.schemas import (
    AccountUpdate,
    ErrorOut,
    PasswordChange,
    SessionList,
    SessionOut,
    SessionsEnded,
    UserOut,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["account"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 404, 422, 429, 503)}


def _current_hash(request: Request) -> str:
    """The hash of the session token this request carries."""
    return identity.hash_token(request.cookies.get(identity.SESSION_COOKIE) or "")


@router.patch("/account", response_model=UserOut, responses=_ERRORS)
def update_account(body: AccountUpdate, user: CurrentUser, db: Db) -> UserOut:
    name = body.name.strip()
    if not name:
        raise ApiError(422, "name_required", "Enter your name.")
    user.name = name
    db.flush()
    return UserOut(id=user.id, email=user.email, name=user.name)


@router.post("/account/password", status_code=204, responses=_ERRORS)
def change_password(
    body: PasswordChange,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
) -> Response:
    """Change the caller's password, given the current one.

    A session alone is not enough: someone at an unlocked computer must not
    be able to take the account. Wrong attempts are counted with sign-in's
    limiter and under sign-in's key, so guessing here and guessing at
    sign-in share one allowance. Fails closed if they cannot be counted.

    Afterwards every session of this person is ended, and this browser is
    given a new one: nothing that existed before the change survives it.
    """
    key = attempt_key(user.email, client_address(request))
    try:
        if limiter.blocked(key):
            raise ApiError(
                429,
                "too_many_attempts",
                "Too many wrong passwords. Try again in a few minutes.",
                headers={
                    "Retry-After": str(int(settings.sign_in_window.total_seconds()))
                },
            )
        if not identity.password_matches(user, body.current_password):
            limiter.record_failure(key)
            # Not a 401: the caller is signed in. The session is fine; the
            # password typed is not.
            raise ApiError(
                422, "wrong_password", "The current password is not correct."
            )
        limiter.reset(key)
    except LimiterUnavailable as exc:
        logger.error("password change refused: attempt limiter unavailable")
        raise ApiError(
            503,
            "unavailable",
            "Changing a password is temporarily unavailable. Try again.",
        ) from exc

    try:
        identity.check_new_password(body.new_password)
    except identity.PasswordRejected as exc:
        raise ApiError(422, "weak_password", str(exc)) from exc
    if hmac.compare_digest(body.new_password, body.current_password):
        raise ApiError(
            422,
            "same_password",
            "The new password must be different from the current one.",
        )

    user.password_hash = identity.hash_password(body.new_password)
    # A reset link asked for earlier must not outlive the change.
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    identity.end_all_sessions(db, user.id)
    # And their API tokens: someone who had the password may have made one.
    tokens.revoke_all(db, user.id)
    start_session(db, user, request, response, settings)
    logger.info("user %s changed their password", user.id)
    response.status_code = 204
    return response


def _session_out(session: Session, current_hash: str) -> SessionOut:
    return SessionOut(
        id=session.id,
        user_agent=session.user_agent,
        address=session.address,
        created_at=session.created_at,
        last_used_at=session.last_used_at,
        current=hmac.compare_digest(session.token_hash, current_hash),
    )


@router.get("/account/sessions", response_model=SessionList, responses=_ERRORS)
def list_sessions(request: Request, user: CurrentUser, db: Db) -> SessionList:
    """Where the caller is signed in: sessions that have not expired, the
    most recently used first.
    """
    sessions = db.scalars(
        select(Session)
        .where(Session.user_id == user.id, Session.expires_at > datetime.now(UTC))
        .order_by(Session.last_used_at.desc(), Session.id)
    )
    current = _current_hash(request)
    return SessionList(sessions=[_session_out(s, current) for s in sessions])


@router.post(
    "/account/sessions/end-others", response_model=SessionsEnded, responses=_ERRORS
)
def end_other_sessions(request: Request, user: CurrentUser, db: Db) -> SessionsEnded:
    """Sign the caller out everywhere but here."""
    result = db.execute(
        delete(Session).where(
            Session.user_id == user.id, Session.token_hash != _current_hash(request)
        )
    )
    logger.info("user %s ended %d other sessions", user.id, result.rowcount)
    return SessionsEnded(ended=result.rowcount)


@router.delete("/account/sessions/{session_id}", status_code=204, responses=_ERRORS)
def end_session(
    session_id: uuid.UUID,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: Db,
    settings: AppSettings,
) -> Response:
    """End one of the caller's sessions. Ending the one in use is signing
    out.
    """
    # Only the caller's own: another person's session is not found.
    session = db.scalar(
        select(Session).where(Session.id == session_id, Session.user_id == user.id)
    )
    if session is None:
        raise not_found()
    was_current = hmac.compare_digest(session.token_hash, _current_hash(request))
    db.delete(session)
    if was_current:
        response.delete_cookie(
            identity.SESSION_COOKIE,
            path="/",
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
        )
    response.status_code = 204
    return response
