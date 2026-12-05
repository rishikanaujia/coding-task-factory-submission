"""Starting work: a run, an evaluation, an environment check.

The rules for whether something may start, and what is stored when it does,
are here, in one place. The API uses them when a person asks; the scheduler
uses them when a schedule is due (docs/PLATFORM_SLICES.md, P10). A schedule
can therefore start nothing a person could not, and is refused in the same
words.

Each function stores the record and returns it. It does not commit and does
not send the job: the caller commits first and sends after, so a worker can
find the record. A refusal is `CannotStart`, raised before anything is
stored.

This module may not import the API, the worker or the engine. What it
repeats from them (the name of the server's own model among an evaluation's
models, how a model works on a task) is held to them by
`task_factory/tests/test_api_matches_engine.py`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit, usage
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Evaluation,
    EvaluationStatus,
    ModelCredential,
    Repository,
    Run,
    RunStatus,
    Schedule,
    TaskSet,
    TaskSetVersion,
    TaskSetVersionItem,
    Workspace,
)
from task_factory.utils import generation_defaults, sandbox_limits

# A run or an evaluation in one of these states is in progress.
RUN_ACTIVE = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.STOPPING)
EVALUATION_ACTIVE = (
    EvaluationStatus.QUEUED,
    EvaluationStatus.RUNNING,
    EvaluationStatus.STOPPING,
)
# The key of the server's own model among an evaluation's models, and how a
# model works on a task.
SERVER_MODEL = "server"
SOLVER = "single_request"
# The most attempts one evaluation may make: it runs as one job, each
# attempt taking minutes.
EVALUATION_ATTEMPTS_MAX = 500


class CannotStart(Exception):
    """The work may not start. `status` and `code` are what the API answers
    with; `message` is written to be shown.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _model_for(
    db: DbSession,
    workspace_id: uuid.UUID,
    chosen: uuid.UUID | None,
    is_default,
    server_model: str | None,
    work: str,
) -> str | None:
    """The saved model a run uses for one kind of work, as its id, or None
    for the server's own model.

    What was chosen, if it is one of this workspace's (another workspace's
    answers like one that does not exist). Otherwise the workspace's
    default. Otherwise the server's own model, if it has one. If there is
    none of those the run is refused before it is stored: it could not have
    done anything.
    """
    if chosen is not None:
        found = db.scalar(
            select(ModelCredential.id).where(
                ModelCredential.id == chosen,
                ModelCredential.workspace_id == workspace_id,
            )
        )
        if found is None:
            raise CannotStart(
                422,
                "invalid_model",
                f"The model chosen as the one that {work} does not exist. "
                "Choose another.",
            )
        return str(found)
    default = db.scalar(
        select(ModelCredential.id).where(
            ModelCredential.workspace_id == workspace_id, is_default.is_(True)
        )
    )
    if default is not None:
        return str(default)
    if server_model is None:
        raise CannotStart(
            422,
            "model_required",
            f"Choose the model that {work}. This workspace has no default for "
            "it, and the server has no model of its own.",
        )
    return None


def _sandbox(workspace: Workspace) -> dict[str, Any]:
    """The workspace's sandbox limits, to be recorded on what is starting:
    work records the limits it ran under (docs/PLATFORM_SLICES.md, P16).

    Fail closed: limits that can no longer be read refuse the start. Not the
    recommended ones in their place: work must not run under limits nobody
    chose.
    """
    try:
        return sandbox_limits.read(workspace.sandbox_limits)
    except sandbox_limits.LimitsInvalid:
        raise CannotStart(
            409,
            "limits_unreadable",
            "This workspace's sandbox limits can no longer be read. An owner "
            "must save them again in Settings before work can start.",
        ) from None


def _schedule_name(db: DbSession, schedule_id: uuid.UUID | None) -> str | None:
    """The name of the schedule that is starting this, for the audit log."""
    if schedule_id is None:
        return None
    return db.scalar(select(Schedule.name).where(Schedule.id == schedule_id))


def _within_limit(db: DbSession, workspace: Workspace, priced: bool) -> None:
    """Refuse model work the workspace's spending limit does not allow
    (docs/PLATFORM_SLICES.md, P11). Asked last, when everything else about
    the start is in order, so that the limit is never the reason given for
    work that could not have started anyway.
    """
    refused = usage.refusal(db, workspace, priced)
    if refused is not None:
        raise CannotStart(409, *refused)


def _saved_is_priced(db: DbSession, model_id: object) -> bool:
    prices = db.execute(
        select(ModelCredential.price_input, ModelCredential.price_output).where(
            ModelCredential.id == uuid.UUID(str(model_id))
        )
    ).first()
    return prices is not None and None not in tuple(prices)


