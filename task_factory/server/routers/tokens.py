"""API tokens: a person's own, and an owner's view of every token on a
workspace (docs/PLATFORM_SLICES.md, P6f).

Every route here takes a session. None can be reached with a token: the
account routes because a token is never accepted outside a workspace's
routes, and the workspace routes because they are an owner's. So a token
cannot list tokens, make one, or revoke one.

A token's value is in the answer to making it and nowhere else. It is not
stored, not logged, and no other response has a field for it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit
from task_factory.dal.models import ApiToken, User, Workspace
from task_factory.server import identity, tokens
from task_factory.server.auditing import log
from task_factory.server.deps import CurrentUser, Db, OwnerAccess
from task_factory.server.errors import ApiError, not_found
from task_factory.server.schemas import (
    ErrorOut,
    TokenCreate,
    TokenCreated,
    TokenList,
    TokenOut,
    TokenRules,
    UserRef,
    WorkspaceRef,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["API tokens"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 422)}


def _fields(token: ApiToken, user: User, workspace: Workspace) -> dict:
    now = datetime.now(UTC)
    return {
        "id": token.id,
        "name": token.name,
        "last_four": token.last_four,
        "level": token.level,
        "workspace": WorkspaceRef(id=workspace.id, name=workspace.name),
        "owner": UserRef(id=user.id, name=user.name or user.email),
        "created_at": token.created_at,
        "expires_at": token.expires_at,
        "last_used_at": token.last_used_at,
        "active": token.revoked_at is None and token.expires_at > now,
    }


def _listed(db: DbSession, *conditions) -> TokenList:
    """Tokens that were not revoked, newest first. A revoked token is gone
    from every list; an expired one stays, marked, until it is revoked.
    """
    rows = db.execute(
        select(ApiToken, User, Workspace)
        .join(User, User.id == ApiToken.user_id)
        .join(Workspace, Workspace.id == ApiToken.workspace_id)
        .where(ApiToken.revoked_at.is_(None), *conditions)
        .order_by(ApiToken.created_at.desc(), ApiToken.id)
    ).all()
    return TokenList(tokens=[TokenOut(**_fields(*row)) for row in rows])


# --- a person's own ------------------------------------------------------------------


@router.get("/account/tokens", response_model=TokenList, responses=_ERRORS)
def my_tokens(user: CurrentUser, db: Db) -> TokenList:
    """The caller's own tokens, in every workspace."""
    return _listed(db, ApiToken.user_id == user.id)


@router.post(
    "/account/tokens", response_model=TokenCreated, status_code=201, responses=_ERRORS
)
def create_token(body: TokenCreate, user: CurrentUser, db: Db) -> TokenCreated:
    """Make a token for one workspace. Its value is in this answer and is
    never shown again.
    """
    access = identity.workspace_access(db, user, body.workspace_id)
    if access is None:
        # A workspace the caller is not in answers like one that is not there.
        raise ApiError(422, "invalid_workspace", "That workspace does not exist.")
    workspace = access.workspace
    if not workspace.members_may_create_tokens:
        raise ApiError(
            403,
            "tokens_not_allowed",
            f"{workspace.name} does not allow members to create API tokens.",
        )
    if body.level not in tokens.allowed_levels(access.role):
        raise ApiError(
            422,
            "level_too_high",
            "A token cannot do more than you can. Your role in "
            f"{workspace.name} only reads.",
        )
    if body.days > workspace.token_max_days:
        raise ApiError(
            422,
            "lifetime_too_long",
            f"A token in {workspace.name} can live for at most "
            f"{workspace.token_max_days} days.",
        )
    token, value = tokens.create(
        db, user.id, workspace.id, body.name.strip(), body.level, body.days
    )
    # Its name, what it may do and when it ends. Never its value.
    audit.record(
        db,
        workspace.id,
        user.id,
        "token.created",
        ("token", token.id, token.name),
        level=body.level,
        expires=token.expires_at.date().isoformat(),
    )
    logger.info(
        "user %s created API token %s for workspace %s", user.id, token.id, workspace.id
    )
    return TokenCreated(**_fields(token, user, workspace), token=value)


@router.delete("/account/tokens/{token_id}", status_code=204, responses=_ERRORS)
def revoke_my_token(token_id: uuid.UUID, user: CurrentUser, db: Db) -> Response:
    """Revoke one of the caller's own tokens, at once. Someone else's
    answers as not found.
    """
    token = db.scalar(
        select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.user_id == user.id,
            ApiToken.revoked_at.is_(None),
        )
    )
    if token is None:
        raise not_found()
    token.revoked_at = datetime.now(UTC)
    audit.record(
        db,
        token.workspace_id,
        user.id,
        "token.revoked",
        ("token", token.id, token.name),
        owner="their own",
    )
    logger.info("user %s revoked their API token %s", user.id, token.id)
    return Response(status_code=204)


# --- an owner's view of a workspace --------------------------------------------------


@router.get(
    "/workspaces/{workspace_id}/tokens", response_model=TokenList, responses=_ERRORS
)
def workspace_tokens(access: OwnerAccess, db: Db) -> TokenList:
    """Every token that can act on the workspace, whoever's it is."""
    return _listed(db, ApiToken.workspace_id == access.workspace.id)


@router.delete(
    "/workspaces/{workspace_id}/tokens/{token_id}", status_code=204, responses=_ERRORS
)
def revoke_token(token_id: uuid.UUID, access: OwnerAccess, db: Db) -> Response:
    """Revoke any token on the workspace, at once."""
    token = db.scalar(
        select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.workspace_id == access.workspace.id,
            ApiToken.revoked_at.is_(None),
        )
    )
    if token is None:
        raise not_found()
    token.revoked_at = datetime.now(UTC)
    log(
        db,
        access,
        "token.revoked",
        ("token", token.id, token.name),
        owner="their own" if token.user_id == access.user_id else "another member's",
    )
    logger.info(
        "user %s revoked API token %s of user %s",
        access.user_id,
        token.id,
        token.user_id,
    )
    return Response(status_code=204)


def _rules(workspace: Workspace) -> TokenRules:
    return TokenRules(
        max_days=workspace.token_max_days,
        members_may_create=workspace.members_may_create_tokens,
        revoke_unused=workspace.revoke_unused_tokens,
    )


@router.get(
    "/workspaces/{workspace_id}/token-rules",
    response_model=TokenRules,
    responses=_ERRORS,
)
def read_rules(access: OwnerAccess) -> TokenRules:
    return _rules(access.workspace)


@router.put(
    "/workspaces/{workspace_id}/token-rules",
    response_model=TokenRules,
    responses=_ERRORS,
)
def save_rules(body: TokenRules, access: OwnerAccess, db: Db) -> TokenRules:
    """Set the rules. A shorter longest lifetime applies to tokens made from
    now on; it does not shorten one that exists. Switching "members may
    create" off stops every token on the workspace from working until it is
    on again.
    """
    workspace = access.workspace
    before = _rules(workspace)
    workspace.token_max_days = body.max_days
    workspace.members_may_create_tokens = body.members_may_create
    workspace.revoke_unused_tokens = body.revoke_unused
    db.flush()
    changed = [
        what
        for what, field in (
            ("longest lifetime", "max_days"),
            ("members may create tokens", "members_may_create"),
            ("revoke unused tokens", "revoke_unused"),
        )
        if getattr(before, field) != getattr(body, field)
    ]
    if changed:
        log(db, access, "token_rules.changed", changed=changed)
    return _rules(workspace)
