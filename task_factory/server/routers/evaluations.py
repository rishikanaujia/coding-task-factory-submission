"""Evaluations (docs/PLATFORM_SLICES.md, P8): models measured against a
frozen version of a task set.

This module starts an evaluation, stops one, and reads results. It contacts
no model and runs no test: a worker does both. Whether an attempt solved a
task was decided by the engine from test results and is only read here.

An evaluation records the names of the models it used. A response describing
a model is built field by field, so no endpoint or key can reach one.
"""

from __future__ import annotations

import csv
import io
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import starting
from task_factory.dal.models import (
    Evaluation,
    EvaluationResult,
    EvaluationStatus,
    Task,
    TaskSet,
    TaskSetVersion,
    TaskSetVersionItem,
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
from task_factory.server.routers.tasks import user_ref
from task_factory.server.schemas import (
    AttemptOut,
    CellResult,
    ComparedEvaluation,
    ComparisonOut,
    ErrorOut,
    EvaluationCreate,
    EvaluationGroups,
    EvaluationModel,
    EvaluationOut,
    EvaluationSettings,
    EvaluationSummary,
    EvaluationTask,
    ModelComparison,
    ModelTotals,
    ResultChange,
    WorkspaceRef,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["evaluations"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422)}

ACTIVE = starting.EVALUATION_ACTIVE
# How a model works on a task, and the key of the server's own model among
# an evaluation's models: said once, where work is started.
SERVER_MODEL = starting.SERVER_MODEL
SOLVER = starting.SOLVER
SOLVED = "solved"


def _models(evaluation: Evaluation) -> list[EvaluationModel]:
    return [
        EvaluationModel(
            key=str(entry.get("key")),
            name=str(entry.get("name")),
            model=str(entry.get("model")),
        )
        for entry in evaluation.models
        if isinstance(entry, dict)
    ]


def _summary(
    evaluation: Evaluation,
    task_set: TaskSet,
    version: TaskSetVersion,
    task_count: int,
    decided: int,
) -> dict:
    models = _models(evaluation)
    return {
        "id": evaluation.id,
        "name": evaluation.name,
        "status": evaluation.status.value,
        "task_set": WorkspaceRef(id=task_set.id, name=task_set.name),
        "version": version.number,
        "task_count": task_count,
        "models": models,
        "decided": decided,
        "attempts_at_most": task_count
        * len(models)
        * int(evaluation.settings.get("attempts", 1)),
        "started_by": user_ref(evaluation.starter),
        "started_by_schedule": evaluation.schedule.name
        if evaluation.schedule
        else None,
        "queued_at": evaluation.queued_at,
        "started_at": evaluation.started_at,
        "finished_at": evaluation.finished_at,
    }


def _found(db: DbSession, workspace_id: uuid.UUID, evaluation_id: uuid.UUID):
    """(evaluation, set, version), if it is in this workspace; else the 404."""
    row = db.execute(
        select(Evaluation, TaskSet, TaskSetVersion)
        .join(TaskSetVersion, TaskSetVersion.id == Evaluation.version_id)
        .join(TaskSet, TaskSet.id == TaskSetVersion.task_set_id)
        .where(Evaluation.id == evaluation_id, Evaluation.workspace_id == workspace_id)
    ).first()
    if row is None:
        raise not_found()
    return row


def _cells(results) -> dict[tuple[uuid.UUID, str], EvaluationResult]:
    """For each task and model: the attempt that solved it, or the last
    made. `results` are in attempt order. A task is solved by a model if any
    attempt solved it.
    """
    cells: dict[tuple[uuid.UUID, str], EvaluationResult] = {}
    for result in results:
        key = (result.task_id, result.model_key)
        kept = cells.get(key)
        if kept is None or kept.outcome != SOLVED:
            cells[key] = result
    return cells


def _cell(result: EvaluationResult) -> CellResult:
    return CellResult(
        result_id=result.id,
        outcome=result.outcome,
        attempt=result.attempt,
        new_tests=result.new_tests,
        not_passing=len(result.new_tests_not_passing),
        broken=len(result.existing_tests_broken),
    )


def _count(db: DbSession, table, *conditions) -> int:
    return db.scalar(select(func.count()).select_from(table).where(*conditions)) or 0


@router.get("/evaluations", response_model=list[EvaluationSummary], responses=_ERRORS)
def list_evaluations(
    access: WorkspaceMember,
    db: Db,
    version_of: Annotated[uuid.UUID | None, Query()] = None,
) -> list[EvaluationSummary]:
    """The workspace's evaluations, newest first. With `version_of`, only
    those of the same frozen version as that evaluation, itself included:
    the ones it can be compared with.
    """
    conditions = [Evaluation.workspace_id == access.workspace.id]
    if version_of is not None:
        # An evaluation that is not here narrows the list to nothing.
        conditions.append(
            Evaluation.version_id
            == select(Evaluation.version_id)
            .where(
                Evaluation.id == version_of,
                Evaluation.workspace_id == access.workspace.id,
            )
            .scalar_subquery()
        )
    rows = db.execute(
        select(Evaluation, TaskSet, TaskSetVersion)
        .join(TaskSetVersion, TaskSetVersion.id == Evaluation.version_id)
        .join(TaskSet, TaskSet.id == TaskSetVersion.task_set_id)
        .where(*conditions)
        .order_by(Evaluation.queued_at.desc(), Evaluation.id)
    ).all()
    return [
        EvaluationSummary(
            **_summary(
                evaluation,
                task_set,
                version,
                _count(
                    db, TaskSetVersionItem, TaskSetVersionItem.version_id == version.id
                ),
                _count(
                    db,
                    EvaluationResult,
                    EvaluationResult.evaluation_id == evaluation.id,
                ),
            )
        )
        for evaluation, task_set, version in rows
    ]


@router.post(
    "/evaluations", response_model=EvaluationOut, status_code=202, responses=_ERRORS
)
def start_evaluation(
    body: EvaluationCreate,
    access: EditorAccess,
    db: Db,
    jobs: Jobs,
    settings: AppSettings,
) -> EvaluationOut:
    """Queue an evaluation of a frozen version against the models chosen."""
    try:
        evaluation = starting.start_evaluation(
            db,
            access.workspace.id,
            access.user_id,
            body.name,
            body.task_set_id,
            body.version,
            list(body.model_ids),
            body.attempts,
            body.time_limit_minutes,
            settings.server_author_model,
            server_priced=settings.server_priced[0],
            token_name=access.token_name,
        )
    except starting.CannotStart as refused:
        raise ApiError(refused.status, refused.code, refused.message) from None
    _, task_set, version = _found(db, access.workspace.id, evaluation.id)
    evaluation_id = evaluation.id
    out = _out(db, evaluation, task_set, version, settings.currency)
    # Committed before the job is sent: a worker must be able to find it.
    db.commit()
    jobs.run_evaluation(evaluation_id)
    logger.info(
        "user %s started evaluation %s of version %s with %d models",
        access.user_id,
        evaluation_id,
        version.id,
        len(evaluation.models),
    )
    return out


def _out(
    db: DbSession,
    evaluation: Evaluation,
    task_set: TaskSet,
    version: TaskSetVersion,
    currency: str,
) -> EvaluationOut:
    items = db.execute(
        select(TaskSetVersionItem, Task)
        .join(Task, Task.id == TaskSetVersionItem.task_id)
        .where(TaskSetVersionItem.version_id == version.id)
        .order_by(TaskSetVersionItem.position)
    ).all()
    results = db.scalars(
        select(EvaluationResult)
        .where(EvaluationResult.evaluation_id == evaluation.id)
        .order_by(EvaluationResult.attempt)
    ).all()
    models = _models(evaluation)
    cells = _cells(results)

    totals = []
    for model in models:
        mine = [r for r in results if r.model_key == model.key]
        decided = {r.task_id for r in mine}
        tokens_in = [r.input_tokens for r in mine if r.input_tokens is not None]
        tokens_out = [r.output_tokens for r in mine if r.output_tokens is not None]
        costs = [r.cost for r in mine if r.cost is not None]
        totals.append(
            ModelTotals(
                **model.model_dump(),
                tasks_decided=len(decided),
                solved=sum(
                    1
                    for task_id in decided
                    if cells[(task_id, model.key)].outcome == SOLVED
                ),
                average_seconds=(
                    round(sum(r.seconds for r in mine) / len(mine), 1) if mine else None
                ),
                input_tokens=sum(tokens_in) if tokens_in else None,
                output_tokens=sum(tokens_out) if tokens_out else None,
                # Not nought when nothing is known: not priced is not free.
                cost=sum(costs) if costs else None,
            )
        )

    tasks = []
    groups = {"all": 0, "some": 0, "none": 0}
    for item, task in items:
        mine = {
            model.key: cells[(task.id, model.key)]
            for model in models
            if (task.id, model.key) in cells
        }
        if models and len(mine) == len(models):
            solved = sum(1 for r in mine.values() if r.outcome == SOLVED)
            group = "all" if solved == len(models) else "some" if solved else "none"
            groups[group] += 1
        tasks.append(
            EvaluationTask(
                task_id=task.id,
                title=task.title,
                type=task.type,
                size=task.size,
                revision=item.revision,
                results={key: _cell(r) for key, r in mine.items()},
            )
        )

    return EvaluationOut(
        **_summary(evaluation, task_set, version, len(items), len(results)),
        settings=_settings(evaluation),
        totals=totals,
        currency=currency,
        tasks=tasks,
        groups=EvaluationGroups(
            solved_by_all=groups["all"],
            solved_by_some=groups["some"],
            solved_by_none=groups["none"],
        ),
        error=evaluation.error,
        stop_requested_at=evaluation.stop_requested_at,
    )


def _settings(evaluation: Evaluation) -> EvaluationSettings:
    settings = evaluation.settings
    return EvaluationSettings(
        attempts=int(settings.get("attempts", 1)),
        time_limit_minutes=int(settings.get("time_limit_minutes", 15)),
        solver=str(settings.get("solver", SOLVER)),
    )


def _not_comparable(why: str) -> ApiError:
    return ApiError(422, "not_comparable", why)


def _compare(
    db: DbSession, workspace_id: uuid.UUID, a: uuid.UUID, b: uuid.UUID
) -> tuple[ComparisonOut, list[tuple]]:
    """The comparison of two evaluations, and a row for every task and
    model compared: (task, model name, earlier cell, later cell, change).

    Only two completed evaluations of the same frozen version, made the
    same way, can be compared (EVA-07). Anything else is refused: with
    different tasks, a difference says nothing about a model.
    """
    if a == b:
        raise _not_comparable("An evaluation cannot be compared with itself.")
    found = []
    for evaluation_id in (a, b):
        row = db.execute(
            select(Evaluation, TaskSet, TaskSetVersion)
            .join(TaskSetVersion, TaskSetVersion.id == Evaluation.version_id)
            .join(TaskSet, TaskSet.id == TaskSetVersion.task_set_id)
            .where(
                Evaluation.id == evaluation_id,
                Evaluation.workspace_id == workspace_id,
            )
        ).first()
        if row is None:
            # Another workspace's evaluation answers like one not there.
            raise _not_comparable("One of the evaluations does not exist.")
        found.append(row)
    # The one started first is the earlier, whichever was named first.
    found.sort(key=lambda row: (row[0].queued_at, str(row[0].id)))
    (earlier, task_set, version), (later, _, _) = found
    if earlier.version_id != later.version_id:
        raise _not_comparable(
            "These evaluations used different task set versions, so their "
            "tasks differ and their results cannot be compared."
        )
    for evaluation in (earlier, later):
        if evaluation.status is not EvaluationStatus.COMPLETED:
            raise _not_comparable(
                f"{evaluation.name} did not run to the end, so it has no "
                "result for some tasks and cannot be compared."
            )
    if _settings(earlier).solver != _settings(later).solver:
        raise _not_comparable(
            "These evaluations had their models work in different ways, so "
            "their results cannot be compared."
        )

    items = db.execute(
        select(TaskSetVersionItem, Task)
        .join(Task, Task.id == TaskSetVersionItem.task_id)
        .where(TaskSetVersionItem.version_id == version.id)
        .order_by(TaskSetVersionItem.position)
    ).all()

    def cells_of(evaluation: Evaluation):
        return _cells(
            db.scalars(
                select(EvaluationResult)
                .where(EvaluationResult.evaluation_id == evaluation.id)
                .order_by(EvaluationResult.attempt)
            ).all()
        )

    before, after = cells_of(earlier), cells_of(later)
    models_before = {m.key: m for m in _models(earlier)}
    models_after = {m.key: m for m in _models(later)}
    shared = [key for key in models_before if key in models_after]

    rows: list[tuple] = []
    changes: list[ResultChange] = []
    solved = {key: [0, 0] for key in shared}
    for item, task in items:
        for key in shared:
            was, now = before.get((task.id, key)), after.get((task.id, key))
            if was is None or now is None:
                # A completed evaluation has a result for every task; one
                # without is not compared, never guessed.
                continue
            was_solved, now_solved = was.outcome == SOLVED, now.outcome == SOLVED
            solved[key][0] += was_solved
            solved[key][1] += now_solved
            change = (
                "same"
                if was_solved == now_solved
                else "improved"
                if now_solved
                else "worse"
            )
            name = models_after[key].name
            rows.append((task, item.revision, name, was, now, change))
            if change != "same":
                changes.append(
                    ResultChange(
                        task_id=task.id,
                        title=task.title,
                        revision=item.revision,
                        model_key=key,
                        model_name=name,
                        earlier=_cell(was),
                        later=_cell(now),
                        change=change,
                    )
                )

    def compared(evaluation: Evaluation) -> ComparedEvaluation:
        return ComparedEvaluation(
            id=evaluation.id,
            name=evaluation.name,
            queued_at=evaluation.queued_at,
            finished_at=evaluation.finished_at,
            settings=_settings(evaluation),
        )

    return (
        ComparisonOut(
            task_set=WorkspaceRef(id=task_set.id, name=task_set.name),
            version=version.number,
            task_count=len(items),
            earlier=compared(earlier),
            later=compared(later),
            settings_differ=_settings(earlier) != _settings(later),
            models=[
                ModelComparison(
                    key=key,
                    name=models_after[key].name,
                    model_earlier=models_before[key].model,
                    model_later=models_after[key].model,
                    solved_earlier=solved[key][0],
                    solved_later=solved[key][1],
                )
                for key in shared
            ],
            only_earlier=[m for k, m in models_before.items() if k not in models_after],
            only_later=[m for k, m in models_after.items() if k not in models_before],
            changes=changes,
            changed=len(changes),
            same=len(rows) - len(changes),
        ),
        rows,
    )


# These two are declared before the route for one evaluation: "compare"
# would otherwise be read as an evaluation's id.
@router.get("/evaluations/compare", response_model=ComparisonOut, responses=_ERRORS)
def compare_evaluations(
    access: WorkspaceMember,
    db: Db,
    a: Annotated[uuid.UUID, Query()],
    b: Annotated[uuid.UUID, Query()],
) -> ComparisonOut:
    """Two evaluations of the same frozen version, side by side."""
    return _compare(db, access.workspace.id, a, b)[0]


def csv_cell(value: object) -> str:
    """A value as a cell a spreadsheet will show and not run. A task's title
    is model-written: one that begins with `=`, `+`, `-` or `@` would be
    read as a formula, so it is written with a leading apostrophe, which
    spreadsheets show as text.
    """
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get(
    "/evaluations/compare/download",
    response_class=Response,
    responses={**_ERRORS, 200: {"content": {"text/csv": {}}}},
)
def download_comparison(
    access: EditorAccess,
    db: Db,
    a: Annotated[uuid.UUID, Query()],
    b: Annotated[uuid.UUID, Query()],
) -> Response:
    """The comparison as a CSV: a row for every task and model compared."""
    comparison, rows = _compare(db, access.workspace.id, a, b)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "Task",
            "Revision",
            "Model",
            f"Earlier ({comparison.earlier.queued_at:%Y-%m-%d})",
            f"Later ({comparison.later.queued_at:%Y-%m-%d})",
            "Change",
        ]
    )
    for task, revision, model, was, now, change in rows:
        writer.writerow(
            [
                csv_cell(task.title),
                revision,
                csv_cell(model),
                was.outcome,
                now.outcome,
                change,
            ]
        )
    log(
        db,
        access,
        "export.comparison",
        ("evaluation", comparison.later.id, comparison.later.name),
    )
    logger.info(
        "user %s downloaded the comparison of evaluations %s and %s",
        access.user_id,
        comparison.earlier.id,
        comparison.later.id,
    )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="comparison.csv"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/evaluations/{evaluation_id}", response_model=EvaluationOut, responses=_ERRORS
)
def read_evaluation(
    evaluation_id: uuid.UUID, access: WorkspaceMember, db: Db, settings: AppSettings
) -> EvaluationOut:
    """One evaluation: each model's totals and every task's result."""
    return _out(db, *_found(db, access.workspace.id, evaluation_id), settings.currency)


