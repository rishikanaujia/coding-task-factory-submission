"""Sign-in, sign-out and "who am I" (docs/TDD.md, 8.1)."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, select

from task_factory.dal import mail
from task_factory.dal.models import PasswordReset, User
from task_factory.server import identity, mailing, tokens
from task_factory.server.deps import AppSettings, CurrentUser, Db, Jobs, Limiter
from task_factory.server.errors import ApiError
from task_factory.server.ratelimit import LimiterUnavailable, attempt_key
from task_factory.server.schemas import (
    ErrorOut,
    MailOut,
    MeOut,
    PasswordResetConfirm,
    PasswordResetRequest,
    SignInRequest,
    UserOut,
    WorkspaceOut,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])

_ERRORS = {
    401: {"model": ErrorOut},
    404: {"model": ErrorOut},
    422: {"model": ErrorOut},
    429: {"model": ErrorOut},
    503: {"model": ErrorOut},
}


def me_out(db: Db, user: User) -> MeOut:
    return _me(db, user)


def client_address(request: Request) -> str:
    return _address(request)


def _me(db: Db, user: User) -> MeOut:
    return MeOut(
        user=UserOut(id=user.id, email=user.email, name=user.name),
        workspaces=[
            WorkspaceOut(
                id=access.workspace.id,
                name=access.workspace.name,
                slug=access.workspace.slug,
                role=access.role.value,
            )
            for access in identity.memberships_of(db, user)
        ],
    )


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


@router.post("/auth/sign-in", response_model=MeOut, responses=_ERRORS)
def sign_in(
    body: SignInRequest,
    request: Request,
    response: Response,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
) -> MeOut:
    key = attempt_key(body.email, _address(request))
    try:
        if limiter.blocked(key):
            raise ApiError(
                429,
                "too_many_attempts",
                "Too many failed sign-in attempts. Try again in a few minutes.",
                headers={
                    "Retry-After": str(int(settings.sign_in_window.total_seconds()))
                },
            )
        user = identity.authenticate(db, body.email, body.password)
        if user is None:
            limiter.record_failure(key)
            # One message for an unknown email and a wrong password.
            raise ApiError(
                401, "invalid_credentials", "Email or password is incorrect."
            )
        limiter.reset(key)
    except LimiterUnavailable as exc:
        # The guard cannot check, so nobody is signed in.
        logger.error("sign-in refused: attempt limiter unavailable")
        raise ApiError(
            503, "unavailable", "Sign-in is temporarily unavailable. Try again."
        ) from exc

    # A session presented with this request is ended: signing in always starts
    # a new one.
    start_session(db, user, request, response, settings)
    return _me(db, user)


def start_session(
    db: Db, user: User, request: Request, response: Response, settings: AppSettings
) -> None:
    """Sign `user` in on this browser: end whatever session the request
    carried, start a new one, and set its cookie. Used by sign-in and by
    accepting an invitation, so both set the cookie the same way.
    """
    identity.end_session(db, request.cookies.get(identity.SESSION_COOKIE))
    token = identity.create_session(
        db, user, settings, request.headers.get("user-agent", ""), _address(request)
    )
    response.set_cookie(
        identity.SESSION_COOKIE,
        token,
        max_age=int(settings.session_absolute.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


@router.post("/auth/sign-out", status_code=204)
def sign_out(request: Request, response: Response, db: Db, settings: AppSettings):
    """End the session. Succeeds whether or not there was one."""
    identity.end_session(db, request.cookies.get(identity.SESSION_COOKIE))
    response.delete_cookie(
        identity.SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    response.status_code = 204


@router.get("/me", response_model=MeOut, responses={401: {"model": ErrorOut}})
def me(user: CurrentUser, db: Db) -> MeOut:
    return _me(db, user)


# --- a forgotten password (docs/PLATFORM_SLICES.md, P15) ---------------------------

# How long a reset link works. Long enough to find the mail and follow it;
# short enough that a mailbox read later is of little use.
RESET_LIFETIME = timedelta(hours=1)
# The page the link leads to (frontend/src/lib/session.ts). The secret goes
# after the `#`, so it is never sent to a server in an address.
RESET_PATH = "/reset-password"

_NO_MAIL = (
    "This server cannot send mail, so a password cannot be reset here. Whoever "
    "runs it can reset yours."
)
_RESET_INVALID = "This link is not valid. It may have expired or been used already."


def _reset_key(request: Request) -> str:
    """One counter per address for password resets: for asks, and for wrong
    links. A link is far too long to guess; this stops anyone trying at
    speed, or filling someone's mailbox, all the same.
    """
    digest = hashlib.sha256(_address(request).encode()).hexdigest()
    return f"password-reset:{digest}"


def _guarded(limiter: Limiter, keys: list[str], settings: AppSettings) -> None:
    """Refuse if any of these counters is full. Fails closed if they cannot
    be read.
    """
    try:
        blocked = any(limiter.blocked(key) for key in keys)
    except LimiterUnavailable as exc:
        logger.error("password reset refused: attempt limiter unavailable")
        raise ApiError(
            503, "unavailable", "Resetting a password is temporarily unavailable."
        ) from exc
    if blocked:
        raise ApiError(
            429,
            "too_many_attempts",
            "Too many attempts. Try again in a few minutes.",
            headers={"Retry-After": str(int(settings.sign_in_window.total_seconds()))},
        )


def _count(limiter: Limiter, keys: list[str]) -> None:
    try:
        for key in keys:
            limiter.record_failure(key)
    except LimiterUnavailable as exc:
        # It could not be counted, so it is not accepted.
        logger.error("password reset refused: attempt limiter unavailable")
        raise ApiError(
            503, "unavailable", "Resetting a password is temporarily unavailable."
        ) from exc


@router.post("/auth/password-reset", status_code=202, responses=_ERRORS)
def ask_for_reset(
    body: PasswordResetRequest,
    request: Request,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
    jobs: Jobs,
) -> Response:
    """Ask for a link to set a new password. If the address has an account,
    the link is mailed to it.

    The answer is the same whether or not it has one, so this cannot be
    used to find out who has an account. The link's secret is made either
    way; a known address costs a few database writes more, which this does
    not try to hide. Every ask is counted, by address asked for and by where
    it came from, under sign-in's guard, so the difference cannot be
    measured over many tries.
    """
    if not mailing.can_send_links(settings):
        # Said before anything is looked up: it tells nothing about accounts.
        raise ApiError(503, "mail_not_configured", _NO_MAIL)
    email = identity.normalise_email(body.email)
    keys = [attempt_key(email, _address(request)), _reset_key(request)]
    _guarded(limiter, keys, settings)
    _count(limiter, keys)

    # Made either way, so an unknown address costs the same as a known one.
    token, token_hash = identity.new_token()
    user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    queued = None
    if user is not None:
        now = datetime.now(UTC)
        # A new ask replaces an earlier link.
        db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
        db.add(
            PasswordReset(
                user_id=user.id,
                token_hash=token_hash,
                created_at=now,
                expires_at=now + RESET_LIFETIME,
            )
        )
        queued = mailing.queue_link(
            db,
            settings,
            mail.PASSWORD_RESET,
            user.email,
            "Reset your Task Factory password",
            "Someone asked to reset the password of your Task Factory "
            "account.\n\n"
            f"Set a new password: {mail.LINK}\n\n"
            "The link works once, for one hour. If it was not you, ignore "
            "this: your password has not changed.\n",
            f"{RESET_PATH}#{mail.SECRET}",
            token,
        )
        # Who asked for whom is not logged: only that a link was made.
        logger.info("a password reset link was made for user %s", user.id)
    if queued is not None:
        email_id = queued.id
        # Committed before the job is sent: a worker must find the message.
        db.commit()
        jobs.send_email(email_id)
    return Response(status_code=202)


@router.post("/auth/password-reset/confirm", status_code=204, responses=_ERRORS)
def reset_password(
    body: PasswordResetConfirm,
    request: Request,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
) -> Response:
    """Set a new password with a link's secret. The link then stops
    working, every session of the person ends, and their API tokens are
    revoked: nothing that existed before the change survives it.
    """
    keys = [_reset_key(request)]
    _guarded(limiter, keys, settings)
    now = datetime.now(UTC)
    found = db.execute(
        select(PasswordReset, User)
        .join(User, User.id == PasswordReset.user_id)
        .where(
            PasswordReset.token_hash == identity.hash_token(body.token),
            PasswordReset.used_at.is_(None),
            PasswordReset.expires_at > now,
            User.is_active.is_(True),
        )
        # Held, so one link cannot be used by two requests at once.
        .with_for_update(of=PasswordReset)
    ).first()
    if found is None:
        _count(limiter, keys)
        # One answer for a link that never existed, has expired, or was used.
        raise ApiError(404, "reset_invalid", _RESET_INVALID)
    reset, user = found
    try:
        identity.check_new_password(body.new_password)
    except identity.PasswordRejected as exc:
        # The link is not spent on a password that was refused.
        raise ApiError(422, "weak_password", str(exc)) from exc

    user.password_hash = identity.hash_password(body.new_password)
    reset.used_at = now
    # Any other link of theirs ends too.
    db.execute(
        delete(PasswordReset).where(
            PasswordReset.user_id == user.id, PasswordReset.id != reset.id
        )
    )
    identity.end_all_sessions(db, user.id)
    # And their API tokens: someone who had the password may have made one.
    tokens.revoke_all(db, user.id)
    logger.info("user %s set a new password with a reset link", user.id)
    return Response(status_code=204)


@router.get("/mail", response_model=MailOut, responses=_ERRORS)
def read_mail(user: CurrentUser, settings: AppSettings) -> MailOut:
    """Whether this server sends mail, for the pages that say so. Anyone
    signed in may ask. Never where it is sent through.
    """
    return MailOut(
        configured=mailing.can_send(settings),
        sender=settings.mail_from if mailing.can_send(settings) else None,
        links=mailing.can_send_links(settings),
    )
