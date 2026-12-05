"""The evaluation job: every model attempts every task of a frozen version
(docs/PLATFORM_SLICES.md, P8).

One job per evaluation. It stores each result as it is decided, so a second
start (after its worker died) finds them and carries on: it never asks a
model again for a result it has.

Whether an attempt solved a task is decided by the engine from test results
(`engine/evaluate.py`). This module arranges the attempts and writes down
what the engine observed. Nothing a model says decides anything.

A saved model's key is decrypted here and nowhere else, and is taken out of
anything stored or logged. A model that cannot be used fails its own
attempts, with the reason, and the other models go on.
"""

from __future__ import annotations

import logging
import shutil
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import notifications, usage
from task_factory.dal.models import (
    Environment,
    Evaluation,
    EvaluationResult,
    EvaluationStatus,
    ModelCredential,
    Repository,
    Run,
    Task,
    TaskRevision,
    TaskSetVersionItem,
    Workspace,
)
from task_factory.engine import evaluate
from task_factory.engine.config import REASONING, EngineSettings
from task_factory.engine.errors import EngineError
from task_factory.engine.evaluate import Attempt, attempt_task
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import RepoEnv
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.stages.environment import restore_environment
from task_factory.utils import task_package
from task_factory.utils.crypto import Keyring
from task_factory.utils.git_address import (
    AddressRefused,
    CloneFailed,
    Resolver,
    resolve_host,
    scrub,
)
from task_factory.utils.pricing import Price
from task_factory.utils.task_package import PackageInvalid
from task_factory.workers import sandbox
from task_factory.workers.cloning import (
    Clone,
    folder_name,
    open_credential,
    stored_credential,
)
from task_factory.workers.heartbeat import Heartbeat
from task_factory.workers.models import (
    ModelUnusable,
    open_model,
    price_of_saved,
    scrub_keys,
    stored_model,
)

logger = logging.getLogger(__name__)

# The key of the server's own model among an evaluation's models.
SERVER_MODEL = "server"
# The most of a reason that is stored.
DETAIL_CHARS = 1000
_OURS = (EvaluationStatus.RUNNING, EvaluationStatus.STOPPING)
_ENDED = (
    EvaluationStatus.COMPLETED,
    EvaluationStatus.FAILED,
    EvaluationStatus.STOPPED,
)


class _Lost(Exception):
    """The evaluation is no longer this worker's."""


@dataclass(frozen=True)
class EvaluationDeps:
    """What the job needs from outside this module."""

    clone: Clone
    runner: TestRunner
    work_dir: Path
    # Builds a client: from a saved model's settings, or with none for the
    # server's own model. Raises an `EngineError` if it cannot.
    make_solver: Callable[..., LLMClient]
    # What the server's own model costs. None: not priced.
    server_price: Price | None = None
    model_hosts: frozenset[str] = frozenset()
    resolve_host: Resolver = resolve_host
    heartbeat_s: float = 10.0
    engine_settings: EngineSettings = EngineSettings()
    keyring: Keyring = Keyring()
    # Raised through untouched: the job's own time limit.
    passthrough: tuple[type[BaseException], ...] = ()


def _now() -> datetime:
    return datetime.now(UTC)


def claim(db: DbSession, evaluation_id: uuid.UUID, worker: str) -> bool:
    """Take a queued evaluation, or report that it is not there to take.
    One conditional update, so only one worker can.
    """
    now = _now()
    result = db.execute(
        update(Evaluation)
        .where(
            Evaluation.id == evaluation_id,
            Evaluation.status == EvaluationStatus.QUEUED,
        )
        .values(
            status=EvaluationStatus.RUNNING,
            worker=worker,
            started_at=func.coalesce(Evaluation.started_at, now),
            heartbeat_at=now,
            attempts=Evaluation.attempts + 1,
            error=None,
        )
    )
    db.commit()
    return result.rowcount == 1


