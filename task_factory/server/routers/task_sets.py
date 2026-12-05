"""Task sets (docs/PLATFORM_SLICES.md, P7): a named list of approved tasks,
and frozen versions of it.

A set has a working list, which changes, and versions, which do not. A
version records, for each task, the revision that was current and approved
when it was frozen. There is no route that changes a version: its rows are
written once, by `freeze`, in one transaction.

A version never holds a revision nobody approved. Freezing is refused while
any task in the working list is not approved: fail closed.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    Evaluation,
    Repository,
    ReviewStatus,
    Run,
    Task,
    TaskRevision,
    TaskSet,
    TaskSetTask,
    TaskSetVersion,
    TaskSetVersionItem,
    TaskStatus,
)
from task_factory.server.auditing import log
from task_factory.server.deps import Db, EditorAccess, WorkspaceMember
from task_factory.server.errors import ApiError, not_found
from task_factory.server.routers.tasks import (
    DownloadFormat,
    _file_part,
    export_rules,
    user_ref,
)
from task_factory.server.schemas import (
    ErrorOut,
    RepositoryRef,
    SetMix,
    SetTask,
    SetVersionItem,
    SetVersionOut,
    SetVersionSummary,
    TaskSetAdd,
    TaskSetCreate,
    TaskSetFreeze,
    TaskSetOut,
    TaskSetSummary,
    TaskSetUpdate,
    WorkspaceRef,
)
from task_factory.utils import export_settings as exports
from task_factory.utils import harbor, swe_bench, task_package
from task_factory.utils.task_package import PackageInvalid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["task sets"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}
_ZIP = {200: {"content": {"application/zip": {}}}}


def _set(db: DbSession, workspace_id: uuid.UUID, set_id: uuid.UUID) -> TaskSet:
    """The set, if it is in this workspace; otherwise the 404."""
    task_set = db.scalar(
        select(TaskSet).where(
            TaskSet.id == set_id, TaskSet.workspace_id == workspace_id
        )
    )
    if task_set is None:
        raise not_found()
    return task_set


def _name_taken(exc: IntegrityError) -> ApiError:
    error = ApiError(
        409, "name_taken", "This workspace already has a task set with that name."
    )
    error.__cause__ = exc
    return error


def _working(db: DbSession, set_id: uuid.UUID) -> list[tuple[Task, Repository]]:
    """The working list, in the order tasks were added."""
    return list(
        db.execute(
            select(Task, Repository)
            .join(TaskSetTask, TaskSetTask.task_id == Task.id)
            .join(Repository, Repository.id == Task.repository_id)
            .where(TaskSetTask.task_set_id == set_id)
            .order_by(TaskSetTask.added_at, Task.id)
        ).all()
    )


def _versions(db: DbSession, set_id: uuid.UUID) -> list[TaskSetVersion]:
    """Newest first."""
    return list(
        db.scalars(
            select(TaskSetVersion)
            .where(TaskSetVersion.task_set_id == set_id)
            .order_by(TaskSetVersion.number.desc())
        )
    )


def _frozen(db: DbSession, version: TaskSetVersion | None) -> dict[uuid.UUID, int]:
    """task -> revision in a version; empty when there is none."""
    if version is None:
        return {}
    return dict(
        db.execute(
            select(TaskSetVersionItem.task_id, TaskSetVersionItem.revision).where(
                TaskSetVersionItem.version_id == version.id
            )
        ).all()
    )


def _approved(task: Task) -> bool:
    return (
        task.status is TaskStatus.ACCEPTED
        and task.review_status is ReviewStatus.APPROVED
        and task.current_revision is not None
    )


def _difference(
    now: dict[uuid.UUID, int | None], frozen: dict[uuid.UUID, int]
) -> tuple[int, int, int]:
    """(added, removed, changed) of the working list against a version."""
    added = len(now.keys() - frozen.keys())
    removed = len(frozen.keys() - now.keys())
    changed = sum(
        1 for task_id in now.keys() & frozen.keys() if now[task_id] != frozen[task_id]
    )
    return added, removed, changed


def _standing(
    tasks: list[Task], latest: TaskSetVersion | None, frozen: dict[uuid.UUID, int]
) -> tuple[str, str | None, tuple[int, int, int]]:
    """(state, why it cannot be frozen, what a freeze would record)."""
    now = {task.id: task.current_revision for task in tasks}
    difference = _difference(now, frozen)
    differs = any(difference)
    state = "draft" if latest is None else ("changed" if differs else "frozen")
    if not tasks:
        blocked = "empty"
    elif not all(_approved(task) for task in tasks):
        blocked = "unapproved"
    elif latest is not None and not differs:
        blocked = "unchanged"
    else:
        blocked = None
    return state, blocked, difference


def _version_summary(
    version: TaskSetVersion, count: int, evaluations: int = 0
) -> SetVersionSummary:
    return SetVersionSummary(
        evaluations=evaluations,
        number=version.number,
        frozen_at=version.frozen_at,
        frozen_by=user_ref(version.freezer),
        task_count=count,
        added=version.added,
        removed=version.removed,
        changed=version.changed,
        note=version.note,
    )


def _summary(
    task_set: TaskSet, count: int, state: str, latest: TaskSetVersion | None
) -> dict:
    return {
        "id": task_set.id,
        "name": task_set.name,
        "description": task_set.description,
        "task_count": count,
        "state": state,
        "latest_version": latest.number if latest else None,
        "created_by": user_ref(task_set.creator),
        "created_at": task_set.created_at,
    }


def _out(db: DbSession, task_set: TaskSet) -> TaskSetOut:
    working = _working(db, task_set.id)
    tasks = [task for task, _ in working]
    versions = _versions(db, task_set.id)
    latest = versions[0] if versions else None
    frozen = _frozen(db, latest)
    state, blocked, (added, removed, changed) = _standing(tasks, latest, frozen)
    counts = dict(
        db.execute(
            select(TaskSetVersionItem.version_id, func.count())
            .where(TaskSetVersionItem.version_id.in_([v.id for v in versions]))
            .group_by(TaskSetVersionItem.version_id)
        ).all()
    )
    evaluated = dict(
        db.execute(
            select(Evaluation.version_id, func.count())
            .where(Evaluation.version_id.in_([v.id for v in versions]))
            .group_by(Evaluation.version_id)
        ).all()
    )
    return TaskSetOut(
        **_summary(task_set, len(tasks), state, latest),
        tasks=[
            SetTask(
                id=task.id,
                title=task.title,
                type=task.type,
                size=task.size,
                area=task.area,
                repository=RepositoryRef(id=repository.id, name=repository.name),
                review_status=task.review_status.value if task.review_status else None,
                current_revision=task.current_revision,
                frozen_revision=frozen.get(task.id),
            )
            for task, repository in working
        ],
        mix=SetMix(
            types=dict(Counter(task.type for task in tasks)),
            sizes=dict(Counter(task.size for task in tasks)),
            areas=len({task.area for task in tasks}),
            repositories=sorted({repository.name for _, repository in working}),
        ),
        versions=[
            _version_summary(v, counts.get(v.id, 0), evaluated.get(v.id, 0))
            for v in versions
        ],
        freeze_blocked=blocked,
        pending_added=added,
        pending_removed=removed,
        pending_changed=changed,
    )


def _addable(
    db: DbSession, workspace_id: uuid.UUID, task_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    """The ids, once each and in the order given, if every one is an
    approved task of this workspace. One that is not refuses them all:
    nothing is added in part. Changes nothing.
    """
    wanted = list(dict.fromkeys(task_ids))
    tasks = db.scalars(
        select(Task).where(Task.id.in_(wanted), Task.workspace_id == workspace_id)
    ).all()
    if len(tasks) != len(wanted):
        # Another workspace's task answers like one that does not exist.
        raise ApiError(
            422,
            "invalid_tasks",
            "Some of the chosen tasks do not exist. Nothing was added.",
        )
    unapproved = [task for task in tasks if not _approved(task)]
    if unapproved:
        raise ApiError(
            422,
            "not_approved",
            f"{len(unapproved)} of the chosen tasks "
            f"{'is' if len(unapproved) == 1 else 'are'} not approved. Only "
            "approved tasks can be put in a set, so nothing was added.",
        )
    return wanted


def _add(
    db: DbSession, task_set: TaskSet, wanted: list[uuid.UUID], user_id: uuid.UUID
) -> None:
    """Put tasks already checked by `_addable` in the working list. One
    that is there already stays where it is.
    """
    already = set(
        db.scalars(
            select(TaskSetTask.task_id).where(TaskSetTask.task_set_id == task_set.id)
        )
    )
    # Each a moment after the one before, so they keep the order chosen.
    now = datetime.now(UTC)
    for offset, task_id in enumerate(t for t in wanted if t not in already):
        db.add(
            TaskSetTask(
                task_set_id=task_set.id,
                task_id=task_id,
                added_by=user_id,
                added_at=now + timedelta(microseconds=offset),
            )
        )
    db.flush()


# --- sets --------------------------------------------------------------------------


@router.get("/task-sets", response_model=list[TaskSetSummary], responses=_ERRORS)
def list_sets(access: WorkspaceMember, db: Db) -> list[TaskSetSummary]:
    """The workspace's sets, by name, each with how it stands."""
    sets = db.scalars(
        select(TaskSet)
        .where(TaskSet.workspace_id == access.workspace.id)
        .order_by(func.lower(TaskSet.name), TaskSet.id)
    ).all()
    listed = []
    for task_set in sets:
        tasks = [task for task, _ in _working(db, task_set.id)]
        versions = _versions(db, task_set.id)
        latest = versions[0] if versions else None
        state, _, _ = _standing(tasks, latest, _frozen(db, latest))
        listed.append(TaskSetSummary(**_summary(task_set, len(tasks), state, latest)))
    return listed


