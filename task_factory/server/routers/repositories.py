"""Repositories and their environment checks (docs/PLATFORM_SLICES.md, P2).

Every route is under a workspace and every query filters by it, so a
repository in another workspace answers exactly like one that does not exist.
"""

from __future__ import annotations

import re
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import starting
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Repository,
    Run,
    RunStatus,
    SourceCredential,
)
from task_factory.server.auditing import log
from task_factory.server.deps import (
    Db,
    EditorAccess,
    HostResolver,
    Jobs,
    WorkspaceMember,
)
from task_factory.server.errors import ApiError, not_found
from task_factory.server.routers.task_sets import sets_holding
from task_factory.server.schemas import (
    CheckOut,
    CheckRequest,
    CheckSummary,
    CredentialRef,
    ErrorOut,
    RepositoryCreate,
    RepositoryList,
    RepositoryOut,
    RepositorySummary,
    RepositoryUpdate,
)
from task_factory.utils.git_address import AddressRefused, check_address

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["repositories"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}

# A check in one of these states is still in progress.
_ACTIVE = (CheckStatus.QUEUED, CheckStatus.RUNNING)


def _name_from(address: str) -> str:
    """A default name: the last part of the address, without `.git`."""
    last = urlsplit(address).path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.git$", "", last) or "repository"


def _clean(value: str | None) -> str | None:
    """Empty or blank text from a form means "not given"."""
    value = (value or "").strip()
    return value or None


def _summary(check: Environment | None) -> CheckSummary | None:
    if check is None:
        return None
    return CheckSummary(
        id=check.id,
        status=check.status.value,
        step=check.step,
        commit=check.commit,
        passing_count=check.passing_count,
        failing_count=check.failing_count,
        flaky_count=check.flaky_count,
        queued_at=check.queued_at,
        finished_at=check.finished_at,
    )


def _full(check: Environment | None) -> CheckOut | None:
    if check is None:
        return None
    return CheckOut(
        **_summary(check).model_dump(),
        failed_step=check.failed_step,
        error=check.error,
        log_tail=check.log_tail,
        install_cmd=check.install_cmd or check.requested_install_cmd,
        test_cmd=check.test_cmd or check.requested_test_cmd,
        python_version=check.python_version or check.requested_python_version,
        install_cmd_detected=check.requested_install_cmd is None,
        test_cmd_detected=check.requested_test_cmd is None,
        image=check.image,
        failing_tests=check.failing_tests or [],
        flaky_tests=check.flaky_tests or [],
        started_at=check.started_at,
    )


def _latest_check(db: DbSession, repository_id: uuid.UUID) -> Environment | None:
    return db.scalar(
        select(Environment)
        .where(Environment.repository_id == repository_id)
        .order_by(Environment.queued_at.desc(), Environment.id.desc())
        .limit(1)
    )


def _repository(
    db: DbSession, workspace_id: uuid.UUID, repository_id: uuid.UUID
) -> Repository:
    """The repository, if it is in this workspace; otherwise the 404."""
    repository = db.scalar(
        select(Repository).where(
            Repository.id == repository_id, Repository.workspace_id == workspace_id
        )
    )
    if repository is None:
        raise not_found()
    return repository


def _credential_ref(repository: Repository) -> CredentialRef | None:
    credential = repository.credential
    if credential is None:
        return None
    return CredentialRef(id=credential.id, name=credential.name)


def _credential_for(
    db: DbSession, workspace_id: uuid.UUID, credential_id: uuid.UUID, address: str
) -> SourceCredential:
    """The credential to clone `address` with, or a 422 on that field.

    One from another workspace answers like one that does not exist. One saved
    for another host is refused: a token is only ever sent to its own host,
    and the worker checks the same again before using it.
    """
    credential = db.scalar(
        select(SourceCredential).where(
            SourceCredential.id == credential_id,
            SourceCredential.workspace_id == workspace_id,
        )
    )
    if credential is None:
        raise ApiError(422, "invalid_credential", "That credential does not exist.")
    host = (urlsplit(address).hostname or "").lower()
    if credential.host != host:
        raise ApiError(
            422,
            "credential_host_mismatch",
            f"The credential {credential.name} is for {credential.host}, and "
            f"this repository is on {host}.",
        )
    return credential


def _out(db: DbSession, repository: Repository) -> RepositoryOut:
    return RepositoryOut(
        id=repository.id,
        name=repository.name,
        address=repository.address,
        ref=repository.ref,
        license=repository.license,
        credential=_credential_ref(repository),
        created_at=repository.created_at,
        check=_full(_latest_check(db, repository.id)),
    )


def _queue_check(
    db: DbSession,
    repository: Repository,
    access,
    request: CheckRequest,
    first: bool = False,
) -> Environment:
    return starting.start_check(
        db,
        repository,
        access.user_id,
        _clean(request.install_cmd),
        _clean(request.test_cmd),
        _clean(request.python_version),
        token_name=access.token_name,
        first=first,
    )


@router.get("/repositories", response_model=RepositoryList, responses=_ERRORS)
def list_repositories(access: WorkspaceMember, db: Db) -> RepositoryList:
    workspace_id = access.workspace.id
    repositories = db.scalars(
        select(Repository)
        .where(Repository.workspace_id == workspace_id)
        .order_by(Repository.name)
    ).all()
    # The newest check of each repository, in one query.
    latest = {
        check.repository_id: check
        for check in db.scalars(
            select(Environment)
            .where(Environment.workspace_id == workspace_id)
            .ext(distinct_on(Environment.repository_id))
            .order_by(
                Environment.repository_id,
                Environment.queued_at.desc(),
                Environment.id.desc(),
            )
        )
    }
    return RepositoryList(
        repositories=[
            RepositorySummary(
                id=r.id,
                name=r.name,
                address=r.address,
                ref=r.ref,
                credential=_credential_ref(r),
                created_at=r.created_at,
                check=_summary(latest.get(r.id)),
            )
            for r in repositories
        ]
    )


