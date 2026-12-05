"""Generation runs (docs/PLATFORM_SLICES.md, P3).

The API stores what a run is asked to do, hands it to a worker by name, and
reads back what the worker recorded. It does not run anything itself and
never imports the engine.

Every route is under a workspace and every query filters by it, so a run in
another workspace answers exactly like one that does not exist.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import selectinload

from task_factory.dal import events, notifications, starting
from task_factory.dal.models import (
    Run,
    RunEvent,
    RunStatus,
    Task,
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
from task_factory.server.schemas import (
    ErrorOut,
    ModelUse,
    RepositoryRef,
    RunCounts,
    RunCreate,
    RunEventList,
    RunEventOut,
    RunList,
    RunOut,
    RunStatusName,
    RunSummary,
    RunTask,
    UserRef,
)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["runs"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}

# A run in one of these states has not ended.
ACTIVE = starting.RUN_ACTIVE

# Most runs returned by the list, and most events by one request. A page asks
# again from the last event it has, so a long log arrives in pieces.
_LIST_LIMIT = 200
_EVENTS_LIMIT = 500


def _run(db: DbSession, workspace_id: uuid.UUID, run_id: uuid.UUID) -> Run:
    """The run, if it is in this workspace; otherwise the 404."""
    run = db.scalar(
        select(Run)
        .where(Run.id == run_id, Run.workspace_id == workspace_id)
        .options(
            selectinload(Run.repository),
            selectinload(Run.starter),
            selectinload(Run.tasks),
            selectinload(Run.environment),
        )
    )
    if run is None:
        raise not_found()
    return run


def _counts(run: Run, by_status: dict[TaskStatus, int]) -> RunCounts:
    def dropped(titles: list[str] | None) -> int | None:
        return None if run.proposed is None else len(titles or [])

    return RunCounts(
        proposed=run.proposed,
        dropped_as_duplicate=dropped(run.dropped_as_duplicate),
        dropped_as_invalid=dropped(run.dropped_as_invalid),
        accepted=by_status.get(TaskStatus.ACCEPTED, 0),
        rejected=by_status.get(TaskStatus.REJECTED, 0),
        remaining=by_status.get(TaskStatus.PENDING, 0)
        + by_status.get(TaskStatus.BUILDING, 0),
        skipped=by_status.get(TaskStatus.SKIPPED, 0),
    )


def _summary(run: Run, by_status: dict[TaskStatus, int]) -> RunSummary:
    starter = run.starter
    return RunSummary(
        id=run.id,
        repository=RepositoryRef(id=run.repository.id, name=run.repository.name),
        status=run.status.value,
        stage=run.stage,
        requested=run.settings["task_count"],
        counts=_counts(run, by_status),
        started_by=(
            UserRef(id=starter.id, name=starter.name or starter.email)
            if starter
            else None
        ),
        started_with_token=run.started_with_token,
        started_by_schedule=run.schedule.name if run.schedule else None,
        queued_at=run.queued_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def _models(recorded: dict | None) -> list[ModelUse]:
    """Model name and usage per agent. Built field by field, so nothing else
    the worker may have recorded about a model can reach a response.
    """
    return [
        ModelUse(
            agent=agent,
            model=info.get("model"),
            requests=info.get("requests"),
            input_tokens=info.get("input_tokens"),
            output_tokens=info.get("output_tokens"),
        )
        for agent, info in (recorded or {}).items()
    ]


def _out(run: Run) -> RunOut:
    by_status: dict[TaskStatus, int] = {}
    for task in run.tasks:
        by_status[task.status] = by_status.get(task.status, 0) + 1
    return RunOut(
        **_summary(run, by_status).model_dump(),
        settings=run.settings,
        commit=run.environment.commit,
        dropped_as_duplicate=run.dropped_as_duplicate or [],
        dropped_as_invalid=run.dropped_as_invalid or [],
        models=_models(run.models),
        error=run.error,
        failed_stage=run.failed_stage,
        stop_requested_at=run.stop_requested_at,
        tasks=[
            RunTask(
                id=task.id,
                position=task.position,
                title=task.title,
                type=task.type,
                size=task.size,
                area=task.area,
                status=task.status.value,
                attempts=task.attempts,
                reason=task.reason,
                attempt_failures=task.attempt_failures or [],
                files_changed=task.files_changed,
                lines_changed=task.lines_changed,
                duration_s=task.duration_s,
            )
            for task in run.tasks
        ],
    )


@router.get("/runs", response_model=RunList, responses=_ERRORS)
def list_runs(
    access: WorkspaceMember,
    db: Db,
    repository_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[RunStatusName | None, Query()] = None,
) -> RunList:
    """The workspace's runs, newest first."""
    workspace_id = access.workspace.id
    query = (
        select(Run)
        .where(Run.workspace_id == workspace_id)
        .options(selectinload(Run.repository), selectinload(Run.starter))
        .order_by(Run.queued_at.desc(), Run.id.desc())
        .limit(_LIST_LIMIT)
    )
    if repository_id is not None:
        query = query.where(Run.repository_id == repository_id)
    if status is not None:
        query = query.where(Run.status == RunStatus(status))
    runs = db.scalars(query).all()

    # Task counts for every run listed, in one query.
    by_run: dict[uuid.UUID, dict[TaskStatus, int]] = {}
    if runs:
        rows = db.execute(
            select(Task.run_id, Task.status, func.count())
            .where(Task.run_id.in_([run.id for run in runs]))
            .group_by(Task.run_id, Task.status)
        )
        for run_id, task_status, count in rows:
            by_run.setdefault(run_id, {})[task_status] = count
    return RunList(runs=[_summary(run, by_run.get(run.id, {})) for run in runs])