@router.post(
    "/task-sets", response_model=TaskSetOut, status_code=201, responses=_ERRORS
)
def create_set(body: TaskSetCreate, access: EditorAccess, db: Db) -> TaskSetOut:
    """A new set, with the tasks named in its working list, if any."""
    # Checked before the set is made: a refusal must leave no set behind.
    wanted = _addable(db, access.workspace.id, body.task_ids)
    task_set = TaskSet(
        workspace_id=access.workspace.id,
        name=body.name.strip(),
        description=body.description.strip(),
        created_by=access.user_id,
        created_at=datetime.now(UTC),
    )
    db.add(task_set)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    _add(db, task_set, wanted, access.user_id)
    log(
        db,
        access,
        "task_set.created",
        ("task_set", task_set.id, task_set.name),
        tasks=len(wanted),
    )
    return _out(db, task_set)


@router.get("/task-sets/{set_id}", response_model=TaskSetOut, responses=_ERRORS)
def read_set(set_id: uuid.UUID, access: WorkspaceMember, db: Db) -> TaskSetOut:
    return _out(db, _set(db, access.workspace.id, set_id))


@router.patch("/task-sets/{set_id}", response_model=TaskSetOut, responses=_ERRORS)
def update_set(
    set_id: uuid.UUID, body: TaskSetUpdate, access: EditorAccess, db: Db
) -> TaskSetOut:
    """Rename or describe. Touches no version."""
    task_set = _set(db, access.workspace.id, set_id)
    before = (task_set.name, task_set.description)
    if body.name is not None:
        task_set.name = body.name.strip()
    if body.description is not None:
        task_set.description = body.description.strip()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    changed = [
        what
        for what, was, now in zip(
            ("name", "description"),
            before,
            (task_set.name, task_set.description),
            strict=True,
        )
        if was != now
    ]
    if changed:
        log(
            db,
            access,
            "task_set.changed",
            ("task_set", task_set.id, task_set.name),
            changed=changed,
        )
    return _out(db, task_set)