class _Writer:
    """Every write this worker makes goes through here: one transaction that
    starts with an update conditional on the evaluation still being this
    worker's. If it is not, nothing is written and `_Lost` is raised.
    """

    def __init__(
        self, factory: sessionmaker[DbSession], evaluation_id: uuid.UUID, worker: str
    ) -> None:
        self.factory = factory
        self.evaluation_id = evaluation_id
        self.worker = worker

    def _ours(self):
        return (
            Evaluation.id == self.evaluation_id,
            Evaluation.status.in_(_OURS),
            Evaluation.worker == self.worker,
        )

    def write(
        self,
        values: dict[str, Any] | None = None,
        then: Callable[[DbSession], None] | None = None,
    ) -> None:
        with self.factory() as db:
            held = db.execute(
                update(Evaluation)
                .where(*self._ours())
                .values(heartbeat_at=_now(), **(values or {}))
            )
            if held.rowcount != 1:
                db.rollback()
                raise _Lost
            if then is not None:
                then(db)
            if (values or {}).get("status") in _ENDED:
                # In the same transaction as the end itself.
                notifications.evaluation_ended(db, self.evaluation_id)
            db.commit()

    def beat(self) -> None:
        with self.factory() as db:
            db.execute(
                update(Evaluation).where(*self._ours()).values(heartbeat_at=_now())
            )
            db.commit()

    def stop_requested(self) -> bool:
        with self.factory() as db:
            status = db.scalar(select(Evaluation.status).where(*self._ours()))
        if status is None:
            raise _Lost
        return status is EvaluationStatus.STOPPING

    def done(self) -> set[tuple[uuid.UUID, str, int]]:
        """(task, model, attempt) of every result stored so far."""
        with self.factory() as db:
            return {
                tuple(row)
                for row in db.execute(
                    select(
                        EvaluationResult.task_id,
                        EvaluationResult.model_key,
                        EvaluationResult.attempt,
                    ).where(EvaluationResult.evaluation_id == self.evaluation_id)
                )
            }

    def solved(self) -> set[tuple[uuid.UUID, str]]:
        """(task, model) that some stored attempt solved."""
        with self.factory() as db:
            return {
                tuple(row)
                for row in db.execute(
                    select(EvaluationResult.task_id, EvaluationResult.model_key).where(
                        EvaluationResult.evaluation_id == self.evaluation_id,
                        EvaluationResult.outcome == evaluate.SOLVED,
                    )
                )
            }


@dataclass(frozen=True)
class _Item:
    """One task of the version, with what attempting it needs."""

    task_id: uuid.UUID
    revision: int
    package: object
    repository_id: uuid.UUID
    repository_name: str
    address: str
    credential: object
    environment_id: uuid.UUID
    engine_env: dict[str, Any] | None


def _items(db: DbSession, version_id: uuid.UUID) -> list[_Item]:
    rows = db.execute(
        select(TaskSetVersionItem, TaskRevision, Task, Run, Repository, Environment)
        .join(
            TaskRevision,
            (TaskRevision.task_id == TaskSetVersionItem.task_id)
            & (TaskRevision.number == TaskSetVersionItem.revision),
        )
        .join(Task, Task.id == TaskSetVersionItem.task_id)
        .join(Run, Run.id == Task.run_id)
        .join(Repository, Repository.id == Task.repository_id)
        .join(Environment, Environment.id == Run.environment_id)
        .where(TaskSetVersionItem.version_id == version_id)
        .order_by(TaskSetVersionItem.position)
    ).all()
    return [
        _Item(
            task_id=item.task_id,
            revision=item.revision,
            # The frozen revision's package, not the task's as it is now.
            package=revision.package,
            repository_id=repository.id,
            repository_name=repository.name,
            address=repository.address,
            credential=stored_credential(repository.credential),
            environment_id=environment.id,
            engine_env=environment.engine_env,
        )
        for item, revision, _task, _run, repository, environment in rows
    ]


@dataclass
class _Solver:
    """A model of the evaluation, ready to be asked, or the reason it cannot
    be.
    """

    key: str
    client: LLMClient | None = None
    unusable: str | None = None
    # The model's name as its API knows it, and what it costs if it has a
    # price: the price in force when this job started.
    model: str = ""
    price: Price | None = None

    def tokens(self) -> tuple[int | None, int | None]:
        info = self.client.describe() if self.client else {}
        return info.get("input_tokens"), info.get("output_tokens")


