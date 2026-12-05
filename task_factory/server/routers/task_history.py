"""Editing a task, and its history (docs/PLATFORM_SLICES.md, P5b).

An edit is stored and handed to a worker, which validates it with the same
checks that accept a generated task. This module never decides whether an
edit is good: it records what was submitted and reads back what the worker
found. A revision is added here only by restoring one, which copies a
package that already passed.

Every route is under a workspace and every query filters by it, so a task in
another workspace answers exactly like one that does not exist.
"""

from __future__ import annotations

import difflib
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import selectinload, undefer

from task_factory.dal.models import (
    EditStatus,
    RevisionOrigin,
    Task,
    TaskEdit,
    TaskReview,
    TaskRevision,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server.auditing import log
from task_factory.server.deps import Db, EditorAccess, Jobs, WorkspaceMember
from task_factory.server.errors import ApiError, not_found
from task_factory.server.routers.tasks import (
    checks_out,
    edit_summary,
    package_out,
    user_ref,
)
from task_factory.server.schemas import (
    EditList,
    EditOut,
    ErrorOut,
    FileDiff,
    RevisionCompare,
    RevisionList,
    RevisionOut,
    RevisionSummary,
    TaskEditCreate,
    TaskFile,
)
from task_factory.utils import task_package
from task_factory.utils.task_package import PackageInvalid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["task history"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}

# An edit in one of these states has not finished.
_ACTIVE = (EditStatus.QUEUED, EditStatus.RUNNING)

# The files of a package that a person writes or edits, in the order they
# are compared. `evidence.json` and `task.toml` are written by the engine
# from the others and are not compared.
_COMPARED = (task_package.INSTRUCTION, task_package.SETUP_PATCH, task_package.PATCH)


def _task(
    db: DbSession, workspace_id: uuid.UUID, task_id: uuid.UUID, lock: bool = False
) -> Task:
    """The task, if it is in this workspace; otherwise the 404."""
    query = select(Task).where(Task.id == task_id, Task.workspace_id == workspace_id)
    task = db.scalar(query.with_for_update() if lock else query)
    if task is None:
        raise not_found()
    return task


def _revision(db: DbSession, task: Task, number: int) -> TaskRevision:
    revision = db.scalar(
        select(TaskRevision)
        .where(TaskRevision.task_id == task.id, TaskRevision.number == number)
        .options(undefer(TaskRevision.package), selectinload(TaskRevision.author))
    )
    if revision is None:
        raise not_found()
    return revision


def _latest_reviews(db: DbSession, task: Task) -> dict[int, str]:
    """The latest review decision on each revision of the task."""
    latest: dict[int, str] = {}
    rows = db.execute(
        select(TaskReview.revision, TaskReview.decision)
        .where(TaskReview.task_id == task.id)
        .order_by(TaskReview.created_at, TaskReview.id)
    )
    for number, decision in rows:
        latest[number] = decision.value
    return latest


def _revision_summary(
    revision: TaskRevision, task: Task, reviews: dict[int, str]
) -> RevisionSummary:
    return RevisionSummary(
        number=revision.number,
        origin=revision.origin.value,
        by=user_ref(revision.author),
        at=revision.created_at,
        current=revision.number == task.current_revision,
        review=reviews.get(revision.number),
    )


def _editable(task: Task) -> None:
    if task.status is not TaskStatus.ACCEPTED or task.current_revision is None:
        raise ApiError(
            409,
            "not_editable",
            "Only a task the checks accepted can be edited or restored.",
        )


def _no_edit_in_progress(db: DbSession, task: Task) -> None:
    active = db.scalar(
        select(TaskEdit.id).where(
            TaskEdit.task_id == task.id, TaskEdit.status.in_(_ACTIVE)
        )
    )
    if active is not None:
        raise ApiError(
            409,
            "edit_in_progress",
            "An edit of this task is being validated. Wait for it to finish.",
        )


def _edit_out(edit: TaskEdit) -> EditOut:
    return EditOut(
        **edit_summary(edit).model_dump(),
        checks=checks_out(edit.checks),
        log_tail=edit.log_tail,
        instruction=edit.instruction,
        patch=edit.patch,
        tests=[
            TaskFile(path=path, content=content)
            for path, content in sorted((edit.tests or {}).items())
        ],
    )


# --- edits ---------------------------------------------------------------------


@router.post(
    "/tasks/{task_id}/edits",
    response_model=EditOut,
    status_code=202,
    responses=_ERRORS,
)
def submit_edit(
    task_id: uuid.UUID,
    body: TaskEditCreate,
    access: EditorAccess,
    db: Db,
    jobs: Jobs,
) -> EditOut:
    """Store an edit of the task's current revision and queue its validation.

    The task is not changed here. It changes only if the edit passes the same
    checks that accept a generated task, which a worker runs.
    """
    # Locked for the rest of the request, so two edits submitted together
    # cannot both find the task free.
    task = _task(db, access.workspace.id, task_id, lock=True)
    _editable(task)
    if body.based_on != task.current_revision:
        raise ApiError(
            409,
            "revision_changed",
            "This task has changed since you opened it. Open it again and "
            "make your changes to what it is now.",
        )
    _no_edit_in_progress(db, task)

    current = _revision(db, task, task.current_revision)
    try:
        view = task_package.read(current.package)
    except PackageInvalid as exc:
        logger.error("task %s has an unusable package: %s", task.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "This task's stored package cannot be read, so it cannot be edited.",
        ) from exc

    tests = {file.path: file.content for file in body.tests}
    if len(tests) != len(body.tests) or set(tests) != set(view.tests):
        raise ApiError(
            422,
            "tests_changed",
            "An edit changes the content of the task's test files. It cannot "
            "add, remove or rename one.",
        )
    if (
        body.instruction == view.instruction
        and body.patch == view.patch
        and tests == view.tests
    ):
        raise ApiError(422, "nothing_changed", "Nothing was changed.")

    edit = TaskEdit(
        workspace_id=task.workspace_id,
        task_id=task.id,
        based_on=task.current_revision,
        instruction=body.instruction,
        patch=body.patch,
        tests=tests,
        status=EditStatus.QUEUED,
        created_by=access.user_id,
        # Set here, not left to the database's default: see `_queue_check`.
        queued_at=datetime.now(UTC),
    )
    db.add(edit)
    db.flush()
    edit_id = edit.id
    log(
        db,
        access,
        "task.edit_submitted",
        ("task", task.id, task.title),
        revision=edit.based_on,
    )
    logger.info(
        "user %s submitted an edit of task %s at revision %d",
        access.user_id,
        task.id,
        edit.based_on,
    )
    # Committed before the job is sent: a worker must be able to find the row.
    db.commit()
    jobs.validate_edit(edit_id)
    return _edit_out(_edit(db, task.id, edit_id))


def _edit(db: DbSession, task_id: uuid.UUID, edit_id: uuid.UUID) -> TaskEdit:
    edit = db.scalar(
        select(TaskEdit)
        .where(TaskEdit.id == edit_id, TaskEdit.task_id == task_id)
        .options(selectinload(TaskEdit.author))
    )
    if edit is None:
        raise not_found()
    return edit


@router.get("/tasks/{task_id}/edits", response_model=EditList, responses=_ERRORS)
def list_edits(task_id: uuid.UUID, access: WorkspaceMember, db: Db) -> EditList:
    """The task's edits, newest first: those that became revisions and those
    that did not.
    """
    task = _task(db, access.workspace.id, task_id)
    edits = db.scalars(
        select(TaskEdit)
        .where(TaskEdit.task_id == task.id)
        .options(selectinload(TaskEdit.author))
        .order_by(TaskEdit.queued_at.desc(), TaskEdit.id.desc())
    )
    return EditList(edits=[edit_summary(edit) for edit in edits])


@router.get(
    "/tasks/{task_id}/edits/{edit_id}", response_model=EditOut, responses=_ERRORS
)
def get_edit(
    task_id: uuid.UUID, edit_id: uuid.UUID, access: WorkspaceMember, db: Db
) -> EditOut:
    task = _task(db, access.workspace.id, task_id)
    return _edit_out(_edit(db, task.id, edit_id))


# --- revisions -----------------------------------------------------------------


@router.get(
    "/tasks/{task_id}/revisions", response_model=RevisionList, responses=_ERRORS
)
def list_revisions(task_id: uuid.UUID, access: WorkspaceMember, db: Db) -> RevisionList:
    """Every revision of the task, newest first."""
    task = _task(db, access.workspace.id, task_id)
    reviews = _latest_reviews(db, task)
    revisions = db.scalars(
        select(TaskRevision)
        .where(TaskRevision.task_id == task.id)
        .options(selectinload(TaskRevision.author))
        .order_by(TaskRevision.number.desc())
    )
    return RevisionList(
        revisions=[_revision_summary(r, task, reviews) for r in revisions]
    )


@router.get(
    "/tasks/{task_id}/revisions/{number}",
    response_model=RevisionOut,
    responses=_ERRORS,
)
def get_revision(
    task_id: uuid.UUID, number: int, access: WorkspaceMember, db: Db
) -> RevisionOut:
    """One revision in full, as the task's page shows the current one."""
    task = _task(db, access.workspace.id, task_id)
    revision = _revision(db, task, number)
    package, checks = package_out(revision.package, task.id)
    return RevisionOut(
        **_revision_summary(revision, task, _latest_reviews(db, task)).model_dump(),
        package=package,
        checks=checks,
    )


def _text_diff(path: str, before: str, after: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


@router.get(
    "/tasks/{task_id}/revisions/{number}/compare",
    response_model=RevisionCompare,
    responses=_ERRORS,
)
def compare_revisions(
    task_id: uuid.UUID,
    number: int,
    access: WorkspaceMember,
    db: Db,
    base: Annotated[int, Query(alias="with", ge=1)],
) -> RevisionCompare:
    """What changed from revision `with` to this one, file by file: the
    requirement, the patches and the tests. Files that are the same are not
    listed.
    """
    task = _task(db, access.workspace.id, task_id)
    try:
        before = task_package.check_files(_revision(db, task, base).package)
        after = task_package.check_files(_revision(db, task, number).package)
    except PackageInvalid as exc:
        logger.error("task %s has an unusable package: %s", task.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "One of these revisions has a stored package that cannot be read.",
        ) from exc

    tests = sorted(
        path for path in {*before, *after} if path.startswith(task_package.TESTS_DIR)
    )
    files = [
        FileDiff(path=path, diff=diff)
        for path in (*_COMPARED, *tests)
        if (diff := _text_diff(path, before.get(path, ""), after.get(path, "")))
    ]
    return RevisionCompare(base=base, revision=number, files=files)


def _change(package: dict) -> dict[str, int | None]:
    """Files and lines changed, as the package's own evidence records them."""
    try:
        change = task_package.read(package).evidence.get("change")
    except PackageInvalid:
        change = None
    change = change if isinstance(change, dict) else {}

    def number(key: str) -> int | None:
        value = change.get(key)
        return value if isinstance(value, int) else None

    return {
        "files_changed": number("files_changed"),
        "lines_changed": number("lines_changed"),
    }


@router.post(
    "/tasks/{task_id}/revisions/{number}/restore",
    response_model=RevisionSummary,
    status_code=201,
    responses=_ERRORS,
)
def restore_revision(
    task_id: uuid.UUID, number: int, access: EditorAccess, db: Db
) -> RevisionSummary:
    """Make an earlier revision the task again, as a new revision.

    The package is copied exactly, so it is not validated again: the same
    package passed against the same commit. Every revision that exists
    passed the checks, because an edit that fails never becomes one. The
    new revision awaits review like any other.
    """
    task = _task(db, access.workspace.id, task_id, lock=True)
    _editable(task)
    _no_edit_in_progress(db, task)
    if number == task.current_revision:
        raise ApiError(
            409, "already_current", "That revision is already what the task is."
        )
    earlier = _revision(db, task, number)
    try:
        package = task_package.check_files(earlier.package)
    except PackageInvalid as exc:
        logger.error("task %s has an unusable package: %s", task.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "That revision's stored package cannot be read, so it cannot be restored.",
        ) from exc

    revision = add_revision(
        db,
        task.id,
        task.workspace_id,
        package,
        RevisionOrigin.RESTORE,
        access.user_id,
    )
    db.execute(update(Task).where(Task.id == task.id).values(**_change(package)))
    db.flush()
    log(
        db,
        access,
        "task.revision_restored",
        ("task", task.id, task.title),
        revision=number,
    )
    logger.info(
        "user %s restored revision %d of task %s as revision %d",
        access.user_id,
        number,
        task.id,
        revision.number,
    )
    db.expire_all()
    task = _task(db, access.workspace.id, task_id)
    return _revision_summary(
        _revision(db, task, revision.number), task, _latest_reviews(db, task)
    )