def start_run(
    db: DbSession,
    workspace: Workspace,
    user_id: uuid.UUID,
    repository_id: uuid.UUID,
    given: dict[str, Any],
    server_models: tuple[str | None, str | None],
    token_name: str | None = None,
    schedule_id: uuid.UUID | None = None,
    server_priced: tuple[bool, bool] = (False, False),
) -> Run:
    """Queue a run on a repository whose newest environment check is ready.

    `given` is what was asked for: any run setting may be left out or None,
    and takes the workspace's default; `author_model_id` and
    `designer_model_id` name saved models. `server_models` is the names of
    the server's own (author, designer), None where it has none, and
    `server_priced` whether each of those has a price.
    """
    # Locked for the rest of the transaction, so two starts for the same
    # repository cannot both find it free and each start a run.
    repository = db.scalar(
        select(Repository)
        .where(Repository.id == repository_id, Repository.workspace_id == workspace.id)
        .with_for_update()
    )
    if repository is None:
        # A repository in another workspace answers the same.
        raise CannotStart(422, "invalid_repository", "That repository does not exist.")

    check = db.scalar(
        select(Environment)
        .where(Environment.repository_id == repository.id)
        .order_by(Environment.queued_at.desc(), Environment.id.desc())
        .limit(1)
    )
    if check is None or check.status is not CheckStatus.READY:
        raise CannotStart(
            409,
            "environment_not_ready",
            f"{repository.name} has no ready environment check. Tasks can be "
            "generated once its newest check has succeeded.",
        )
    active = db.scalar(
        select(Run.id).where(
            Run.repository_id == repository.id, Run.status.in_(RUN_ACTIVE)
        )
    )
    if active is not None:
        raise CannotStart(
            409,
            "run_in_progress",
            f"{repository.name} already has a run in progress. Wait for it to "
            "end, or stop it.",
        )

    try:
        defaults = generation_defaults.read(workspace.generation_defaults)
    except generation_defaults.DefaultsInvalid:
        # Fail closed: not the recommended values in their place. A run must
        # not quietly use values nobody chose.
        raise CannotStart(
            409,
            "defaults_unreadable",
            "This workspace's generation defaults can no longer be read. An "
            "owner must save them again in Settings before a run can start.",
        ) from None
    # What the run was given, and the workspace's default for the rest. The
    # duplicate threshold is always the workspace's.
    asked = {
        name: defaults[name] if given.get(name) is None else given[name]
        for name in generation_defaults.RUN_VALUES
    }

    def chosen(name: str) -> uuid.UUID | None:
        value = given.get(name)
        return uuid.UUID(str(value)) if value else None

    asked["sandbox"] = _sandbox(workspace)
    asked["author_model_id"] = _model_for(
        db,
        workspace.id,
        chosen("author_model_id"),
        ModelCredential.default_for_author,
        server_models[0],
        "writes the tasks",
    )
    asked["designer_model_id"] = _model_for(
        db,
        workspace.id,
        chosen("designer_model_id"),
        ModelCredential.default_for_designer,
        server_models[1],
        "designs the tasks",
    )
    _within_limit(
        db,
        workspace,
        all(
            _saved_is_priced(db, asked[name]) if asked[name] else server_priced[i]
            for i, name in enumerate(("author_model_id", "designer_model_id"))
        ),
    )

    run = Run(
        workspace_id=workspace.id,
        repository_id=repository.id,
        environment_id=check.id,
        status=RunStatus.QUEUED,
        settings=asked,
        started_by=user_id,
        started_with_token=token_name,
        schedule_id=schedule_id,
        # Set here, not left to the database's default: see `start_check`.
        queued_at=datetime.now(UTC),
    )
    db.add(run)
    db.flush()
    audit.record(
        db,
        workspace.id,
        user_id,
        "run.started",
        ("run", run.id, repository.name),
        token_name=token_name,
        schedule_name=_schedule_name(db, schedule_id),
        task_count=asked.get("task_count"),
    )
    return run