@router.get(
    "/evaluations/{evaluation_id}/results/{result_id}",
    response_model=AttemptOut,
    responses=_ERRORS,
)
def read_attempt(
    evaluation_id: uuid.UUID,
    result_id: uuid.UUID,
    access: WorkspaceMember,
    db: Db,
    settings: AppSettings,
) -> AttemptOut:
    """One attempt in full, with the change the model wrote."""
    evaluation, _, _ = _found(db, access.workspace.id, evaluation_id)
    row = db.execute(
        select(EvaluationResult, Task)
        .join(Task, Task.id == EvaluationResult.task_id)
        .where(
            EvaluationResult.id == result_id,
            EvaluationResult.evaluation_id == evaluation.id,
        )
    ).first()
    if row is None:
        raise not_found()
    result, task = row
    model = next(
        (m for m in _models(evaluation) if m.key == result.model_key),
        EvaluationModel(key=result.model_key, name="A model", model=""),
    )
    return AttemptOut(
        id=result.id,
        task_id=task.id,
        title=task.title,
        revision=result.revision,
        model=model,
        attempt=result.attempt,
        outcome=result.outcome,
        detail=result.detail,
        new_tests=result.new_tests,
        new_tests_not_passing=[str(n) for n in result.new_tests_not_passing],
        existing_tests_broken=[str(n) for n in result.existing_tests_broken],
        files_changed=[str(n) for n in result.files_changed],
        patch=result.patch,
        seconds=result.seconds,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        cost=result.cost,
        currency=settings.currency,
        created_at=result.created_at,
    )