@router.post("/runs", response_model=RunOut, status_code=202, responses=_ERRORS)
def start_run(
    body: RunCreate, access: EditorAccess, db: Db, jobs: Jobs, settings: AppSettings
) -> RunOut:
    """Queue a run on a repository whose newest environment check is ready."""
    workspace_id = access.workspace.id
    try:
        run = starting.start_run(
            db,
            access.workspace,
            access.user_id,
            body.repository_id,
            body.model_dump(mode="json", exclude={"repository_id"}),
            (settings.server_author_model, settings.server_designer_model),
            token_name=access.token_name,
            server_priced=settings.server_priced,
        )
    except starting.CannotStart as refused:
        raise ApiError(refused.status, refused.code, refused.message) from None
    run_id = run.id
    # Committed before the job is sent: a worker must be able to find the row.
    db.commit()
    jobs.generate_run(run_id)
    return _out(_run(db, workspace_id, run_id))


@router.get("/runs/{run_id}", response_model=RunOut, responses=_ERRORS)
def get_run(run_id: uuid.UUID, access: WorkspaceMember, db: Db) -> RunOut:
    return _out(_run(db, access.workspace.id, run_id))


@router.post("/runs/{run_id}/stop", response_model=RunOut, responses=_ERRORS)
def stop_run(run_id: uuid.UUID, access: EditorAccess, db: Db) -> RunOut:
    """Ask a run to stop. Tasks already accepted are kept.

    A queued run ends here. A running one is marked `stopping`, and its worker
    ends it at the next point where it can. Asking again, or asking after the
    run has ended, changes nothing and returns the run as it is.
    """
    workspace_id = access.workspace.id
    run = _run(db, workspace_id, run_id)
    now = datetime.now(UTC)
    asked = {"stop_requested_by": access.user_id, "stop_requested_at": now}

    # Each is one conditional update, so the outcome does not depend on what
    # a worker does at the same moment: whichever of them changes the row
    # first wins, and the other finds its condition no longer true.
    stopped = db.execute(
        update(Run)
        .where(Run.id == run.id, Run.status == RunStatus.QUEUED)
        .values(status=RunStatus.STOPPED, finished_at=now, **asked)
    )
    if stopped.rowcount == 1:
        events.add_event(
            db, run, events.RUN_STOPPED, "Stopped before it started.", None
        )
        if run.started_by != access.user_id:
            # Whoever started it is told that someone else ended it. Someone
            # who stopped their own run a moment ago is not told so.
            notifications.run_ended(db, run.id)
    else:
        stopping = db.execute(
            update(Run)
            .where(Run.id == run.id, Run.status == RunStatus.RUNNING)
            .values(status=RunStatus.STOPPING, **asked)
        )
        if stopping.rowcount == 1:
            events.add_event(
                db,
                run,
                events.STOP_REQUESTED,
                "A stop was requested. The run ends after the test run in progress.",
                None,
            )
    if stopped.rowcount == 1 or stopping.rowcount == 1:
        # Only a stop that changed something: asking again is not an act.
        log(db, access, "run.stopped", ("run", run.id, run.repository.name))
    db.commit()
    db.expire_all()
    return _out(_run(db, workspace_id, run_id))


@router.get("/runs/{run_id}/events", response_model=RunEventList, responses=_ERRORS)
def run_events(
    run_id: uuid.UUID,
    access: WorkspaceMember,
    db: Db,
    after: Annotated[int, Query(ge=0)] = 0,
) -> RunEventList:
    """The run's events numbered above `after`, oldest first."""
    run_exists = db.scalar(
        select(Run.id).where(Run.id == run_id, Run.workspace_id == access.workspace.id)
    )
    if run_exists is None:
        raise not_found()
    rows = db.scalars(
        select(RunEvent)
        .where(RunEvent.run_id == run_id, RunEvent.seq > after)
        .order_by(RunEvent.seq)
        .limit(_EVENTS_LIMIT)
    )
    return RunEventList(
        events=[
            RunEventOut(
                seq=e.seq,
                kind=e.kind,
                message=e.message,
                data=e.data,
                created_at=e.created_at,
            )
            for e in rows
        ]
    )