def start_evaluation(
    db: DbSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    name: str,
    task_set_id: uuid.UUID,
    version_number: int,
    model_ids: list[uuid.UUID | None],
    attempts: int,
    time_limit_minutes: int,
    server_model: str | None,
    schedule_id: uuid.UUID | None = None,
    server_priced: bool = False,
    token_name: str | None = None,
) -> Evaluation:
    """Queue an evaluation of a frozen version against the models chosen.
    None among `model_ids` is the server's own model, and `server_priced`
    says whether that one has a price.
    """
    # The version's row is held for the transaction, so two starts cannot
    # both find it free and each start an evaluation of it.
    found = db.execute(
        select(TaskSetVersion, TaskSet)
        .join(TaskSet, TaskSet.id == TaskSetVersion.task_set_id)
        .where(
            TaskSet.id == task_set_id,
            TaskSet.workspace_id == workspace_id,
            TaskSetVersion.number == version_number,
        )
        .with_for_update(of=TaskSetVersion)
    ).first()
    if found is None:
        # Another workspace's set answers the same.
        raise CannotStart(
            422, "invalid_version", "That frozen version of a task set does not exist."
        )
    version, task_set = found
    if not model_ids:
        raise CannotStart(422, "invalid_model", "Choose at least one model.")
    if len(set(model_ids)) != len(model_ids):
        raise CannotStart(422, "model_twice", "A model can be chosen only once.")

    models = []
    priced = True
    for model_id in model_ids:
        if model_id is None:
            if server_model is None:
                raise CannotStart(
                    422, "invalid_model", "The server has no model of its own."
                )
            models.append(
                {
                    "key": SERVER_MODEL,
                    "model_id": None,
                    "name": "The server's model",
                    "model": server_model,
                }
            )
            priced = priced and server_priced
            continue
        saved = db.scalar(
            select(ModelCredential).where(
                ModelCredential.id == model_id,
                ModelCredential.workspace_id == workspace_id,
            )
        )
        if saved is None:
            # Another workspace's model answers like one that is not there.
            raise CannotStart(422, "invalid_model", "One of the models does not exist.")
        models.append(
            {
                "key": str(saved.id),
                "model_id": str(saved.id),
                "name": saved.name,
                "model": saved.model,
            }
        )
        priced = priced and None not in (saved.price_input, saved.price_output)

    tasks = (
        db.scalar(
            select(func.count())
            .select_from(TaskSetVersionItem)
            .where(TaskSetVersionItem.version_id == version.id)
        )
        or 0
    )
    total = tasks * len(models) * attempts
    if total > EVALUATION_ATTEMPTS_MAX:
        raise CannotStart(
            422,
            "too_many_attempts",
            f"That is {total} attempts ({tasks} tasks, {len(models)} models, "
            f"{attempts} attempts each). One evaluation can make at most "
            f"{EVALUATION_ATTEMPTS_MAX}.",
        )
    active = db.scalar(
        select(Evaluation.id).where(
            Evaluation.version_id == version.id,
            Evaluation.status.in_(EVALUATION_ACTIVE),
        )
    )
    if active is not None:
        raise CannotStart(
            409,
            "evaluation_in_progress",
            f"Version {version.number} of {task_set.name} already has an "
            "evaluation in progress. Wait for it to end, or stop it.",
        )

    _within_limit(db, db.get(Workspace, workspace_id), priced)
    evaluation = Evaluation(
        workspace_id=workspace_id,
        version_id=version.id,
        name=name.strip(),
        status=EvaluationStatus.QUEUED,
        settings={
            "attempts": attempts,
            "time_limit_minutes": time_limit_minutes,
            "solver": SOLVER,
            "sandbox": _sandbox(db.get(Workspace, workspace_id)),
        },
        models=models,
        started_by=user_id,
        schedule_id=schedule_id,
        # Set here, not left to the database's default.
        queued_at=datetime.now(UTC),
    )
    db.add(evaluation)
    db.flush()
    audit.record(
        db,
        workspace_id,
        user_id,
        "evaluation.started",
        ("evaluation", evaluation.id, evaluation.name),
        token_name=token_name,
        schedule_name=_schedule_name(db, schedule_id),
        models=len(models),
        attempts=attempts,
    )
    return evaluation


def start_check(
    db: DbSession,
    repository: Repository,
    user_id: uuid.UUID | None,
    install_cmd: str | None = None,
    test_cmd: str | None = None,
    python_version: str | None = None,
    *,
    token_name: str | None = None,
    schedule_name: str | None = None,
    first: bool = False,
) -> Environment:
    """Queue an environment check of a repository. `first` is the check
    made when the repository is added, which is recorded as the adding.
    """
    check = Environment(
        workspace_id=repository.workspace_id,
        repository_id=repository.id,
        status=CheckStatus.QUEUED,
        requested_install_cmd=install_cmd,
        requested_test_cmd=test_cmd,
        requested_python_version=python_version,
        requested_by=user_id,
        # Set here, not left to the database's default. That default is the
        # time the transaction began, so two checks queued in one transaction
        # would tie, and "the newest check" would be arbitrary.
        queued_at=datetime.now(UTC),
    )
    db.add(check)
    db.flush()
    if not first:
        audit.record(
            db,
            repository.workspace_id,
            user_id,
            "check.started",
            ("repository", repository.id, repository.name),
            token_name=token_name,
            schedule_name=schedule_name,
        )
    return check