@router.delete("/task-sets/{set_id}", status_code=204, responses=_ERRORS)
def delete_set(set_id: uuid.UUID, access: EditorAccess, db: Db) -> Response:
    """Remove a set that has no frozen version. One that has is a record
    others point at, and stays.
    """
    task_set = _set(db, access.workspace.id, set_id)
    if _versions(db, task_set.id):
        raise ApiError(
            409,
            "set_is_frozen",
            f"{task_set.name} has a frozen version, so it cannot be deleted.",
        )
    log(db, access, "task_set.removed", ("task_set", task_set.id, task_set.name))
    db.delete(task_set)
    return Response(status_code=204)


# --- the working list --------------------------------------------------------------


@router.post("/task-sets/{set_id}/tasks", response_model=TaskSetOut, responses=_ERRORS)
def add_tasks(
    set_id: uuid.UUID, body: TaskSetAdd, access: EditorAccess, db: Db
) -> TaskSetOut:
    """Add approved tasks to the working list. A task already in it stays."""
    task_set = _set(db, access.workspace.id, set_id)
    wanted = _addable(db, access.workspace.id, body.task_ids)
    _add(db, task_set, wanted, access.user_id)
    log(
        db,
        access,
        "task_set.tasks_added",
        ("task_set", task_set.id, task_set.name),
        tasks=len(wanted),
    )
    return _out(db, task_set)