@router.post(
    "/evaluations/{evaluation_id}/stop",
    response_model=EvaluationOut,
    responses=_ERRORS,
)
def stop_evaluation(
    evaluation_id: uuid.UUID, access: EditorAccess, db: Db, settings: AppSettings
) -> EvaluationOut:
    """Ask an evaluation to stop. What was decided is kept.

    A queued one ends here. A running one is marked `stopping`, and its
    worker ends it after the attempt in progress. Asking again, or after it
    has ended, changes nothing.
    """
    evaluation, task_set, version = _found(db, access.workspace.id, evaluation_id)
    now = datetime.now(UTC)
    # Each a single conditional update, so this cannot undo what a worker
    # does at the same moment.
    stopped = db.execute(
        update(Evaluation)
        .where(
            Evaluation.id == evaluation.id,
            Evaluation.status == EvaluationStatus.QUEUED,
        )
        .values(status=EvaluationStatus.STOPPED, finished_at=now, stop_requested_at=now)
    )
    changed = stopped.rowcount == 1
    if not changed:
        stopping = db.execute(
            update(Evaluation)
            .where(
                Evaluation.id == evaluation.id,
                Evaluation.status == EvaluationStatus.RUNNING,
            )
            .values(status=EvaluationStatus.STOPPING, stop_requested_at=now)
        )
        changed = stopping.rowcount == 1
    if changed:
        # Only a stop that changed something: asking again is not an act.
        log(
            db,
            access,
            "evaluation.stopped",
            ("evaluation", evaluation.id, evaluation.name),
        )
    db.flush()
    db.refresh(evaluation)
    return _out(db, evaluation, task_set, version, settings.currency)
