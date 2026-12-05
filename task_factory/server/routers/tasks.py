"""Tasks: the library, one task in full, and downloads
(docs/PLATFORM_SLICES.md, P4).

Nothing is generated or validated here. An accepted task's package was stored
by the worker when the task was accepted; these routes read it, show parts of
it, and hand it out unchanged. A stored package that is not usable is an
error, never a partial page or a partial download.

Review (P5) is a person's decision on a task the checks accepted: whether a
valid task is also wanted. It is recorded against the revision that was read,
it never changes whether a task is valid, and only an approved task is handed
out.

Every route is under a workspace and every query filters by it, so a task in
another workspace answers exactly like one that does not exist.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import selectinload, undefer

from task_factory.dal.models import (
    EditStatus,
    ReviewDecision,
    ReviewStatus,
    Role,
    Run,
    Task,
    TaskEdit,
    TaskReview,
    TaskRevision,
    TaskStatus,
    User,
)
from task_factory.server.auditing import log
from task_factory.server.deps import Db, EditorAccess, WorkspaceMember
from task_factory.server.errors import ApiError, not_found
from task_factory.server.schemas import (
    TASKS_PAGE_MAX,
    EditSummary,
    ErrorOut,
    RepositoryRef,
    ReviewStatusName,
    RunRef,
    TaskApprove,
    TaskCheck,
    TaskEnvironment,
    TaskExport,
    TaskFile,
    TaskList,
    TaskModel,
    TaskOut,
    TaskPackage,
    TaskReject,
    TaskReviewOut,
    TaskSizeName,
    TaskSummary,
    TaskTypeName,
    UserRef,
)
from task_factory.utils import export_settings as exports
from task_factory.utils import harbor, swe_bench, task_package
from task_factory.utils.task_package import PackageInvalid

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["tasks"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}
_ZIP = {200: {"content": {"application/zip": {}}, "description": "A zip file."}}

# The library lists tasks that were decided. A task still waiting, being
# built, or never reached is part of its run, not of the library.
_Decided = Literal["accepted", "rejected"]

# What a download holds: the stored packages, the tasks as records in the
# shape SWE-bench uses, or the tasks as Harbor tasks.
DownloadFormat = Literal["packages", "swe-bench", "harbor"]


def _refs(task: Task) -> dict[str, Any]:
    run = task.run
    return {
        "repository": RepositoryRef(id=run.repository.id, name=run.repository.name),
        "run": RunRef(id=run.id, queued_at=run.queued_at),
    }


def _summary(task: Task) -> TaskSummary:
    return TaskSummary(
        id=task.id,
        title=task.title,
        type=task.type,
        size=task.size,
        area=task.area,
        status=task.status.value,
        review_status=task.review_status.value if task.review_status else None,
        attempts=task.attempts,
        files_changed=task.files_changed,
        lines_changed=task.lines_changed,
        finished_at=task.finished_at,
        **_refs(task),
    )


def _with_refs(query):
    return query.options(
        selectinload(Task.run).selectinload(Run.repository),
        selectinload(Task.run).selectinload(Run.environment),
    )


def _with_package(query):
    """Also load each task's current revision and its package."""
    return query.options(
        selectinload(Task.revision).options(undefer(TaskRevision.package))
    )


def _task(db: DbSession, workspace_id: uuid.UUID, task_id: uuid.UUID) -> Task:
    """The task with its package, if it is in this workspace; else the 404."""
    task = db.scalar(
        _with_package(
            _with_refs(
                select(Task).where(
                    Task.id == task_id, Task.workspace_id == workspace_id
                )
            )
        )
    )
    if task is None:
        raise not_found()
    return task


def _reviews(db: DbSession, task: Task) -> list[TaskReviewOut]:
    """Every decision on the task, newest first."""
    rows = db.scalars(
        select(TaskReview)
        .where(TaskReview.task_id == task.id)
        .options(selectinload(TaskReview.user))
        .order_by(TaskReview.created_at.desc(), TaskReview.id.desc())
    )
    return [
        TaskReviewOut(
            revision=row.revision,
            decision=row.decision.value,
            note=row.note,
            by=(
                UserRef(id=row.user.id, name=row.user.name or row.user.email)
                if row.user
                else None
            ),
            at=row.created_at,
        )
        for row in rows
    ]


def _unreadable(task: Task | uuid.UUID, exc: PackageInvalid) -> ApiError:
    # The reason says which part is wrong and quotes none of the content.
    task_id = task.id if isinstance(task, Task) else task
    logger.error("task %s has an unusable package: %s", task_id, exc)
    return ApiError(
        500,
        "package_unreadable",
        "This task's stored package cannot be read, so it is not shown or downloaded.",
    )


