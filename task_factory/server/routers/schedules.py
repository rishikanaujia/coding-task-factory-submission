"""Schedules (docs/PLATFORM_SLICES.md, P10): work that starts by itself on a
timetable.

This module stores a schedule and reads what it last did. When a schedule is
due is decided by `dal/schedules.py`, in a worker; what may start is decided
by `dal/starting.py`. "Run now" uses the same two, so a schedule started by
hand does exactly what it would have done by itself.

A schedule starts work as the person who made it. Making one, or switching
on one the product had paused, makes it the caller's.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import schedules as scheduling
from task_factory.dal.models import (
    Evaluation,
    ModelCredential,
    Repository,
    Run,
    Schedule,
    Task,
    TaskSet,
    TaskSetVersion,
    TaskSetVersionItem,
    TaskStatus,
)
from task_factory.server.auditing import log
from task_factory.server.deps import (
    AppSettings,
    Db,
    EditorAccess,
    Jobs,
    WorkspaceMember,
)
from task_factory.server.errors import ApiError, not_found
from task_factory.server.jobs import JobQueue
from task_factory.server.routers.tasks import user_ref
from task_factory.server.schemas import (
    ErrorOut,
    ScheduleCreate,
    ScheduleLast,
    ScheduleOut,
    ScheduleUpdate,
    ScheduleWatching,
)
from task_factory.utils.git_address import is_commit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["schedules"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}


def _schedule(db: DbSession, workspace_id: uuid.UUID, schedule_id: uuid.UUID):
    """The schedule, if it is in this workspace; otherwise the 404."""
    schedule = db.scalar(
        select(Schedule).where(
            Schedule.id == schedule_id, Schedule.workspace_id == workspace_id
        )
    )
    if schedule is None:
        raise not_found()
    return schedule


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _what(db: DbSession, schedule: Schedule) -> tuple[str, str]:
    """What a schedule does, in two lines of words built from stored facts."""
    target = schedule.target if isinstance(schedule.target, dict) else {}
    if schedule.trigger == scheduling.BRANCH:
        name = schedule.repository.name if schedule.repository else None
        where = f"{name} at its new commit" if name else "a repository that is gone"
        count = target.get("task_count")
        if schedule.kind == scheduling.RUN:
            tasks = (
                _plural(count, "task", "tasks") if isinstance(count, int) else "tasks"
            )
            return f"Rebuild and re-test, then generate {tasks}", where
        return "Rebuild and re-test", where
    if schedule.kind == scheduling.EVALUATION:
        models = target.get("model_ids") or []
        found = db.execute(
            select(TaskSet.name, TaskSetVersion.id)
            .join(TaskSetVersion, TaskSetVersion.task_set_id == TaskSet.id)
            .where(
                TaskSet.id == uuid.UUID(str(target.get("task_set_id"))),
                TaskSet.workspace_id == schedule.workspace_id,
                TaskSetVersion.number == target.get("version"),
            )
        ).first()
        if found is None:
            return _evaluate(models), "on a version that is no longer there"
        tasks = db.scalar(
            select(func.count())
            .select_from(TaskSetVersionItem)
            .where(TaskSetVersionItem.version_id == found[1])
        )
        return (
            _evaluate(models),
            f"on the {_plural(tasks or 0, 'task', 'tasks')} of version "
            f"{target.get('version')} of {found[0]}",
        )
    if schedule.kind == scheduling.RUN:
        name = db.scalar(
            select(Repository.name).where(
                Repository.id == uuid.UUID(str(target.get("repository_id"))),
                Repository.workspace_id == schedule.workspace_id,
            )
        )
        count = target.get("task_count")
        does = (
            f"Generate {_plural(count, 'task', 'tasks')}"
            if isinstance(count, int)
            else "Generate tasks"
        )
        return does, (
            f"from the newest ready check of {name}"
            if name
            else "from a repository that is no longer there"
        )
    return "Rebuild and re-test", "every repository in the workspace"


def _evaluate(models: list) -> str:
    return f"Evaluate {_plural(len(models), 'model', 'models')}"


def _last(db: DbSession, schedule: Schedule) -> ScheduleLast | None:
    if schedule.last_run_at is None or schedule.last_outcome is None:
        return None
    status = summary = None
    # What it started most recently, also when the last time itself was
    # skipped or refused: found in the running product, a skipped time hid
    # the evaluation the schedule had started before it.
    run_id = schedule.last_run_id
    evaluation_id = schedule.last_evaluation_id
    if schedule.kind == scheduling.RUN and run_id:
        run = db.get(Run, run_id)
        if run is None:
            run_id = None
        else:
            status = run.status.value
            counts = dict(
                db.execute(
                    select(Task.status, func.count())
                    .where(Task.run_id == run.id)
                    .group_by(Task.status)
                ).all()
            )
            accepted = counts.get(TaskStatus.ACCEPTED, 0)
            decided = accepted + counts.get(TaskStatus.REJECTED, 0)
            summary = f"{accepted} of {decided} accepted" if decided else None
    elif schedule.kind == scheduling.EVALUATION and evaluation_id:
        evaluation = db.get(Evaluation, evaluation_id)
        if evaluation is None:
            evaluation_id = None
        else:
            status = evaluation.status.value
    return ScheduleLast(
        at=schedule.last_run_at,
        outcome=schedule.last_outcome,
        detail=schedule.last_detail or "",
        run_id=run_id,
        evaluation_id=evaluation_id,
        status=status,
        summary=summary,
    )


def _watching(schedule: Schedule) -> ScheduleWatching | None:
    repository = schedule.repository
    if schedule.trigger != scheduling.BRANCH or repository is None:
        return None
    return ScheduleWatching(
        repository_id=repository.id,
        repository_name=repository.name,
        branch=repository.ref,
        seen_commit=schedule.seen_commit,
        looked_at=schedule.looked_at,
        problem=schedule.look_error,
        waiting_for_check=schedule.waiting_check_id is not None,
    )


def _when(schedule: Schedule) -> str:
    if schedule.trigger == scheduling.BRANCH:
        repository = schedule.repository
        return scheduling.branch_in_words(
            repository.name if repository else "a repository that is gone",
            repository.ref if repository else None,
        )
    return scheduling.in_words(
        schedule.frequency, schedule.weekday, schedule.hour, schedule.minute
    )


def _out(db: DbSession, schedule: Schedule) -> ScheduleOut:
    does, scope = _what(db, schedule)
    return ScheduleOut(
        id=schedule.id,
        name=schedule.name,
        kind=schedule.kind,
        trigger=schedule.trigger,
        watching=_watching(schedule),
        does=does,
        scope=scope,
        frequency=schedule.frequency,
        weekday=schedule.weekday,
        hour=schedule.hour,
        minute=schedule.minute,
        when=_when(schedule),
        enabled=schedule.enabled,
        paused_reason=schedule.paused_reason,
        next_run_at=schedule.next_run_at if schedule.enabled else None,
        last=_last(db, schedule),
        created_by=user_ref(schedule.creator),
        created_at=schedule.created_at,
    )


def _next(schedule: Schedule) -> datetime | None:
    if schedule.trigger == scheduling.BRANCH:
        # It has no next time: it waits for its branch.
        return None
    return scheduling.next_time(
        schedule.frequency,
        schedule.weekday,
        schedule.hour,
        schedule.minute,
        datetime.now(UTC),
    )


def _target(db: DbSession, workspace_id: uuid.UUID, body: ScheduleCreate) -> dict:
    """What the schedule will start, checked now for what can be checked
    now: that it names a version, models and a repository of this
    workspace. Whether it may start is decided each time it is due.
    """
    if body.kind == scheduling.EVALUATION:
        if body.evaluation is None or body.run is not None:
            raise ApiError(422, "invalid_target", "An evaluation's choices are needed.")
        chosen = body.evaluation
        version = db.scalar(
            select(TaskSetVersion.id)
            .join(TaskSet, TaskSet.id == TaskSetVersion.task_set_id)
            .where(
                TaskSet.id == chosen.task_set_id,
                TaskSet.workspace_id == workspace_id,
                TaskSetVersion.number == chosen.version,
            )
        )
        if version is None:
            raise ApiError(
                422,
                "invalid_version",
                "That frozen version of a task set does not exist.",
            )
        saved = [m for m in chosen.model_ids if m is not None]
        if len(set(chosen.model_ids)) != len(chosen.model_ids):
            raise ApiError(422, "model_twice", "A model can be chosen only once.")
        known = db.scalars(
            select(ModelCredential.id).where(
                ModelCredential.id.in_(saved),
                ModelCredential.workspace_id == workspace_id,
            )
        ).all()
        if len(known) != len(saved):
            raise ApiError(422, "invalid_model", "One of the models does not exist.")
        return chosen.model_dump(mode="json")
    if body.kind == scheduling.RUN:
        if body.run is None or body.evaluation is not None:
            raise ApiError(422, "invalid_target", "A run's choices are needed.")
        repository = db.scalar(
            select(Repository.id).where(
                Repository.id == body.run.repository_id,
                Repository.workspace_id == workspace_id,
            )
        )
        if repository is None:
            raise ApiError(422, "invalid_repository", "That repository does not exist.")
        return body.run.model_dump(mode="json", exclude_none=True)
    if body.evaluation is not None or body.run is not None:
        raise ApiError(422, "invalid_target", "A re-check has nothing to choose.")
    return {}


def _watched(db: DbSession, workspace_id: uuid.UUID, body: ScheduleCreate) -> uuid.UUID:
    """The repository a branch schedule watches, checked: it is one of this
    workspace's, the kind of work is one a branch can start, and the
    repository follows a branch.
    """
    if body.kind not in scheduling.BRANCH_KINDS:
        raise ApiError(
            422,
            "invalid_trigger",
            "An evaluation attempts a frozen version, which no branch "
            "changes. Give it a timetable.",
        )
    if body.kind == scheduling.RUN:
        if body.repository_id not in (None, body.run.repository_id):
            raise ApiError(
                422,
                "invalid_repository",
                "A run that follows a branch watches the repository it runs on.",
            )
        wanted = body.run.repository_id
    else:
        wanted = body.repository_id
    repository = (
        db.scalar(
            select(Repository).where(
                Repository.id == wanted, Repository.workspace_id == workspace_id
            )
        )
        if wanted
        else None
    )
    if repository is None:
        # Another workspace's repository answers like one that is not there.
        raise ApiError(422, "invalid_repository", "That repository does not exist.")
    if is_commit(repository.ref):
        raise ApiError(
            422,
            "pinned_commit",
            f"{repository.name} is pinned to a commit, which never changes. "
            "Only a repository that follows a branch or a tag can be watched.",
        )
    return repository.id


def _timetable(frequency: str, weekday: int | None) -> int | None:
    """The weekday to store: needed for weekly, and kept for nothing else."""
    if frequency != scheduling.WEEKLY:
        return None
    if weekday is None:
        raise ApiError(422, "weekday_required", "Choose the day of the week.")
    return weekday


@router.get("/schedules", response_model=list[ScheduleOut], responses=_ERRORS)
def list_schedules(access: WorkspaceMember, db: Db) -> list[ScheduleOut]:
    """The workspace's schedules, by name."""
    schedules = db.scalars(
        select(Schedule)
        .where(Schedule.workspace_id == access.workspace.id)
        .order_by(func.lower(Schedule.name), Schedule.id)
    ).all()
    return [_out(db, schedule) for schedule in schedules]


