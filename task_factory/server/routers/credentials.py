"""Source credentials: access tokens for Git hosts (docs/PLATFORM_SLICES.md, P2b).

A credential is saved by an owner and chosen for a repository by an editor.
This module encrypts a secret and stores it. It never decrypts one and has no
response field that could carry one: decryption happens only in a worker, at
the moment of cloning. A test holds this module to that.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Repository, SourceCredential
from task_factory.server.auditing import log
from task_factory.server.deps import (
    AppSettings,
    Db,
    EditorAccess,
    HostResolver,
    OwnerAccess,
)
from task_factory.server.errors import ApiError, not_found
from task_factory.server.schemas import (
    CredentialCreate,
    CredentialList,
    CredentialOut,
    CredentialUpdate,
    ErrorOut,
)
from task_factory.utils.crypto import Keyring, credential_context
from task_factory.utils.git_address import AddressRefused, check_address

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["source credentials"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422, 503)}


def _out(credential: SourceCredential, repository_count: int) -> CredentialOut:
    return CredentialOut(
        id=credential.id,
        name=credential.name,
        host=credential.host,
        username=credential.username,
        created_at=credential.created_at,
        secret_changed_at=credential.secret_changed_at,
        last_used_at=credential.last_used_at,
        repository_count=repository_count,
    )


def _credential(
    db: DbSession, workspace_id: uuid.UUID, credential_id: uuid.UUID
) -> SourceCredential:
    """The credential, if it is in this workspace; otherwise the 404."""
    credential = db.scalar(
        select(SourceCredential).where(
            SourceCredential.id == credential_id,
            SourceCredential.workspace_id == workspace_id,
        )
    )
    if credential is None:
        raise not_found()
    return credential


def _users(db: DbSession, credential_id: uuid.UUID) -> list[str]:
    """Names of the repositories cloned with this credential."""
    return list(
        db.scalars(
            select(Repository.name)
            .where(Repository.credential_id == credential_id)
            .order_by(Repository.name)
        )
    )


def _need_key(keyring: Keyring) -> None:
    """Fail closed: without a key a secret is refused, never stored as it is."""
    if not keyring.configured:
        raise ApiError(
            503,
            "encryption_not_configured",
            "Credentials cannot be saved because this server has no encryption "
            "key. Set ENCRYPTION_KEYS and restart it.",
        )


def _host(text: str, resolve) -> str:
    """A bare, public host name, lower-case; or a 422.

    Checked by the same rules as a repository's address, so a credential
    cannot be saved for a machine on the server's own network.
    """
    host = text.strip().lower()
    if not host or any(ch in host for ch in "/:@?# "):
        raise ApiError(
            422,
            "invalid_host",
            "Enter the host name only, for example github.com.",
        )
    try:
        check_address(f"https://{host}/repository", resolve)
    except AddressRefused as exc:
        raise ApiError(422, "invalid_host", str(exc)) from exc
    return host


def _name_taken(exc: IntegrityError) -> ApiError:
    error = ApiError(
        409, "name_taken", "This workspace already has a credential with that name."
    )
    error.__cause__ = exc
    return error


@router.get("/source-credentials", response_model=CredentialList, responses=_ERRORS)
def list_credentials(
    access: EditorAccess, db: Db, settings: AppSettings
) -> CredentialList:
    """Names and hosts, for choosing one. Editors and owners."""
    workspace_id = access.workspace.id
    counts = dict(
        db.execute(
            select(Repository.credential_id, func.count())
            .where(
                Repository.workspace_id == workspace_id,
                Repository.credential_id.is_not(None),
            )
            .group_by(Repository.credential_id)
        ).all()
    )
    credentials = db.scalars(
        select(SourceCredential)
        .where(SourceCredential.workspace_id == workspace_id)
        .order_by(SourceCredential.name)
    ).all()
    return CredentialList(
        credentials=[_out(c, counts.get(c.id, 0)) for c in credentials],
        can_save=settings.keyring.configured,
    )


@router.post(
    "/source-credentials",
    response_model=CredentialOut,
    status_code=201,
    responses=_ERRORS,
)
def add_credential(
    body: CredentialCreate,
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    resolve: HostResolver,
) -> CredentialOut:
    _need_key(settings.keyring)
    host = _host(body.host, resolve)
    # The id is chosen here, before the row exists, because the ciphertext is
    # tied to it.
    credential_id = uuid.uuid4()
    blob, version = settings.keyring.encrypt(
        body.secret, credential_context(access.workspace.id, credential_id)
    )
    credential = SourceCredential(
        id=credential_id,
        workspace_id=access.workspace.id,
        name=body.name.strip(),
        host=host,
        username=(body.username or "").strip(),
        secret=blob,
        key_version=version,
        created_by=access.user_id,
    )
    db.add(credential)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    # Which host it is for. Never its secret.
    log(
        db,
        access,
        "credential.saved",
        ("credential", credential.id, credential.name),
        host=credential.host,
    )
    return _out(credential, 0)


@router.patch(
    "/source-credentials/{credential_id}",
    response_model=CredentialOut,
    responses=_ERRORS,
)
def update_credential(
    credential_id: uuid.UUID,
    body: CredentialUpdate,
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
) -> CredentialOut:
    """Rename, change the user name, or replace the secret."""
    credential = _credential(db, access.workspace.id, credential_id)
    before = (credential.name, credential.username)
    if body.name is not None:
        credential.name = body.name.strip()
    if "username" in body.model_fields_set:
        credential.username = (body.username or "").strip()
    if body.secret is not None:
        _need_key(settings.keyring)
        credential.secret, credential.key_version = settings.keyring.encrypt(
            body.secret, credential_context(access.workspace.id, credential.id)
        )
        credential.secret_changed_at = datetime.now(UTC)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    changed = [
        what
        for what, was, now in zip(
            ("name", "user name"),
            before,
            (credential.name, credential.username),
            strict=True,
        )
        if was != now
    ]
    if changed:
        log(
            db,
            access,
            "credential.changed",
            ("credential", credential.id, credential.name),
            changed=changed,
        )
    if body.secret is not None:
        # That it was replaced. Never what it was or is.
        log(
            db,
            access,
            "credential.secret_replaced",
            ("credential", credential.id, credential.name),
        )
    return _out(credential, len(_users(db, credential.id)))


@router.delete(
    "/source-credentials/{credential_id}", status_code=204, responses=_ERRORS
)
def delete_credential(
    credential_id: uuid.UUID, access: OwnerAccess, db: Db
) -> Response:
    """Remove a credential that no repository uses."""
    credential = _credential(db, access.workspace.id, credential_id)
    users = _users(db, credential.id)
    if users:
        shown = ", ".join(users[:5]) + (" and others" if len(users) > 5 else "")
        raise ApiError(
            409,
            "credential_in_use",
            f"This credential is used by {shown}. Choose another credential for "
            "each, or remove it from them, first.",
        )
    log(
        db, access, "credential.removed", ("credential", credential.id, credential.name)
    )
    db.delete(credential)
    return Response(status_code=204)