def user_ref(user: User | None) -> UserRef | None:
    return UserRef(id=user.id, name=user.name or user.email) if user else None


def edit_summary(edit: TaskEdit) -> EditSummary:
    return EditSummary(
        id=edit.id,
        status=edit.status.value,
        based_on=edit.based_on,
        revision=edit.revision,
        error=edit.error,
        by=user_ref(edit.author),
        queued_at=edit.queued_at,
        finished_at=edit.finished_at,
    )


def _open_edit(db: DbSession, task: Task) -> EditSummary | None:
    """The newest edit of the task's current revision, unless it became a
    revision: one being validated, or one that did not pass and that its
    author may want to look at.
    """
    if task.current_revision is None:
        return None
    edit = db.scalar(
        select(TaskEdit)
        .where(
            TaskEdit.task_id == task.id,
            TaskEdit.based_on == task.current_revision,
        )
        .options(selectinload(TaskEdit.author))
        .order_by(TaskEdit.queued_at.desc(), TaskEdit.id.desc())
        .limit(1)
    )
    if edit is None or edit.status is EditStatus.VALID:
        return None
    return edit_summary(edit)


def _strings(value: object) -> list[str]:
    """A list of text from the evidence, or nothing if it is not one."""
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def package_out(
    files: object, task_id: uuid.UUID
) -> tuple[TaskPackage, list[TaskCheck]]:
    """A stored package as a page shows it, and the checks its evidence
    records. Built field by field from the stored evidence, so nothing else
    recorded there can reach a response. Used for a task's current revision
    and for any earlier one.
    """
    try:
        view = task_package.read(files)
    except PackageInvalid as exc:
        raise _unreadable(task_id, exc) from exc
    return _package_of(view), checks_out(view.evidence.get("checks"))


def _package_of(view: task_package.PackageView) -> TaskPackage:
    evidence = view.evidence
    tests = evidence.get("tests") if isinstance(evidence.get("tests"), dict) else {}
    environment = (
        evidence.get("environment")
        if isinstance(evidence.get("environment"), dict)
        else {}
    )
    baseline = (
        evidence.get("baseline") if isinstance(evidence.get("baseline"), dict) else {}
    )
    models = evidence.get("models") if isinstance(evidence.get("models"), dict) else {}
    existing = baseline.get("reliably_passing")
    return TaskPackage(
        instruction=view.instruction,
        patch=view.patch,
        setup_patch=view.setup_patch,
        tests=[TaskFile(path=p, content=c) for p, c in view.tests.items()],
        fail_to_pass=_strings(tests.get("fail_to_pass")),
        pass_to_pass=_strings(tests.get("pass_to_pass")),
        commands=_strings(evidence.get("commands")),
        environment=TaskEnvironment(
            python_version=_text(environment.get("python_version")),
            install_cmd=_text(environment.get("install_cmd")),
            test_cmd=_text(environment.get("test_cmd")),
            image=_text(environment.get("image")),
        ),
        existing_tests=existing if isinstance(existing, int) else None,
        models=[
            TaskModel(agent=agent, model=_text(info.get("model")))
            for agent, info in models.items()
            if isinstance(info, dict)
        ],
    )


def checks_out(records: object) -> list[TaskCheck]:
    """Stored check results as they are shown: name, result, whether the
    check decides, and its sentence of detail. A check's data is left out.
    """
    return [
        TaskCheck(
            name=str(check.get("name", "")),
            passed=check.get("passed") is True,
            # Fail closed: a check not marked advisory is one that decides.
            hard=check.get("hard") is not False,
            detail=str(check.get("detail", "")),
        )
        for check in (records if isinstance(records, list) else [])
        if isinstance(check, dict)
    ]