@router.post(
    "/schedules", response_model=ScheduleOut, status_code=201, responses=_ERRORS
)
def create_schedule(body: ScheduleCreate, access: EditorAccess, db: Db) -> ScheduleOut:
    """Make a schedule. It starts work as whoever makes it."""
    target = _target(db, access.workspace.id, body)
    timed = (body.frequency, body.weekday, body.hour, body.minute)
    watched = None
    if body.trigger == scheduling.BRANCH:
        if any(value is not None for value in timed):
            raise ApiError(
                422,
                "invalid_trigger",
                "A schedule that watches a branch has no timetable.",
            )
        watched = _watched(db, access.workspace.id, body)
    elif None in (body.frequency, body.hour, body.minute):
        raise ApiError(422, "timetable_required", "Choose how often and at what time.")
    elif body.repository_id is not None:
        raise ApiError(
            422,
            "invalid_trigger",
            "Only a schedule that watches a branch names a repository to watch.",
        )
    schedule = Schedule(
        workspace_id=access.workspace.id,
        name=body.name.strip(),
        kind=body.kind,
        target=target,
        trigger=body.trigger,
        repository_id=watched,
        frequency=body.frequency,
        weekday=None if watched else _timetable(body.frequency, body.weekday),
        hour=body.hour,
        minute=body.minute,
        enabled=True,
        created_by=access.user_id,
        created_at=datetime.now(UTC),
    )
    schedule.next_run_at = _next(schedule)
    db.add(schedule)
    db.flush()
    log(
        db,
        access,
        "schedule.created",
        ("schedule", schedule.id, schedule.name),
        kind=schedule.kind,
        trigger=schedule.trigger,
    )
    logger.info("user %s made schedule %s", access.user_id, schedule.id)
    return _out(db, schedule)


