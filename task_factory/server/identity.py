"""Who is making a request: passwords, sessions, and workspace roles.

Sign-in lives in the API (docs/TDD.md, 8.1). This module holds the rules; the
routes in `routers/auth.py` are thin wrappers over it.

Nothing here logs or returns a password, a session token or a hash.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Membership, Role, Session, User, Workspace
from task_factory.server.settings import Settings

SESSION_COOKIE = "tf_session"

# Shortest password accepted. Length is what makes a password hard to guess;
# there are no composition rules (docs/TDD.md, 8.1).
MIN_PASSWORD_CHARS = 12
# Longest accepted, so a request cannot make the server hash megabytes.
MAX_PASSWORD_CHARS = 200

# How stale `last_used_at` may get before it is written again. Without this
# every request would write to the session row.
_TOUCH_EVERY = timedelta(minutes=5)

# The library's defaults are the current recommended Argon2id parameters. They
# are stored inside each hash, so they can be raised later.
_hasher = PasswordHasher()

# Verified when the email is unknown, so that an unknown email costs the same
# time as a wrong password and the two cannot be told apart by timing.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


class PasswordRejected(ValueError):
    """A new password does not meet the rules. The message is safe to show."""


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_CHARS:
        raise PasswordRejected(
            f"A password must be at least {MIN_PASSWORD_CHARS} characters."
        )
    if len(password) > MAX_PASSWORD_CHARS:
        raise PasswordRejected(
            f"A password must be at most {MAX_PASSWORD_CHARS} characters."
        )


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _matches(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def normalise_email(email: str) -> str:
    return email.strip().lower()


def authenticate(db: DbSession, email: str, password: str) -> User | None:
    """The active user with this email and password, or None.

    The caller learns nothing about why it failed. A password longer than the
    limit is refused without hashing it.
    """
    user = db.scalar(select(User).where(User.email == normalise_email(email)))
    too_long = len(password) > MAX_PASSWORD_CHARS
    candidate = "" if too_long else password
    if user is None:
        _matches(_DUMMY_HASH, candidate)
        return None
    ok = _matches(user.password_hash, candidate)
    if not ok or too_long or not user.is_active:
        return None
    if _hasher.check_needs_rehash(user.password_hash):
        # The recommended parameters were raised since this hash was made.
        user.password_hash = hash_password(password)
    return user


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def create_session(
    db: DbSession, user: User, settings: Settings, user_agent: str, address: str
) -> str:
    """Start a session and return its token, which is shown once: only its
    hash is stored.
    """
    token = secrets.token_urlsafe(32)
    now = _now()
    db.add(
        Session(
            user_id=user.id,
            token_hash=_hash_token(token),
            created_at=now,
            last_used_at=now,
            expires_at=now + settings.session_idle,
            user_agent=user_agent[:400],
            address=address[:64],
        )
    )
    return token


def session_user(db: DbSession, token: str | None, settings: Settings) -> User | None:
    """The user a session token belongs to, or None if the session is unknown,
    expired, or its user is deactivated. An expired session is deleted.
    """
    if not token:
        return None
    token_hash = _hash_token(token)
    session = db.scalar(select(Session).where(Session.token_hash == token_hash))
    # Compared again in constant time: the lookup above is by index, and this
    # keeps the decision itself from depending on where two hashes differ.
    if session is None or not hmac.compare_digest(session.token_hash, token_hash):
        return None
    now = _now()
    if session.expires_at <= now:
        db.delete(session)
        return None
    user = session.user
    if not user.is_active:
        return None
    if now - session.last_used_at >= _TOUCH_EVERY:
        session.last_used_at = now
        # Whichever comes first: the idle limit from now, or the absolute
        # limit from when the session began.
        session.expires_at = min(
            now + settings.session_idle,
            session.created_at + settings.session_absolute,
        )
    return user


def password_matches(user: User, password: str) -> bool:
    """Whether `password` is the user's. A password longer than the limit is
    refused without hashing it.
    """
    if len(password) > MAX_PASSWORD_CHARS:
        return False
    return _matches(user.password_hash, password)


def new_token() -> tuple[str, str]:
    """A random token and its hash. The token is given out once; only the
    hash is stored, so the stored value cannot be used in its place.
    """
    token = secrets.token_urlsafe(32)
    return token, _hash_token(token)


def hash_token(token: str) -> str:
    return _hash_token(token)


def end_all_sessions(db: DbSession, user_id: uuid.UUID) -> None:
    db.execute(delete(Session).where(Session.user_id == user_id))


def end_session(db: DbSession, token: str | None) -> None:
    if token:
        db.execute(delete(Session).where(Session.token_hash == _hash_token(token)))


@dataclass(frozen=True)
class WorkspaceAccess:
    workspace: Workspace
    role: Role
    # The member whose access this is.
    user_id: uuid.UUID
    # Set when the request came with an API token and not a session: which
    # token, and its name. The role above is then already the lower of the
    # token's level and its owner's role.
    token_id: uuid.UUID | None = None
    token_name: str | None = None


def workspace_access(
    db: DbSession, user: User, workspace_id: uuid.UUID
) -> WorkspaceAccess | None:
    """The user's access to a workspace, or None if they are not a member. The
    caller turns None into the same 404 as a workspace that does not exist.
    """
    row = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Workspace.id == workspace_id, Membership.user_id == user.id)
    ).first()
    if row is None:
        return None
    return WorkspaceAccess(workspace=row[0], role=row[1], user_id=user.id)


def memberships_of(db: DbSession, user: User) -> list[WorkspaceAccess]:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == user.id)
        .order_by(Workspace.name)
    ).all()
    return [
        WorkspaceAccess(workspace=w, role=role, user_id=user.id) for w, role in rows
    ]