@router.post(
    "/repositories",
    response_model=RepositoryOut,
    status_code=201,
    responses=_ERRORS,
)
def add_repository(
    body: RepositoryCreate,
    access: EditorAccess,
    db: Db,
    jobs: Jobs,
    resolve: HostResolver,
) -> RepositoryOut:
    """Add a repository and queue its first environment check."""
    try:
        checked = check_address(body.address, resolve)
    except AddressRefused as exc:
        raise ApiError(422, "invalid_address", str(exc)) from exc

    repository = Repository(
        workspace_id=access.workspace.id,
        name=_clean(body.name) or _name_from(checked.address),
        address=checked.address,
        ref=_clean(body.ref),
        created_by=access.user_id,
    )
    if body.credential_id is not None:
        repository.credential = _credential_for(
            db, access.workspace.id, body.credential_id, checked.address
        )
    db.add(repository)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "name_taken",
            f"This workspace already has a repository named {repository.name}.",
        ) from exc
    check = _queue_check(db, repository, access, CheckRequest(), first=True)
    log(db, access, "repository.added", ("repository", repository.id, repository.name))
    # Committed before the job is sent: a worker must be able to find the row.
    db.commit()
    jobs.check_environment(check.id)
    return _out(db, repository)


@router.get(
    "/repositories/{repository_id}", response_model=RepositoryOut, responses=_ERRORS
)
def get_repository(
    repository_id: uuid.UUID, access: WorkspaceMember, db: Db
) -> RepositoryOut:
    return _out(db, _repository(db, access.workspace.id, repository_id))


@router.patch(
    "/repositories/{repository_id}", response_model=RepositoryOut, responses=_ERRORS
)
def update_repository(
    repository_id: uuid.UUID, body: RepositoryUpdate, access: EditorAccess, db: Db
) -> RepositoryOut:
    """Change the name, the branch, tag or commit, the licence, or the
    credential. Does not start a check.
    """
    repository = _repository(db, access.workspace.id, repository_id)
    before = (
        repository.name,
        repository.ref,
        repository.license,
        repository.credential_id,
    )
    if "credential_id" in body.model_fields_set:
        repository.credential = (
            None
            if body.credential_id is None
            else _credential_for(
                db, access.workspace.id, body.credential_id, repository.address
            )
        )
    if "name" in body.model_fields_set and body.name is not None:
        repository.name = body.name.strip()
    if "ref" in body.model_fields_set:
        repository.ref = _clean(body.ref)
    if "license" in body.model_fields_set:
        repository.license = _clean(body.license)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ApiError(
            409,
            "name_taken",
            "This workspace already has a repository with that name.",
        ) from exc
    after = (
        repository.name,
        repository.ref,
        repository.license,
        repository.credential_id,
    )
    changed = [
        what
        for what, was, now in zip(
            ("name", "branch", "licence", "credential"), before, after, strict=True
        )
        if was != now
    ]
    if changed:
        log(
            db,
            access,
            "repository.changed",
            ("repository", repository.id, repository.name),
            changed=changed,
        )
    return _out(db, repository)


@router.delete("/repositories/{repository_id}", status_code=204, responses=_ERRORS)
def delete_repository(
    repository_id: uuid.UUID, access: EditorAccess, db: Db
) -> Response:
    """Remove the repository with its checks, its runs and their tasks. A
    check in progress finds its record gone and stops.

    Refused while a run is in progress: a run spends model usage, and its
    tasks would vanish as they were being made. Stop it first.
    """
    repository = _repository(db, access.workspace.id, repository_id)
    in_progress = db.scalar(
        select(Run.id).where(
            Run.repository_id == repository.id,
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.STOPPING)),
        )
    )
    if in_progress is not None:
        raise ApiError(
            409,
            "run_in_progress",
            f"{repository.name} has a run in progress. Stop it, or wait for "
            "it to end, before removing the repository.",
        )
    held = sets_holding(db, repository.id)
    if held:
        # A frozen version never changes, so what it points at stays.
        raise ApiError(
            409,
            "in_frozen_set",
            f"{repository.name} has tasks in a frozen version of "
            f"{', '.join(held)}, so it cannot be removed.",
        )
    log(
        db, access, "repository.removed", ("repository", repository.id, repository.name)
    )
    db.delete(repository)
    return Response(status_code=204)


@router.post(
    "/repositories/{repository_id}/check",
    response_model=RepositoryOut,
    status_code=202,
    responses=_ERRORS,
)
def check_repository(
    repository_id: uuid.UUID,
    body: CheckRequest,
    access: EditorAccess,
    db: Db,
    jobs: Jobs,
) -> RepositoryOut:
    """Queue an environment check. If one is already queued or running, that
    one is returned and no second check is started.
    """
    repository = _repository(db, access.workspace.id, repository_id)
    latest = _latest_check(db, repository.id)
    if latest is not None and latest.status in _ACTIVE:
        return _out(db, repository)
    check = _queue_check(db, repository, access, body)
    db.commit()
    jobs.check_environment(check.id)
    return _out(db, repository)
