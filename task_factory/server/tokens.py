"""API tokens: making one, and deciding what a request that carries one may
do (docs/PLATFORM_SLICES.md, P6f).

A token is a member's, for one workspace. It never does more than its owner
can at the moment it is used: each request takes the lower of the token's
level and the owner's present role, and a token whose owner is no longer a
member is as good as unknown.

Everything that makes a token unusable gives one answer, `None`: unknown,
expired, revoked, its owner gone, or the workspace's rule switched off.
Nothing tells a holder which.
"""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import ApiToken, Membership, Role, User, Workspace
from task_factory.server import identity

# What a value starts with, so one can be recognised in a log or a scan.
PREFIX = "tf_"
READ, WRITE = "read", "write"
# The most each level can do. There is no level for what only an owner can.
_ROLE_OF = {READ: Role.VIEWER, WRITE: Role.EDITOR}
_RANK = {Role.OWNER: 3, Role.EDITOR: 2, Role.VIEWER: 1}

# The lifetimes an owner may choose as the longest, in days.
MAX_DAYS_CHOICES = (30, 90, 365)
# "Last used" is written at most this often for one token, so that reading
# with a token does not mean a write on every request.
_TOUCH_EVERY = timedelta(minutes=1)


def allowed_levels(role: Role) -> tuple[str, ...]:
    """The levels someone with this role may give a token: never more than
    they can do themselves.
    """
    return (READ,) if role is Role.VIEWER else (READ, WRITE)


def create(
    db: DbSession,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    name: str,
    level: str,
    days: int,
) -> tuple[ApiToken, str]:
    """A new token and its value. The value is returned here and nowhere
    else, ever: only its hash is stored. Does not commit.
    """
    value = PREFIX + secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    token = ApiToken(
        user_id=user_id,
        workspace_id=workspace_id,
        name=name,
        token_hash=identity.hash_token(value),
        last_four=value[-4:],
        level=level,
        created_at=now,
        expires_at=now + timedelta(days=days),
    )
    db.add(token)
    db.flush()
    return token, value


def access_for(db: DbSession, value: str) -> identity.WorkspaceAccess | None:
    """What a request carrying this token may do, or None if the token
    cannot be used. The workspace is the token's own; the caller checks it
    is the one the request is about.
    """
    if not value.startswith(PREFIX):
        return None
    row = db.execute(
        select(ApiToken, Workspace, Membership.role)
        .join(Workspace, Workspace.id == ApiToken.workspace_id)
        # The owner must be a member now. Without this row there is no row.
        .join(
            Membership,
            (Membership.workspace_id == ApiToken.workspace_id)
            & (Membership.user_id == ApiToken.user_id),
        )
        .join(User, User.id == ApiToken.user_id)
        .where(
            ApiToken.token_hash == identity.hash_token(value),
            User.is_active.is_(True),
        )
    ).first()
    if row is None:
        return None
    token, workspace, role = row
    now = datetime.now(UTC)
    if (
        # Compared in constant time, though the lookup was by hash already.
        not hmac.compare_digest(token.token_hash, identity.hash_token(value))
        or token.revoked_at is not None
        or token.expires_at <= now
        or not workspace.members_may_create_tokens
        or token.level not in _ROLE_OF
    ):
        return None
    if token.last_used_at is None or now - token.last_used_at > _TOUCH_EVERY:
        db.execute(
            update(ApiToken).where(ApiToken.id == token.id).values(last_used_at=now)
        )
    capped = min(_ROLE_OF[token.level], role, key=_RANK.__getitem__)
    return identity.WorkspaceAccess(
        workspace=workspace,
        role=capped,
        user_id=token.user_id,
        token_id=token.id,
        token_name=token.name,
    )


def revoke_all(db: DbSession, user_id: uuid.UUID) -> None:
    """Revoke every token of a person. Done when their password changes:
    someone who had the password may have made one.
    """
    db.execute(
        update(ApiToken)
        .where(ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