@router.delete(
    "/task-sets/{set_id}/tasks/{task_id}", response_model=TaskSetOut, responses=_ERRORS
)
def remove_task(
    set_id: uuid.UUID, task_id: uuid.UUID, access: EditorAccess, db: Db
) -> TaskSetOut:
    """Take a task out of the working list. Versions that hold it keep it."""
    task_set = _set(db, access.workspace.id, set_id)
    removed = db.execute(
        delete(TaskSetTask).where(
            TaskSetTask.task_set_id == task_set.id, TaskSetTask.task_id == task_id
        )
    )
    if removed.rowcount != 1:
        raise not_found()
    log(
        db,
        access,
        "task_set.task_removed",
        ("task_set", task_set.id, task_set.name),
        task=db.scalar(select(Task.title).where(Task.id == task_id)) or "",
    )
    return _out(db, task_set)


# --- versions ----------------------------------------------------------------------

_BLOCKED = {
    "empty": "A set with no tasks cannot be frozen.",
    "unapproved": "Every task in the set must be approved before it is frozen. "
    "Approve the ones marked, or remove them.",
    "unchanged": "Nothing has changed since the newest version.",
}


@router.post(
    "/task-sets/{set_id}/versions",
    response_model=TaskSetOut,
    status_code=201,
    responses=_ERRORS,
)
def freeze(
    set_id: uuid.UUID, body: TaskSetFreeze, access: EditorAccess, db: Db
) -> TaskSetOut:
    """Freeze the working list as the next version: each task at the
    revision that is current and approved now. Written once, here, and never
    changed.
    """
    # The set's row is held for the rest of the request, so two freezes
    # cannot take the same number, and the list cannot change under this.
    task_set = db.scalar(
        select(TaskSet)
        .where(TaskSet.id == set_id, TaskSet.workspace_id == access.workspace.id)
        .with_for_update()
    )
    if task_set is None:
        raise not_found()
    # The tasks too: a task approved now must not be edited before its
    # revision is written down.
    tasks = list(
        db.scalars(
            select(Task)
            .join(TaskSetTask, TaskSetTask.task_id == Task.id)
            .where(TaskSetTask.task_set_id == task_set.id)
            .order_by(TaskSetTask.added_at, Task.id)
            .with_for_update(of=Task)
        )
    )
    versions = _versions(db, task_set.id)
    latest = versions[0] if versions else None
    _, blocked, (added, removed, changed) = _standing(
        tasks, latest, _frozen(db, latest)
    )
    if blocked is not None:
        raise ApiError(409, f"freeze_{blocked}", _BLOCKED[blocked])
    version = TaskSetVersion(
        task_set_id=task_set.id,
        number=(latest.number if latest else 0) + 1,
        note=body.note.strip(),
        added=added,
        removed=removed,
        changed=changed,
        frozen_by=access.user_id,
        frozen_at=datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    for position, task in enumerate(tasks, start=1):
        db.add(
            TaskSetVersionItem(
                version_id=version.id,
                task_id=task.id,
                revision=task.current_revision,
                position=position,
            )
        )
    db.flush()
    log(
        db,
        access,
        "task_set.frozen",
        ("task_set", task_set.id, task_set.name),
        version=version.number,
        tasks=len(tasks),
    )
    logger.info(
        "user %s froze version %d of task set %s with %d tasks",
        access.user_id,
        version.number,
        task_set.id,
        len(tasks),
    )
    return _out(db, task_set)


def _version(db: DbSession, task_set: TaskSet, number: int) -> TaskSetVersion:
    version = db.scalar(
        select(TaskSetVersion).where(
            TaskSetVersion.task_set_id == task_set.id, TaskSetVersion.number == number
        )
    )
    if version is None:
        raise not_found()
    return version


def _items(db: DbSession, version: TaskSetVersion):
    """A version's tasks, in their frozen order, each with the revision
    frozen.
    """
    return db.execute(
        select(TaskSetVersionItem, Task, Repository, Run, TaskRevision)
        .join(Task, Task.id == TaskSetVersionItem.task_id)
        .join(Repository, Repository.id == Task.repository_id)
        .join(Run, Run.id == Task.run_id)
        .join(
            TaskRevision,
            (TaskRevision.task_id == TaskSetVersionItem.task_id)
            & (TaskRevision.number == TaskSetVersionItem.revision),
        )
        .where(TaskSetVersionItem.version_id == version.id)
        .order_by(TaskSetVersionItem.position)
    ).all()


@router.get(
    "/task-sets/{set_id}/versions/{number}",
    response_model=SetVersionOut,
    responses=_ERRORS,
)
def read_version(
    set_id: uuid.UUID, number: int, access: WorkspaceMember, db: Db
) -> SetVersionOut:
    """A frozen version: its tasks at the revisions frozen."""
    task_set = _set(db, access.workspace.id, set_id)
    version = _version(db, task_set, number)
    rows = _items(db, version)
    summary = _version_summary(version, len(rows))
    return SetVersionOut(
        **summary.model_dump(),
        task_set=WorkspaceRef(id=task_set.id, name=task_set.name),
        items=[
            SetVersionItem(
                task_id=task.id,
                title=task.title,
                type=task.type,
                size=task.size,
                area=task.area,
                repository=RepositoryRef(id=repository.id, name=repository.name),
                revision=item.revision,
                current_revision=task.current_revision,
            )
            for item, task, repository, _, _ in rows
        ],
    )


@router.get(
    "/task-sets/{set_id}/versions/{number}/download",
    response_class=Response,
    responses={**_ERRORS, **_ZIP},
)
def download_version(
    set_id: uuid.UUID,
    number: int,
    access: WorkspaceMember,
    db: Db,
    format: Annotated[DownloadFormat, Query()] = "packages",
) -> Response:
    """The version as one zip: a folder for each task, holding the revision
    that was frozen, and a list of what is in it. If one package cannot be
    read, nothing is downloaded: a version is never downloaded in part.

    With `format=swe-bench`, the same revisions as records in the shape
    SWE-bench uses (docs/PLATFORM_SLICES.md, P12). A task that does not fit
    that shape is left out and listed in the download with the reason.
    With `format=harbor`, the same revisions as Harbor task folders
    (docs/SRS.md, TSK-15), by the same rule.
    """
    # A version holds approved revisions whatever the workspace allows; the
    # settings decide who may download it and what is left out.
    rules, parts = export_rules(access)
    task_set = _set(db, access.workspace.id, set_id)
    version = _version(db, task_set, number)
    rows = _items(db, version)
    if format == swe_bench.FORMAT:
        return _download_records(db, access, task_set, version, rows, rules)
    if format == harbor.FORMAT:
        return _download_harbor(db, access, task_set, version, rows, rules)
    packages: list[tuple[str, object]] = []
    contents = []
    used: set[str] = set()
    for item, task, repository, run, revision in rows:
        folder = (
            f"{_file_part(repository.name)}/"
            f"{run.queued_at:%Y%m%d-%H%M%S}-{_file_part(task.slug)}"
        )
        if folder in used:
            folder = f"{folder}-{task.id.hex[:8]}"
        used.add(folder)
        packages.append((folder, revision.package))
        contents.append(
            {
                "folder": folder,
                "task_id": str(task.id),
                "title": task.title,
                "revision": item.revision,
            }
        )
    manifest = {
        "task_set": task_set.name,
        "version": version.number,
        "frozen_at": version.frozen_at.isoformat(),
        # What each task here is without, by the workspace's export settings.
        "left_out": parts,
        "tasks": contents,
    }
    try:
        data = task_package.zip_packages(
            packages,
            {"task-set.json": json.dumps(manifest, indent=2) + "\n"},
            rules,
            parts,
        )
    except PackageInvalid as exc:
        logger.error("version %s could not be downloaded: %s", version.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "One of this version's tasks has a stored package that cannot be "
            "read. Nothing was downloaded.",
        ) from exc
    log(
        db,
        access,
        "export.version",
        ("task_set", task_set.id, task_set.name),
        version=version.number,
        format="packages",
        left_out=parts,
    )
    logger.info(
        "user %s downloaded version %d of task set %s",
        access.user_id,
        version.number,
        task_set.id,
    )
    name = (
        f"{_file_part(task_set.name)}-v{version.number}"
        f"{'-partial' if parts else ''}.zip"
    )
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def _download_records(
    db: DbSession, access, task_set: TaskSet, version, rows, rules
) -> Response:
    """The version's frozen revisions as SWE-bench style records."""
    user_id = access.user_id
    items = [
        swe_bench.Item(
            task_id=str(task.id),
            revision=item.revision,
            title=task.title,
            created_at=revision.created_at,
            files=revision.package,
        )
        for item, task, _repository, _run, revision in rows
    ]
    about = {
        "task_set": task_set.name,
        "version": version.number,
        "frozen_at": version.frozen_at.isoformat(),
    }
    try:
        # Each package is checked before any is judged to fit the shape, so
        # "nothing fits" is never said of a version that cannot be read.
        fits = 0
        for item in items:
            try:
                swe_bench.record(item)
                fits += 1
            except swe_bench.LeftOut:
                pass
        if not fits:
            raise ApiError(
                409,
                "not_exportable",
                "None of this version's tasks can be written as a SWE-bench "
                "style record. " + swe_bench.BUG_FIX_LEFT_OUT,
            )
        data = swe_bench.export(items, about, rules["include_patch"])
    except PackageInvalid as exc:
        logger.error("version %s could not be downloaded: %s", version.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "One of this version's tasks has a stored package that cannot be "
            "read. Nothing was downloaded.",
        ) from exc
    log(
        db,
        access,
        "export.version",
        ("task_set", task_set.id, task_set.name),
        version=version.number,
        format="swe-bench",
        left_out=[exports.PATCH] if not rules["include_patch"] else [],
    )
    logger.info(
        "user %s downloaded version %d of task set %s as SWE-bench style records",
        user_id,
        version.number,
        task_set.id,
    )
    name = f"{_file_part(task_set.name)}-v{version.number}-swe-bench.zip"
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def _download_harbor(
    db: DbSession, access, task_set: TaskSet, version, rows, rules
) -> Response:
    """The version's frozen revisions as Harbor tasks, each with its
    repository's licence.
    """
    if not rules["include_patch"]:
        raise ApiError(409, "not_exportable", harbor.PATCH_LEFT_OUT)
    items = [
        harbor.Item(
            task_id=str(task.id),
            title=task.title,
            files=revision.package,
            license=repository.license,
        )
        for _item, task, repository, _run, revision in rows
    ]
    about = {
        "task_set": task_set.name,
        "version": version.number,
        "frozen_at": version.frozen_at.isoformat(),
    }
    try:
        data = harbor.zip_tasks(items, about)
    except harbor.LeftOut as reason:
        raise ApiError(
            409,
            "not_exportable",
            "None of this version's tasks can be written as a Harbor task. "
            + str(reason),
        ) from None
    except PackageInvalid as exc:
        logger.error("version %s could not be downloaded: %s", version.id, exc)
        raise ApiError(
            500,
            "package_unreadable",
            "One of this version's tasks has a stored package that cannot be "
            "read. Nothing was downloaded.",
        ) from exc
    log(
        db,
        access,
        "export.version",
        ("task_set", task_set.id, task_set.name),
        version=version.number,
        format=harbor.FORMAT,
        left_out=[],
    )
    logger.info(
        "user %s downloaded version %d of task set %s as Harbor tasks",
        access.user_id,
        version.number,
        task_set.id,
    )
    name = f"{_file_part(task_set.name)}-v{version.number}-harbor.zip"
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def sets_holding(db: DbSession, repository_id: uuid.UUID) -> list[str]:
    """The names of the sets with a frozen version that holds a task of
    this repository. Such a repository cannot be removed.
    """
    return list(
        db.scalars(
            select(TaskSet.name)
            .join(TaskSetVersion, TaskSetVersion.task_set_id == TaskSet.id)
            .join(
                TaskSetVersionItem, TaskSetVersionItem.version_id == TaskSetVersion.id
            )
            .join(Task, Task.id == TaskSetVersionItem.task_id)
            .where(Task.repository_id == repository_id)
            .distinct()
            .order_by(TaskSet.name)
        )
    )