@router.get("/schedules/{schedule_id}", response_model=ScheduleOut, responses=_ERRORS)
def read_schedule(
    schedule_id: uuid.UUID, access: WorkspaceMember, db: Db
) -> ScheduleOut:
    return _out(db, _schedule(db, access.workspace.id, schedule_id))


@router.patch("/schedules/{schedule_id}", response_model=ScheduleOut, responses=_ERRORS)
def update_schedule(
    schedule_id: uuid.UUID, body: ScheduleUpdate, access: EditorAccess, db: Db
) -> ScheduleOut:
    """Rename it, change when it starts, or switch it off and on."""
    schedule = _schedule(db, access.workspace.id, schedule_id)
    before = (
        schedule.name,
        (schedule.frequency, schedule.weekday, schedule.hour, schedule.minute),
    )
    was_on = schedule.enabled
    if body.name is not None:
        schedule.name = body.name.strip()
    watches = schedule.trigger == scheduling.BRANCH
    if watches and any(
        value is not None
        for value in (body.frequency, body.weekday, body.hour, body.minute)
    ):
        raise ApiError(
            422, "invalid_trigger", "A schedule that watches a branch has no timetable."
        )
    if watches and body.enabled is not None and body.enabled != schedule.enabled:
        # Switched on: the branch is taken as it is at the next look, so
        # changes made while it was off start nothing. Switched off:
        # nothing follows a check it was waiting for.
        schedule.seen_commit = None
        schedule.looked_at = None
        schedule.look_error = None
        schedule.waiting_check_id = None
    if body.frequency is not None:
        schedule.frequency = body.frequency
        schedule.weekday = _timetable(body.frequency, body.weekday)
    elif body.weekday is not None and schedule.frequency == scheduling.WEEKLY:
        schedule.weekday = body.weekday
    if body.hour is not None:
        schedule.hour = body.hour
    if body.minute is not None:
        schedule.minute = body.minute
    if body.enabled is not None:
        if body.enabled and schedule.paused_reason is not None:
            # The product paused it because its maker could no longer start
            # work here. Whoever switches it on takes it over: a schedule
            # starts work as its maker (SCH-05).
            schedule.created_by = access.user_id
        schedule.enabled = body.enabled
        if body.enabled:
            schedule.paused_reason = None
    schedule.next_run_at = _next(schedule) if schedule.enabled else None
    db.flush()
    after = (
        schedule.name,
        (schedule.frequency, schedule.weekday, schedule.hour, schedule.minute),
    )
    changed = [
        what
        for what, was, now in zip(("name", "timetable"), before, after, strict=True)
        if was != now
    ]
    if changed:
        log(
            db,
            access,
            "schedule.changed",
            ("schedule", schedule.id, schedule.name),
            changed=changed,
        )
    if schedule.enabled != was_on:
        log(
            db,
            access,
            "schedule.switched",
            ("schedule", schedule.id, schedule.name),
            on=schedule.enabled,
        )
    db.refresh(schedule)
    return _out(db, schedule)