def _solvers(
    db: DbSession,
    workspace_id: uuid.UUID,
    models: list[dict[str, Any]],
    deps: EvaluationDeps,
    keys: list[str],
) -> list[_Solver]:
    """A client for each model. One that cannot be made is kept, with why:
    its attempts are recorded as not made, and the others go on.
    """
    solvers: list[_Solver] = []
    for entry in models:
        key = str(entry.get("key"))
        name = str(entry.get("model") or "")
        try:
            if entry.get("model_id") is None:
                solvers.append(
                    _Solver(
                        key,
                        client=deps.make_solver(),
                        model=name,
                        price=deps.server_price,
                    )
                )
                continue
            row = db.scalar(
                select(ModelCredential).where(
                    ModelCredential.id == uuid.UUID(str(entry["model_id"])),
                    # The evaluation's own workspace, whatever the id says.
                    ModelCredential.workspace_id == workspace_id,
                )
            )
            if row is None:
                raise ModelUnusable(
                    f"The model {entry.get('name')} has been removed since this "
                    "evaluation was started."
                )
            settings = open_model(
                stored_model(row),
                deps.keyring,
                REASONING,
                deps.model_hosts,
                deps.resolve_host,
            )
            keys.append(settings.api_key)
            solvers.append(
                _Solver(
                    key,
                    client=deps.make_solver(settings),
                    # The saved model's name as it is now: it is what was asked.
                    model=row.model,
                    price=price_of_saved(row),
                )
            )
        except (ModelUnusable, EngineError, ValueError) as exc:
            solvers.append(
                _Solver(key, unusable=str(exc).strip() or "unusable", model=name)
            )
    return solvers


def _record(
    writer: _Writer,
    workspace_id: uuid.UUID,
    item: _Item,
    solver: _Solver,
    number: int,
    attempt: Attempt,
    tokens: tuple[int | None, int | None],
    clean: Callable[[str], str],
) -> None:
    key = solver.key

    def add(db: DbSession) -> None:
        # The attempt's line of the ledger, in the transaction that stores
        # its result: both or neither (docs/PLATFORM_SLICES.md, P11).
        spent = usage.record(
            db,
            workspace_id,
            usage.EVALUATION,
            "solver",
            solver.model,
            tokens[0],
            tokens[1],
            solver.price,
            evaluation_id=writer.evaluation_id,
            repository_id=item.repository_id,
            repository_name=item.repository_name,
        )
        db.add(
            EvaluationResult(
                evaluation_id=writer.evaluation_id,
                task_id=item.task_id,
                revision=item.revision,
                model_key=key,
                attempt=number,
                outcome=attempt.outcome,
                detail=clean(attempt.detail)[:DETAIL_CHARS],
                new_tests=attempt.new_tests,
                new_tests_not_passing=attempt.new_tests_not_passing,
                existing_tests_broken=attempt.existing_tests_broken,
                files_changed=attempt.files_changed,
                patch=clean(attempt.patch),
                seconds=attempt.seconds,
                input_tokens=tokens[0],
                output_tokens=tokens[1],
                cost=spent,
                created_at=_now(),
            )
        )

    writer.write(then=add)


def _used(before: tuple, after: tuple) -> tuple[int | None, int | None]:
    """What one attempt used: the client's count after it, less before."""
    return tuple(
        None if now is None else now - (was or 0)
        for was, now in zip(before, after, strict=True)
    )