@router.get("/tasks", response_model=TaskList, responses=_ERRORS)
def list_tasks(
    access: WorkspaceMember,
    db: Db,
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
    run_id: Annotated[uuid.UUID | None, Query()] = None,
    type: Annotated[TaskTypeName | None, Query()] = None,
    size: Annotated[TaskSizeName | None, Query()] = None,
    status: Annotated[_Decided, Query()] = "accepted",
    review_status: Annotated[ReviewStatusName | None, Query()] = None,
    order: Annotated[Literal["newest", "oldest"], Query()] = "newest",
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=TASKS_PAGE_MAX)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TaskList:
    """Tasks that were decided, newest first. Accepted ones unless asked.

    With `review_status=awaiting` and `order=oldest` this is the review
    queue: what has waited longest comes first.
    """
    conditions = [
        Task.workspace_id == access.workspace.id,
        Task.status == TaskStatus(status),
    ]
    if repository_id is not None:
        conditions.append(Task.repository_id == repository_id)
    if run_id is not None:
        conditions.append(Task.run_id == run_id)
    if type is not None:
        conditions.append(Task.type == type)
    if size is not None:
        conditions.append(Task.size == size)
    if review_status is not None:
        conditions.append(Task.review_status == ReviewStatus(review_status))
    words = (q or "").split()
    for word in words:
        # Every word must be in the title. `%` and `_` in what was typed are
        # matched as themselves, not as wildcards.
        conditions.append(Task.title.icontains(word, autoescape=True))

    total = db.scalar(select(func.count()).select_from(Task).where(*conditions))
    tasks = db.scalars(
        _with_refs(select(Task).where(*conditions))
        .order_by(
            *(
                (Task.finished_at.asc().nulls_last(), Task.id.asc())
                if order == "oldest"
                else (Task.finished_at.desc().nulls_last(), Task.id.desc())
            )
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return TaskList(tasks=[_summary(task) for task in tasks], total=total or 0)


@router.get("/tasks/{task_id}", response_model=TaskOut, responses=_ERRORS)
def get_task(task_id: uuid.UUID, access: WorkspaceMember, db: Db) -> TaskOut:
    task = _task(db, access.workspace.id, task_id)
    spec = task.spec if isinstance(task.spec, dict) else {}
    # An accepted task shows its current revision: the package, and the
    # checks that revision passed. Any other task shows the checks of its
    # last attempt, which is all there is.
    package, checks = (
        package_out(task.package, task.id)
        if task.status is TaskStatus.ACCEPTED
        else (None, checks_out(task.checks))
    )
    return TaskOut(
        **_summary(task).model_dump(),
        revision=task.current_revision,
        reviews=_reviews(db, task),
        slug=task.slug,
        position=task.position,
        summary=_text(spec.get("summary")) or "",
        target_files=_strings(spec.get("target_files")),
        commit=task.run.environment.commit,
        reason=task.reason,
        attempt_failures=task.attempt_failures or [],
        checks=checks,
        log_tail=task.log_tail,
        package=package,
        edit=_open_edit(db, task),
    )


def export_rules(access) -> tuple[dict[str, Any], list[str]]:
    """The workspace's export settings and what a download made under them
    leaves out, after checking that this person may download at all
    (docs/PLATFORM_SLICES.md, P16).

    A viewer may download only where the workspace allows it. Settings that
    can no longer be read refuse every download: fail closed, never the
    recommended ones in their place.
    """
    try:
        rules = exports.read(access.workspace.export_settings)
    except exports.SettingsInvalid:
        raise ApiError(
            409,
            "export_settings_unreadable",
            "This workspace's export settings can no longer be read. An owner "
            "must save them again in Settings before anything is downloaded.",
        ) from None
    if access.role is Role.VIEWER and not rules["viewers_can_download"]:
        raise ApiError(
            403, "forbidden", "Your role in this workspace does not allow that."
        )
    return rules, exports.left_out(rules)


def _download(data: bytes, filename: str) -> Response:
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            # The content is model-written. It must be saved, never opened
            # in place as some other type the browser guesses.
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# In the name of a download that left parts out.
_PARTIAL = "-partial"


def _downloadable(task: Task, rules: dict[str, Any]) -> bool:
    """Whether review lets this accepted task be downloaded. Approved:
    always. Awaiting review: only where the workspace allows it. Rejected in
    review: never, whatever the workspace allows.
    """
    if task.review_status is ReviewStatus.APPROVED:
        return True
    return not rules["only_approved"] and task.review_status is ReviewStatus.AWAITING


def _file_part(text: str) -> str:
    """Text that is safe in a file or folder name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "task"


@router.get(
    "/tasks/{task_id}/package",
    response_class=Response,
    responses={**_ERRORS, **_ZIP},
)
def download_task(
    task_id: uuid.UUID,
    access: WorkspaceMember,
    db: Db,
    format: Annotated[DownloadFormat, Query()] = "packages",
) -> Response:
    """The task's package as a zip: the stored files, less whatever the
    workspace's export settings leave out. With `format=swe-bench`, the task
    as one record in the shape SWE-bench uses (docs/PLATFORM_SLICES.md,
    P12), by the same rules. With `format=harbor`, the task as a Harbor task
    folder (docs/SRS.md, TSK-15), with its repository's licence.
    """
    rules, parts = export_rules(access)
    task = _task(db, access.workspace.id, task_id)
    if task.status is not TaskStatus.ACCEPTED:
        raise ApiError(
            409,
            "no_package",
            "Only an accepted task has a package to download.",
        )
    if not _downloadable(task, rules):
        raise ApiError(
            409,
            "not_approved",
            (
                "Only an approved task can be downloaded. This one "
                if rules["only_approved"]
                else "A task rejected in review cannot be downloaded. This one "
            )
            + (
                "was rejected in review."
                if task.review_status is ReviewStatus.REJECTED
                else "is awaiting review."
            ),
        )
    if format == harbor.FORMAT:
        if not rules["include_patch"]:
            raise ApiError(409, "not_exportable", harbor.PATCH_LEFT_OUT)
        try:
            data = harbor.zip_tasks(
                [
                    harbor.Item(
                        task_id=str(task.id),
                        title=task.title,
                        files=task.package,
                        license=task.run.repository.license,
                    )
                ],
                {"task_id": str(task.id), "revision": task.revision.number},
            )
        except harbor.LeftOut as reason:
            raise ApiError(409, "not_exportable", str(reason)) from None
        except PackageInvalid as exc:
            raise _unreadable(task, exc) from exc
        # A Harbor task holds no evidence and no models: nothing is left out
        # that the settings ask to leave out, and the patch is in it.
        log(
            db,
            access,
            "export.task",
            ("task", task.id, task.title),
            format=harbor.FORMAT,
            left_out=[],
        )
        logger.info(
            "user %s downloaded task %s as a Harbor task", access.user_id, task.id
        )
        return _download(data, f"{_file_part(task.slug)}-harbor.zip")
    if format == swe_bench.FORMAT:
        item = swe_bench.Item(
            task_id=str(task.id),
            revision=task.revision.number,
            title=task.title,
            created_at=task.revision.created_at,
            files=task.package,
        )
        try:
            # Checked first, so a package that cannot be read is reported as
            # that and not as a task that does not fit the shape.
            swe_bench.record(item)
            data = swe_bench.export(
                [item],
                {"task_id": str(task.id), "revision": item.revision},
                rules["include_patch"],
            )
        except swe_bench.LeftOut as reason:
            raise ApiError(409, "not_exportable", str(reason)) from None
        except PackageInvalid as exc:
            raise _unreadable(task, exc) from exc
        log(
            db,
            access,
            "export.task",
            ("task", task.id, task.title),
            format="swe-bench",
            # A record holds no evidence either way: only the patch can go.
            left_out=[exports.PATCH] if not rules["include_patch"] else [],
        )
        logger.info(
            "user %s downloaded task %s as a SWE-bench style record",
            access.user_id,
            task.id,
        )
        return _download(data, f"{_file_part(task.slug)}-swe-bench.zip")
    try:
        data = task_package.zip_package(task.package, rules, parts)
    except PackageInvalid as exc:
        raise _unreadable(task, exc) from exc
    log(
        db,
        access,
        "export.task",
        ("task", task.id, task.title),
        format="packages",
        left_out=parts,
    )
    logger.info("user %s downloaded the package of task %s", access.user_id, task.id)
    # Named for what it is: with parts left out it is not a whole package.
    return _download(data, f"{_file_part(task.slug)}{_PARTIAL if parts else ''}.zip")


@router.post(
    "/tasks/export",
    response_class=Response,
    responses={**_ERRORS, **_ZIP},
)
def export_tasks(body: TaskExport, access: WorkspaceMember, db: Db) -> Response:
    """The packages of the chosen tasks as one zip, a folder for each.

    Every id must be an accepted task of this workspace that may be
    downloaded: approved, or, where the workspace allows it, awaiting
    review. If one is not, the whole request is refused: a download never
    silently leaves a task out.
    """
    rules, parts = export_rules(access)
    wanted = list(dict.fromkeys(body.task_ids))
    tasks = db.scalars(
        _with_package(
            _with_refs(
                select(Task).where(
                    Task.id.in_(wanted),
                    Task.workspace_id == access.workspace.id,
                    Task.status == TaskStatus.ACCEPTED,
                )
            )
        )
    ).all()
    if len(tasks) != len(wanted):
        missing = len(wanted) - len(tasks)
        raise ApiError(
            422,
            "invalid_tasks",
            f"{missing} of the chosen tasks cannot be downloaded: "
            "they do not exist here, or were not accepted. Nothing was "
            "downloaded.",
        )
    unapproved = sum(1 for task in tasks if not _downloadable(task, rules))
    if unapproved:
        raise ApiError(
            422,
            "not_approved",
            f"{unapproved} of the chosen tasks "
            + (
                f"{'is' if unapproved == 1 else 'are'} not approved. Only "
                "approved tasks can be downloaded, so nothing was downloaded."
                if rules["only_approved"]
                else f"{'was' if unapproved == 1 else 'were'} rejected in "
                "review and cannot be downloaded, so nothing was downloaded."
            ),
        )

    by_id = {task.id: task for task in tasks}
    packages: list[tuple[str, object]] = []
    used: set[str] = set()
    for task_id in wanted:
        task = by_id[task_id]
        # Repository, then the run's start and the task's id within it, so
        # tasks of different runs with the same title cannot collide.
        folder = (
            f"{_file_part(task.run.repository.name)}/"
            f"{task.run.queued_at:%Y%m%d-%H%M%S}-{_file_part(task.slug)}"
        )
        if folder in used:
            # Two runs started in the same second: the task's own id decides.
            folder = f"{folder}-{task.id.hex[:8]}"
        used.add(folder)
        packages.append((folder, task.package))
    try:
        data = task_package.zip_packages(packages, settings=rules, parts=parts)
    except PackageInvalid as exc:
        logger.error("an export could not be built: %s", exc)
        raise ApiError(
            500,
            "package_unreadable",
            "One of the chosen tasks has a stored package that cannot be "
            "read. Nothing was downloaded.",
        ) from exc
    log(
        db,
        access,
        "export.tasks",
        tasks=len(packages),
        format="packages",
        left_out=parts,
    )
    logger.info(
        "user %s exported %d task packages from workspace %s",
        access.user_id,
        len(packages),
        access.workspace.id,
    )
    return _download(data, f"tasks-{len(packages)}{_PARTIAL if parts else ''}.zip")


def _decide(
    db: DbSession,
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    user_id: uuid.UUID,
    revision: int,
    decision: ReviewDecision,
    note: str | None,
) -> Task:
    """Record a review decision on the task's current revision. Returns the
    task.
    """
    # Locked for the rest of the request: the revision checked below is the
    # one the decision is recorded against, whatever else is going on.
    task = db.scalar(
        select(Task)
        .where(Task.id == task_id, Task.workspace_id == workspace_id)
        .with_for_update()
    )
    if task is None:
        raise not_found()
    if task.status is not TaskStatus.ACCEPTED or task.current_revision is None:
        raise ApiError(
            409,
            "not_reviewable",
            "Only a task the checks accepted can be reviewed. Review decides "
            "whether a valid task is wanted; it cannot make a task valid.",
        )
    if revision != task.current_revision:
        raise ApiError(
            409,
            "revision_changed",
            "This task has changed since you opened it. Read it again before deciding.",
        )
    db.add(
        TaskReview(
            workspace_id=workspace_id,
            task_id=task.id,
            revision=revision,
            decision=decision,
            note=(note or "").strip() or None,
            user_id=user_id,
            # Set here: decisions made together must still have an order.
            created_at=datetime.now(UTC),
        )
    )
    task.review_status = ReviewStatus(decision.value)
    db.flush()
    logger.info(
        "user %s %s task %s at revision %d", user_id, decision.value, task.id, revision
    )
    return task


@router.post("/tasks/{task_id}/approve", response_model=TaskOut, responses=_ERRORS)
def approve_task(
    task_id: uuid.UUID, body: TaskApprove, access: EditorAccess, db: Db
) -> TaskOut:
    """Approve the task as it is now. Its package can then be downloaded."""
    task = _decide(
        db,
        access.workspace.id,
        task_id,
        access.user_id,
        body.revision,
        ReviewDecision.APPROVED,
        body.note,
    )
    log(
        db,
        access,
        "task.approved",
        ("task", task.id, task.title),
        revision=body.revision,
    )
    db.expire_all()
    return get_task(task_id, access, db)


@router.post("/tasks/{task_id}/reject", response_model=TaskOut, responses=_ERRORS)
def reject_task(
    task_id: uuid.UUID, body: TaskReject, access: EditorAccess, db: Db
) -> TaskOut:
    """Reject the task as it is now, saying why. It stays readable and is
    not handed out. The decision can be changed by deciding again.
    """
    if not body.note.strip():
        raise ApiError(422, "note_required", "Say why the task is rejected.")
    task = _decide(
        db,
        access.workspace.id,
        task_id,
        access.user_id,
        body.revision,
        ReviewDecision.REJECTED,
        body.note,
    )
    # That it was rejected, not the note: a note is prose a person wrote,
    # and stays with the review.
    log(
        db,
        access,
        "task.rejected",
        ("task", task.id, task.title),
        revision=body.revision,
    )
    db.expire_all()
    return get_task(task_id, access, db)