@router.delete("/schedules/{schedule_id}", status_code=204, responses=_ERRORS)
def delete_schedule(schedule_id: uuid.UUID, access: EditorAccess, db: Db) -> Response:
    """Remove a schedule. What it started stays."""
    schedule = _schedule(db, access.workspace.id, schedule_id)
    log(db, access, "schedule.removed", ("schedule", schedule.id, schedule.name))
    db.delete(schedule)
    return Response(status_code=204)


def send(jobs: JobQueue, kind: str, record_id: uuid.UUID) -> None:
    """Send the job for something a schedule started."""
    if kind == "run":
        jobs.generate_run(record_id)
    elif kind == "evaluation":
        jobs.run_evaluation(record_id)
    else:
        jobs.check_environment(record_id)


@router.post(
    "/schedules/{schedule_id}/run", response_model=ScheduleOut, responses=_ERRORS
)
def run_now(
    schedule_id: uuid.UUID,
    access: EditorAccess,
    db: Db,
    jobs: Jobs,
    settings: AppSettings,
) -> ScheduleOut:
    """Start a schedule's work now, as its maker and by the same rules as
    when it is due. Its next time is not moved. If the work may not start,
    the reason is the answer.
    """
    schedule = db.scalar(
        select(Schedule)
        .where(Schedule.id == schedule_id, Schedule.workspace_id == access.workspace.id)
        # Held, so "Run now" and the scheduler cannot both start it.
        .with_for_update()
    )
    if schedule is None:
        raise not_found()
    result = scheduling.start(
        db,
        schedule,
        (settings.server_author_model, settings.server_designer_model),
        server_priced=settings.server_priced,
    )
    db.flush()
    out = _out(db, schedule)
    # Committed before any job is sent, and also when nothing started: what
    # happened is recorded on the schedule either way.
    db.commit()
    for kind, record_id in result.jobs:
        send(jobs, kind, record_id)
    if result.outcome != scheduling.STARTED:
        raise ApiError(409, "could_not_start", result.detail)
    return out