def run_evaluation(
    factory: sessionmaker[DbSession],
    evaluation_id: uuid.UUID,
    worker: str,
    deps: EvaluationDeps,
) -> None:
    """Carry out one evaluation from where it stands to its end.

    Never raises for a model or a task that fails: that is a result.
    """
    with factory() as db:
        if not claim(db, evaluation_id, worker):
            logger.info("evaluation %s is not queued; nothing to do", evaluation_id)
            return
        evaluation = db.get(Evaluation, evaluation_id)
        workspace_id = evaluation.workspace_id
        settings = dict(evaluation.settings)
        # The limits the evaluation recorded when it was started; one from
        # before it recorded any uses the workspace's as they are now.
        deps = sandbox.limited(
            deps,
            settings.get("sandbox")
            or db.scalar(
                select(Workspace.sandbox_limits).where(Workspace.id == workspace_id)
            ),
        )
        models = list(evaluation.models)
        items = _items(db, evaluation.version_id)
        # The keys of the saved models, once decrypted, so that they can be
        # taken out of anything stored or logged.
        keys: list[str] = []
        solvers = _solvers(db, workspace_id, models, deps, keys)

    writer = _Writer(factory, evaluation_id, worker)
    workroot = deps.work_dir / f"evaluation-{evaluation_id}"
    # A killed worker never reached its clean-up, so an earlier start's
    # folder may still be here. Nothing in it is needed.
    shutil.rmtree(workroot, ignore_errors=True)
    credentials: list = []

    def clean(text: str) -> str:
        for credential in credentials:
            text = scrub(text, credential)
        # The engine names the role it used, which means nothing to someone
        # reading a model's result.
        return scrub_keys(text, keys).replace(f" for {REASONING}", "")

    attempts = int(settings.get("attempts", 1))
    time_limit_s = int(settings.get("time_limit_minutes", 15)) * 60
    stopped = False
    try:
        with Heartbeat(writer.beat, deps.heartbeat_s):
            done, solved = writer.done(), writer.solved()

            def wanted(item: _Item, key: str, number: int) -> bool:
                return (item.task_id, key, number) not in done and (
                    item.task_id,
                    key,
                ) not in solved

            # Tasks of one environment share a clone and a restored image.
            groups: dict[uuid.UUID, list[_Item]] = {}
            for item in items:
                groups.setdefault(item.environment_id, []).append(item)

            for index, group in enumerate(groups.values()):
                if stopped:
                    break
                first = group[0]
                prepared: tuple[RepoEnv, Path] | None = None
                problem = ""
                if any(
                    wanted(item, solver.key, number)
                    for item in group
                    for solver in solvers
                    for number in range(1, attempts + 1)
                ):
                    try:
                        if not first.engine_env:
                            raise EngineError(
                                "The environment these tasks were made in is no "
                                "longer stored."
                            )
                        env = RepoEnv.model_validate(first.engine_env)
                        source = workroot / f"repo-{index}" / folder_name(first.address)
                        credential = open_credential(
                            first.credential, first.address, deps.keyring
                        )
                        credentials.append(credential)
                        deps.clone(first.address, source, credential)
                        checkout = restore_environment(
                            str(source), env, deps.runner, workroot / f"work-{index}"
                        )
                        prepared = (env, checkout)
                    except (EngineError, AddressRefused, CloneFailed) as exc:
                        problem = (
                            "The repository could not be prepared: "
                            + (clean(str(exc)).strip().splitlines() or ["unknown"])[0]
                        )
                        logger.info("evaluation %s: %s", evaluation_id, problem)

                for solver in solvers:
                    if stopped:
                        break
                    for item in group:
                        if stopped:
                            break
                        for number in range(1, attempts + 1):
                            if not wanted(item, solver.key, number):
                                continue
                            if writer.stop_requested():
                                stopped = True
                                break
                            before = solver.tokens()
                            if solver.unusable is not None:
                                attempt = Attempt(evaluate.MODEL_ERROR, solver.unusable)
                            elif prepared is None:
                                attempt = Attempt(evaluate.COULD_NOT_RUN, problem)
                            else:
                                attempt = _attempt(
                                    solver.client,
                                    item,
                                    prepared,
                                    deps,
                                    workroot / "attempt",
                                    time_limit_s,
                                )
                            _record(
                                writer,
                                workspace_id,
                                item,
                                solver,
                                number,
                                attempt,
                                _used(before, solver.tokens()),
                                clean,
                            )
                            done.add((item.task_id, solver.key, number))
                            if attempt.solved:
                                solved.add((item.task_id, solver.key))
        writer.write(
            {
                "status": EvaluationStatus.STOPPED
                if stopped
                else EvaluationStatus.COMPLETED,
                "finished_at": _now(),
            }
        )
    except deps.passthrough:
        raise
    except _Lost:
        logger.info("evaluation %s is no longer ours; stopping", evaluation_id)
    except Exception as exc:
        logger.error(
            "evaluation %s failed unexpectedly\n%s",
            evaluation_id,
            clean("".join(traceback.format_exception(exc))),
        )
        try:
            # A bug's text may hold internals: logged above, replaced here.
            writer.write(
                {
                    "status": EvaluationStatus.FAILED,
                    "finished_at": _now(),
                    "error": "The evaluation failed unexpectedly. What was "
                    "decided before that is kept.",
                }
            )
        except _Lost:
            pass
    finally:
        shutil.rmtree(workroot, ignore_errors=True)


