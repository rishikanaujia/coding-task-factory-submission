"""Members of a workspace, and invitations to it (docs/PLATFORM_SLICES.md,
P6a).

Two groups of routes. Owners manage members and invitations of their
workspace. The person holding an invitation link reads it and accepts it,
without belonging to anything yet.

An invitation is a random token in a link. Only its hash is stored, it is
returned once when the invitation is made, and it is sent to the API in a
request body, never in an address, so it is not written to a request log.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import selectinload

from task_factory.dal import audit, mail, notifications, schedules
from task_factory.dal.models import (
    Email,
    Invitation,
    Membership,
    Role,
    User,
    Workspace,
)
from task_factory.server import identity, mailing
from task_factory.server.auditing import log
from task_factory.server.deps import AppSettings, Db, Jobs, Limiter, OwnerAccess
from task_factory.server.errors import ApiError, not_found
from task_factory.server.ratelimit import AttemptLimiter, LimiterUnavailable
from task_factory.server.routers.auth import client_address, start_session
from task_factory.server.schemas import (
    ErrorOut,
    InvitationAccept,
    InvitationAccepted,
    InvitationCreate,
    InvitationCreated,
    InvitationList,
    InvitationOut,
    InvitationPreview,
    InvitationToken,
    MemberList,
    MemberOut,
    MemberUpdate,
    UserRef,
    WorkspaceOut,
)

logger = logging.getLogger(__name__)

# The page an invitation's link leads to (frontend/src/lib/session.ts). The
# secret goes after the `#`, so it is never sent to a server in an address.
INVITE_PATH = "/invite"

router = APIRouter(tags=["members"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422, 429, 503)}

# How long an invitation can be accepted. Long enough for someone to get to
# it; short enough that a forgotten link does not stay usable.
INVITATION_LIFETIME = timedelta(days=7)

# One message for a link that expired, was used, was revoked, or never
# existed: how a link fails says nothing about it.
_INVALID = "This invitation is no longer valid. Ask for a new one."


def _now() -> datetime:
    return datetime.now(UTC)


# --- members -------------------------------------------------------------------


def _member(db: DbSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> Membership:
    membership = db.scalar(
        select(Membership)
        .where(Membership.workspace_id == workspace_id, Membership.user_id == user_id)
        .options(selectinload(Membership.user))
    )
    if membership is None:
        raise not_found()
    return membership


def _person(membership: Membership) -> tuple[str, uuid.UUID, str]:
    """A member as what an audit entry was done to."""
    user = membership.user
    return ("member", membership.user_id, user.name or user.email)


def _keep_an_owner(db: DbSession, membership: Membership) -> None:
    """Refuse to take the owner role from the workspace's last owner.

    The owners are locked first, so two owners removing each other at the
    same moment cannot both succeed and leave none.
    """
    if membership.role is not Role.OWNER:
        return
    owners = db.scalars(
        select(Membership.id)
        .where(
            Membership.workspace_id == membership.workspace_id,
            Membership.role == Role.OWNER,
        )
        .with_for_update()
    ).all()
    if len(owners) <= 1:
        raise ApiError(
            409,
            "last_owner",
            "A workspace must have an owner. Make someone else an owner first.",
        )


def _member_out(membership: Membership, asking: uuid.UUID) -> MemberOut:
    user = membership.user
    return MemberOut(
        user_id=user.id,
        name=user.name,
        email=user.email,
        role=membership.role.value,
        joined_at=membership.created_at,
        is_you=user.id == asking,
    )


@router.get(
    "/workspaces/{workspace_id}/members", response_model=MemberList, responses=_ERRORS
)
def list_members(access: OwnerAccess, db: Db) -> MemberList:
    members = db.scalars(
        select(Membership)
        .where(Membership.workspace_id == access.workspace.id)
        .join(User, User.id == Membership.user_id)
        .options(selectinload(Membership.user))
        # In the order they joined; by address where two joined together,
        # so the order never depends on chance.
        .order_by(Membership.created_at, User.email)
    )
    return MemberList(members=[_member_out(m, access.user_id) for m in members])


@router.patch(
    "/workspaces/{workspace_id}/members/{user_id}",
    response_model=MemberOut,
    responses=_ERRORS,
)
def change_role(
    user_id: uuid.UUID, body: MemberUpdate, access: OwnerAccess, db: Db
) -> MemberOut:
    membership = _member(db, access.workspace.id, user_id)
    role = Role(body.role)
    if role is not membership.role:
        if role is not Role.OWNER:
            _keep_an_owner(db, membership)
        membership.role = role
        db.flush()
        log(db, access, "member.role_changed", _person(membership), role=role.value)
        logger.info(
            "user %s made user %s %s in workspace %s",
            access.user_id,
            user_id,
            role.value,
            access.workspace.id,
        )
    return _member_out(membership, access.user_id)


@router.delete(
    "/workspaces/{workspace_id}/members/{user_id}", status_code=204, responses=_ERRORS
)
def remove_member(user_id: uuid.UUID, access: OwnerAccess, db: Db) -> Response:
    """Take a member out of the workspace. Their account stays, and so does
    their name on what they did. Every workspace route checks membership on
    every request, so their access ends with this row.
    """
    membership = _member(db, access.workspace.id, user_id)
    _keep_an_owner(db, membership)
    log(db, access, "member.removed", _person(membership))
    db.delete(membership)
    db.flush()
    notifications.member_left(db, access.workspace.id, user_id, access.user_id)
    # A schedule starts work as its maker, who can no longer start any here.
    schedules.pause_for(db, access.workspace.id, user_id)
    logger.info(
        "user %s removed user %s from workspace %s",
        access.user_id,
        user_id,
        access.workspace.id,
    )
    return Response(status_code=204)


# --- invitations, for owners ---------------------------------------------------


def _pending(now: datetime):
    return (
        Invitation.accepted_at.is_(None),
        Invitation.revoked_at.is_(None),
        Invitation.expires_at > now,
    )


def _invitation_out(db: DbSession, invitation: Invitation) -> InvitationOut:
    inviter = invitation.inviter
    # How its mail stands, if one was sent: the newest, were there several.
    mailed = db.execute(
        select(Email.status, Email.error)
        .where(Email.invitation_id == invitation.id)
        .order_by(Email.created_at.desc())
        .limit(1)
    ).first()
    return InvitationOut(
        mail=mailed.status if mailed else None,
        # Also while it is still being tried: found in the running product,
        # an owner was told a mail was "on its way" for an hour while the
        # mail server was refusing it for a reason they could have fixed.
        mail_error=mailed.error if mailed else None,
        id=invitation.id,
        email=invitation.email,
        role=invitation.role.value,
        invited_by=(
            UserRef(id=inviter.id, name=inviter.name or inviter.email)
            if inviter
            else None
        ),
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
    )


@router.get(
    "/workspaces/{workspace_id}/invitations",
    response_model=InvitationList,
    responses=_ERRORS,
)
def list_invitations(access: OwnerAccess, db: Db) -> InvitationList:
    """Invitations that can still be accepted."""
    invitations = db.scalars(
        select(Invitation)
        .where(Invitation.workspace_id == access.workspace.id, *_pending(_now()))
        .options(selectinload(Invitation.inviter))
        .order_by(Invitation.created_at.desc(), Invitation.id)
    )
    return InvitationList(invitations=[_invitation_out(db, i) for i in invitations])


@router.post(
    "/workspaces/{workspace_id}/invitations",
    response_model=InvitationCreated,
    status_code=201,
    responses=_ERRORS,
)
def invite(
    body: InvitationCreate,
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    jobs: Jobs,
) -> InvitationCreated:
    """Invite an address with a role. The answer holds the link's token,
    this once. If this server sends mail, the link is also mailed to the
    address (docs/PLATFORM_SLICES.md, P15); if not, it is to be copied.
    """
    workspace_id = access.workspace.id
    email = identity.normalise_email(body.email)
    member = db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace_id, User.email == email)
    )
    if member is not None:
        raise ApiError(
            409, "already_member", f"{email} is already a member of this workspace."
        )

    now = _now()
    # A second invitation replaces the first: one address, one live link.
    replaced = db.execute(
        update(Invitation)
        .where(
            Invitation.workspace_id == workspace_id,
            Invitation.email == email,
            *_pending(now),
        )
        .values(revoked_at=now)
        .returning(Invitation.id)
    ).all()
    for (old_id,) in replaced:
        # Its mail, if it has not gone yet, would carry a dead link.
        mail.cancel_for_invitation(db, old_id)
    token, token_hash = identity.new_token()
    invitation = Invitation(
        workspace_id=workspace_id,
        email=email,
        role=Role(body.role),
        token_hash=token_hash,
        invited_by=access.user_id,
        created_at=now,
        expires_at=now + INVITATION_LIFETIME,
    )
    db.add(invitation)
    db.flush()
    db.refresh(invitation)
    # The address invited and the role. Never the link's secret.
    log(
        db,
        access,
        "member.invited",
        ("invitation", invitation.id, invitation.email),
        role=invitation.role.value,
    )
    # Who was invited as what, and never the token.
    logger.info(
        "user %s invited an address as %s to workspace %s",
        access.user_id,
        body.role,
        workspace_id,
    )
    inviter = db.get(User, access.user_id)
    role = invitation.role.value
    mailed = mailing.queue_link(
        db,
        settings,
        mail.INVITATION,
        invitation.email,
        f"You are invited to {access.workspace.name} on Task Factory",
        f"{inviter.name or inviter.email} invited you to join "
        f"{access.workspace.name} on Task Factory as "
        f"{'an' if role[0] in 'aeiou' else 'a'} {role}.\n\n"
        f"Accept the invitation: {mail.LINK}\n\n"
        f"The link works once, until {invitation.expires_at:%d %B %Y}. If you "
        "did not expect this, you can ignore it.\n",
        f"{INVITE_PATH}#{mail.SECRET}",
        token,
        invitation_id=invitation.id,
    )
    out = InvitationCreated(**_invitation_out(db, invitation).model_dump(), token=token)
    if mailed is not None:
        email_id = mailed.id
        # Committed before the job is sent: a worker must find the message.
        db.commit()
        jobs.send_email(email_id)
    return out


@router.delete(
    "/workspaces/{workspace_id}/invitations/{invitation_id}",
    status_code=204,
    responses=_ERRORS,
)
def revoke_invitation(
    invitation_id: uuid.UUID, access: OwnerAccess, db: Db
) -> Response:
    now = _now()
    invitation = db.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.workspace_id == access.workspace.id,
            *_pending(now),
        )
    )
    if invitation is None:
        raise not_found()
    invitation.revoked_at = now
    mail.cancel_for_invitation(db, invitation.id)
    log(
        db,
        access,
        "invitation.revoked",
        ("invitation", invitation.id, invitation.email),
    )
    return Response(status_code=204)


# --- invitations, for the person with the link ---------------------------------


def _attempt_key(request: Request) -> str:
    """One counter per address for wrong invitation tokens. A token is far
    too long to guess; this stops anyone trying at speed all the same.
    """
    digest = hashlib.sha256(client_address(request).encode()).hexdigest()
    return f"invitation:{digest}"


def _invalid() -> ApiError:
    return ApiError(404, "invitation_invalid", _INVALID)


def _find(
    db: DbSession,
    token: str,
    request: Request,
    limiter: AttemptLimiter,
    lock: bool = False,
) -> Invitation:
    """The invitation a token belongs to, if it can still be accepted.

    Fails closed: if wrong attempts cannot be counted, nothing is looked up.
    """
    key = _attempt_key(request)
    try:
        if limiter.blocked(key):
            raise ApiError(
                429,
                "too_many_attempts",
                "Too many attempts with an invitation link. Try again in a "
                "few minutes.",
            )
        token_hash = identity.hash_token(token)
        query = (
            select(Invitation)
            .where(Invitation.token_hash == token_hash, *_pending(_now()))
            .options(selectinload(Invitation.workspace))
        )
        invitation = db.scalar(query.with_for_update() if lock else query)
        # Compared again in constant time, as for a session token.
        if invitation is None or not hmac.compare_digest(
            invitation.token_hash, token_hash
        ):
            limiter.record_failure(key)
            raise _invalid()
    except LimiterUnavailable as exc:
        logger.error("invitation refused: attempt limiter unavailable")
        raise ApiError(
            503, "unavailable", "Invitations are temporarily unavailable. Try again."
        ) from exc
    return invitation


def _account(db: DbSession, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


@router.post(
    "/invitations/preview", response_model=InvitationPreview, responses=_ERRORS
)
def preview_invitation(
    body: InvitationToken, request: Request, db: Db, limiter: Limiter
) -> InvitationPreview:
    """What the link offers: which workspace, as what, for which address."""
    invitation = _find(db, body.token, request, limiter)
    return InvitationPreview(
        workspace_name=invitation.workspace.name,
        email=invitation.email,
        role=invitation.role.value,
        has_account=_account(db, invitation.email) is not None,
        expires_at=invitation.expires_at,
    )


def _join(db: DbSession, invitation: Invitation, user: User) -> None:
    exists = db.scalar(
        select(func.count())
        .select_from(Membership)
        .where(
            Membership.workspace_id == invitation.workspace_id,
            Membership.user_id == user.id,
        )
    )
    if not exists:
        db.add(
            Membership(
                user_id=user.id,
                workspace_id=invitation.workspace_id,
                role=invitation.role,
            )
        )
        db.flush()
        notifications.member_joined(
            db, invitation.workspace_id, user.id, invitation.role
        )
        # Done by the person who joined: nobody else was signed in.
        audit.record(
            db,
            invitation.workspace_id,
            user.id,
            "member.joined",
            ("member", user.id, user.name or user.email),
            role=invitation.role.value,
        )
    invitation.accepted_at = _now()
    invitation.accepted_by = user.id
    db.flush()
    logger.info(
        "user %s joined workspace %s by invitation %s",
        user.id,
        invitation.workspace_id,
        invitation.id,
    )


@router.post(
    "/invitations/accept", response_model=InvitationAccepted, responses=_ERRORS
)
def accept_invitation(
    body: InvitationAccept,
    request: Request,
    response: Response,
    db: Db,
    settings: AppSettings,
    limiter: Limiter,
) -> InvitationAccepted:
    """Join the workspace the invitation is for, as the invited address.

    A new account is made with exactly that address. A person who has an
    account must be signed in as it. Nobody joins as an address other than
    the one that was invited.
    """
    # Locked, so one link cannot be used twice at the same moment.
    invitation = _find(db, body.token, request, limiter, lock=True)
    workspace: Workspace = invitation.workspace
    signed_in = identity.session_user(
        db, request.cookies.get(identity.SESSION_COOKIE), settings
    )
    if signed_in is not None and signed_in.email != invitation.email:
        raise ApiError(
            403,
            "wrong_account",
            f"This invitation is for {invitation.email}. Sign out, then open "
            "the link again.",
        )

    account = _account(db, invitation.email)
    if account is not None:
        if not account.is_active:
            raise _invalid()
        if signed_in is None:
            raise ApiError(
                401,
                "sign_in_required",
                f"Sign in as {invitation.email} to accept this invitation.",
            )
        _join(db, invitation, account)
    else:
        name = (body.name or "").strip()
        if not name:
            raise ApiError(422, "name_required", "Enter your name.")
        try:
            identity.check_new_password(body.password or "")
        except identity.PasswordRejected as exc:
            raise ApiError(422, "weak_password", str(exc)) from exc
        account = User(
            email=invitation.email,
            name=name,
            password_hash=identity.hash_password(body.password or ""),
        )
        db.add(account)
        db.flush()
        _join(db, invitation, account)
        start_session(db, account, request, response, settings)

    return InvitationAccepted(
        workspace=WorkspaceOut(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            role=invitation.role.value,
        )
    )