def _attempt(
    solver: LLMClient,
    item: _Item,
    prepared: tuple[RepoEnv, Path],
    deps: EvaluationDeps,
    workdir: Path,
    time_limit_s: int,
) -> Attempt:
    """One attempt at one task, from its frozen package."""
    env, checkout = prepared
    try:
        view = task_package.read(item.package)
    except PackageInvalid:
        return Attempt(
            evaluate.COULD_NOT_RUN,
            "The frozen revision's stored package cannot be read.",
        )
    tests = view.evidence.get("tests")
    expected = [
        name
        for group in ("fail_to_pass", "pass_to_pass")
        for name in (tests.get(group) or [] if isinstance(tests, dict) else [])
        if isinstance(name, str)
    ]
    shutil.rmtree(workdir, ignore_errors=True)
    settings = replace(
        deps.engine_settings,
        install_cmd=env.install_cmd,
        test_cmd=env.test_cmd,
        python_version=env.python_version,
    )
    return attempt_task(
        solver,
        view.instruction,
        view.tests,
        expected,
        view.setup_patch,
        env,
        checkout,
        deps.runner,
        settings,
        workdir,
        time_limit_s,
    )


def time_limit_reached(
    factory: sessionmaker[DbSession], evaluation_id: uuid.UUID, worker: str
) -> None:
    """Record that an evaluation was ended for going on too long. What was
    decided is kept.
    """
    try:
        _Writer(factory, evaluation_id, worker).write(
            {
                "status": EvaluationStatus.FAILED,
                "finished_at": _now(),
                "error": "The evaluation went on too long and was ended. What "
                "was decided before that is kept.",
            }
        )
    except _Lost:
        logger.info("evaluation %s is no longer ours", evaluation_id)


def recover_stale(
    db: DbSession,
    stale_after_s: int,
    requeue_after_s: int,
    max_attempts: int,
    send: Callable[[uuid.UUID], None],
    now: datetime | None = None,
) -> tuple[int, int]:
    """Put right evaluations that lost their worker or were never picked up.
    Returns (sent to the queue again, ended).

    One whose heartbeat stopped goes back to `queued` and is sent again, to
    carry on from the results it has, until it has been started
    `max_attempts` times; then it is failed. One that was being stopped is
    stopped. A queued one nobody picked up is sent again: only one worker
    can claim it.
    """
    now = now or _now()
    stale = db.scalars(
        select(Evaluation)
        .where(
            Evaluation.status.in_(_OURS),
            Evaluation.heartbeat_at < now - timedelta(seconds=stale_after_s),
        )
        .with_for_update(skip_locked=True)
    ).all()
    to_send: list[uuid.UUID] = []
    ended = 0
    for evaluation in stale:
        if evaluation.status is EvaluationStatus.STOPPING:
            evaluation.status = EvaluationStatus.STOPPED
        elif evaluation.attempts >= max_attempts:
            evaluation.status = EvaluationStatus.FAILED
            evaluation.error = (
                "The worker carrying out this evaluation stopped, "
                f"{evaluation.attempts} times. What was decided is kept."
            )
        else:
            evaluation.status = EvaluationStatus.QUEUED
            evaluation.worker = None
            to_send.append(evaluation.id)
            continue
        evaluation.finished_at = now
        db.flush()
        notifications.evaluation_ended(db, evaluation.id)
        ended += 1
    waiting = db.scalars(
        select(Evaluation.id).where(
            Evaluation.status == EvaluationStatus.QUEUED,
            Evaluation.queued_at < now - timedelta(seconds=requeue_after_s),
        )
    ).all()
    db.commit()
    for evaluation_id in {*to_send, *waiting}:
        send(evaluation_id)
    return len({*to_send, *waiting}), ended
