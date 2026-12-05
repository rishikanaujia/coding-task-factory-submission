"""A generation run as a background job (docs/PLATFORM_SLICES.md, P3).

This is engine stages 2 to 6 for a run record: map the repository, ask the
designer for proposals, and build each kept proposal into a task. The engine
does the work and decides what is accepted; nothing here changes that. This
module moves what happens into the database as it happens, so that the run's
page can show it, a run can be stopped, and a run whose worker died carries on
from where it was instead of starting again.

One job does the whole run, one task after another. What is finished is
stored when it finishes: the proposals as soon as they are selected, each task
as soon as it is decided. A second start of the same run therefore finds the
proposals already there, does not ask the designer again, and builds only the
tasks still pending.

The functions take what they depend on (the clone, the models, the runner) as
arguments, so tests replace them and need no network, model or Docker.
"""

from __future__ import annotations

import logging
import shutil
import traceback
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import events, notifications, usage
from task_factory.dal.models import (
    Environment,
    ModelCredential,
    Repository,
    Run,
    RunStatus,
    Task,
    TaskStatus,
    Workspace,
)
from task_factory.dal.revisions import add_revision
from task_factory.engine import pipeline
from task_factory.engine.config import NON_REASONING, REASONING, EngineSettings
from task_factory.engine.errors import EngineError, PackageError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import (
    RepoEnv,
    TaskOutcome,
    TaskSize,
    TaskSpec,
    TaskType,
)
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.stages.environment import restore_environment
from task_factory.engine.stages.package import package_files, task_id
from task_factory.engine.stages.propose import propose_tasks, select_specs, similarity
from task_factory.engine.stages.repomap import build_repo_map, source_files
from task_factory.utils.crypto import Keyring
from task_factory.utils.git_address import (
    AddressRefused,
    CloneFailed,
    GitCredential,
    Resolver,
    resolve_host,
    scrub,
)
from task_factory.utils.pricing import Price
from task_factory.workers import sandbox
from task_factory.workers.cloning import (
    Clone,
    folder_name,
    mark_used,
    open_credential,
    stored_credential,
)
from task_factory.workers.heartbeat import Heartbeat
from task_factory.workers.models import (
    ModelUnusable,
    StoredModel,
    open_model,
    scrub_keys,
    stored_model,
)

logger = logging.getLogger(__name__)

# The most of a rejected task's test output kept in the database. The end is
# what explains a failure.
LOG_TAIL_CHARS = 20_000

STAGE_PREPARE = "prepare"
STAGE_MAP = "map"
STAGE_PROPOSE = "propose"
STAGE_BUILD = "build"
STAGES = (STAGE_PREPARE, STAGE_MAP, STAGE_PROPOSE, STAGE_BUILD)

_STAGE_TEXT = {
    STAGE_PREPARE: "Preparing the repository and its test environment.",
    STAGE_MAP: "Mapping the repository.",
    STAGE_PROPOSE: "Asking the task designer for proposals.",
    STAGE_BUILD: "Building tasks.",
}

# A run this worker may still write to: it is running, or was asked to stop
# and has not yet reached a point where it can.
_OURS = (RunStatus.RUNNING, RunStatus.STOPPING)

# Tasks that have not been decided.
_UNDECIDED = (TaskStatus.PENDING, TaskStatus.BUILDING)

# What is recorded about a model: which one, how it was asked, and how much
# it was used. Never its endpoint, which is private to whoever runs the
# server, and never its key, which `describe()` does not have anyway.
_MODEL_FIELDS = ("provider", "role", "model", "structured_output")
_USAGE_FIELDS = ("requests", "input_tokens", "output_tokens")


@dataclass(frozen=True)
class Models:
    """The model clients a run uses, one per agent."""

    designer: LLMClient
    author: LLMClient
    # None when the blind-solve check is off.
    solver: LLMClient | None = None

    def agents(self) -> dict[str, LLMClient]:
        agents = {"designer": self.designer, "author": self.author}
        if self.solver is not None:
            agents["solver"] = self.solver
        return agents


@dataclass(frozen=True)
class RunDeps:
    """What a run needs from outside this module."""

    clone: Clone
    runner: TestRunner
    work_dir: Path
    # Builds the clients; the argument says whether a solver is needed. Called
    # before anything else is done, so a missing model setting fails the run
    # before a clone, a container or a model request (RUN-06). When the run
    # chose saved models it is also given `author` and `designer`, the
    # settings to build each from; without them it uses the server's own.
    make_models: Callable[..., Models]
    # Hosts a saved model's endpoint may name although they are not public,
    # and how a host name is looked up. The endpoint is checked again here,
    # every time a model is used.
    model_hosts: frozenset[str] = frozenset()
    resolve_host: Resolver = resolve_host
    heartbeat_s: float = 10.0
    engine_settings: EngineSettings = EngineSettings()
    keyring: Keyring = Keyring()
    # What the server's own models cost, by the agent whose model it is
    # ("author", "designer"). An agent left out, or None, is not priced.
    server_prices: Mapping[str, Price | None] = field(default_factory=dict)
    # Exceptions that must reach the caller instead of being recorded as a
    # failed run: the job runner's "time limit reached" signal.
    passthrough: tuple[type[BaseException], ...] = ()


class _Lost(Exception):
    """The run is no longer this worker's: it was deleted, or taken back
    after a missed heartbeat. Whatever was about to be written is dropped.
    """


def _now() -> datetime:
    return datetime.now(UTC)


def claim(db: DbSession, run_id: uuid.UUID, worker: str) -> bool:
    """Take a queued run, or report that it is not there to take.

    One conditional update: if two workers receive the same job, only one
    changes the row (docs/TDD.md, 7.2). Also false when the run was deleted,
    stopped before it started, or is already someone's.
    """
    now = _now()
    result = db.execute(
        update(Run)
        .where(Run.id == run_id, Run.status == RunStatus.QUEUED)
        .values(
            status=RunStatus.RUNNING,
            worker=worker,
            # Kept from the first start, so a resumed run shows when it began.
            started_at=func.coalesce(Run.started_at, now),
            heartbeat_at=now,
            attempts=Run.attempts + 1,
            error=None,
            failed_stage=None,
        )
    )
    db.commit()
    return result.rowcount == 1


# The states a run ends in.
_ENDED = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.STOPPED)


class _Writer:
    """Every write this worker makes to its run goes through here.

    Each is one transaction that starts with an update conditional on the run
    still being this worker's. If it is not, nothing is written and `_Lost` is
    raised, so a worker that lost its run cannot overwrite what the worker
    that has it now recorded. That first update also locks the run's row,
    which is what makes numbering its events safe.
    """

    def __init__(
        self,
        factory: sessionmaker[DbSession],
        run_id: uuid.UUID,
        workspace_id: uuid.UUID,
        worker: str,
    ) -> None:
        self.factory = factory
        self.run_id = run_id
        self.workspace_id = workspace_id
        self.worker = worker
        # Set once the run has its model clients. `usage` gives what to
        # store on the run about them; `ledger` writes what was used since
        # the last write as lines of the ledger, in the same transaction.
        self.usage: Callable[[], dict[str, dict[str, Any]]] | None = None
        self.ledger: _Ledger | None = None

    def _ours(self):
        return (
            Run.id == self.run_id,
            Run.status.in_(_OURS),
            Run.worker == self.worker,
        )

    def write(
        self,
        values: dict[str, Any] | None = None,
        event: tuple[str, str, dict[str, Any] | None] | None = None,
        then: Callable[[DbSession], None] | None = None,
    ) -> None:
        with self.factory() as db:
            result = db.execute(
                update(Run)
                .where(*self._ours())
                .values(heartbeat_at=_now(), **(values or {}))
            )
            if result.rowcount != 1:
                db.rollback()
                raise _Lost
            if then is not None:
                then(db)
            # Whenever the run's usage is stored, what was used since the
            # last time goes to the ledger with it: both or neither.
            settle = (
                self.ledger.write(db)
                if self.ledger is not None and "models" in (values or {})
                else None
            )
            if event is not None:
                events.add_event(db, (self.workspace_id, self.run_id), *event)
            if (values or {}).get("status") in _ENDED:
                # In the same transaction as the end itself, after the tasks
                # never decided were marked, so the counts are final.
                notifications.run_ended(db, self.run_id)
            db.commit()
            if settle is not None:
                settle()

    def beat(self) -> None:
        """Report that the run is alive. Never raises for a lost run: the
        next real write will find that out.
        """
        with self.factory() as db:
            db.execute(update(Run).where(*self._ours()).values(heartbeat_at=_now()))
            db.commit()

    def stop_requested(self) -> bool:
        with self.factory() as db:
            status = db.scalar(select(Run.status).where(*self._ours()))
        if status is None:
            raise _Lost
        return status is RunStatus.STOPPING

    def task(self, task_id: uuid.UUID, **values: Any) -> Callable[[DbSession], None]:
        """An update of one of the run's tasks, for `write(then=...)`."""

        def apply(db: DbSession) -> None:
            db.execute(
                update(Task)
                .where(Task.id == task_id, Task.run_id == self.run_id)
                .values(**values)
            )

        return apply

    def decided(
        self,
        task_id: uuid.UUID,
        values: dict[str, Any],
        package: dict[str, str] | None,
    ) -> Callable[[DbSession], None]:
        """A task's result, for `write(then=...)`. An accepted task's package
        is stored as its first revision, and the task then awaits review; a
        rejected task has no revision and is never reviewed.
        """
        update_task = self.task(task_id, **values)

        def apply(db: DbSession) -> None:
            update_task(db)
            if package is not None:
                add_revision(db, task_id, self.workspace_id, package)

        return apply

    def close(
        self,
        status: RunStatus,
        event: tuple[str, str, dict[str, Any] | None],
        **values: Any,
    ) -> None:
        """End the run. Tasks that were never decided are marked skipped, so
        no task of an ended run is left looking as if it were still to come.
        """

        def skip_undecided(db: DbSession) -> None:
            db.execute(
                update(Task)
                .where(Task.run_id == self.run_id, Task.status.in_(_UNDECIDED))
                .values(status=TaskStatus.SKIPPED, finished_at=_now())
            )

        if self.usage is not None:
            # However the run ends, also when it fails: what it used up to
            # here is recorded, not only what its last finished task used.
            values.setdefault("models", self.usage())
        self.write(
            {"status": status, "finished_at": _now(), **values},
            event=event,
            then=skip_undecided,
        )


class _Ledger:
    """Writes what a run's models used since the last write as lines of
    the ledger (docs/PLATFORM_SLICES.md, P11).

    The clients count from when this worker made them. What has already
    been written is remembered here, and moved forward only once the
    transaction that wrote the lines has committed, so a write that is lost
    is written again by the next one and nothing is counted twice.
    """

    def __init__(
        self,
        models: Models,
        prices: Mapping[str, Price | None],
        workspace_id: uuid.UUID,
        run_id: uuid.UUID,
    ) -> None:
        self.models = models
        self.prices = prices
        self.workspace_id = workspace_id
        self.run_id = run_id
        self.written: dict[str, tuple[int | None, ...]] = {}

    def write(self, db: DbSession) -> Callable[[], None]:
        """Add the lines to `db`. Returns what to call after the commit."""
        repository = db.execute(
            select(Repository.id, Repository.name)
            .join(Run, Run.repository_id == Repository.id)
            .where(Run.id == self.run_id)
        ).first()
        counted: dict[str, tuple[int | None, ...]] = {}
        for agent, client in self.models.agents().items():
            info = client.describe()
            now = tuple(info.get(name) for name in _USAGE_FIELDS)
            was = self.written.get(agent, (None, None, None))
            # A count the model's API does not report stays None.
            requests, used_in, used_out = (
                None if n is None else n - (w or 0)
                for n, w in zip(now, was, strict=True)
            )
            usage.record(
                db,
                self.workspace_id,
                usage.RUN,
                agent,
                str(info.get("model") or ""),
                used_in,
                used_out,
                self.prices.get(agent),
                requests=requests,
                run_id=self.run_id,
                repository_id=repository.id if repository else None,
                repository_name=repository.name if repository else None,
            )
            counted[agent] = now

        def settle() -> None:
            self.written = counted

        return settle


def _usage(
    models: Models, before: dict[str, dict[str, Any]] | None
) -> dict[str, dict[str, Any]]:
    """Which model each agent used and how much, to store with the run.

    `before` is what earlier starts of this run recorded; the clients count
    only from when this worker made them, so the two are added. A count the
    model's API did not report stays None: unknown is not zero.
    """
    recorded: dict[str, dict[str, Any]] = {}
    for agent, client in models.agents().items():
        info = client.describe()
        earlier = (before or {}).get(agent, {})
        entry: dict[str, Any] = {k: info[k] for k in _MODEL_FIELDS if k in info}
        for name in _USAGE_FIELDS:
            now, was = info.get(name), earlier.get(name)
            entry[name] = (
                None if now is None and was is None else (now or 0) + (was or 0)
            )
        recorded[agent] = entry
    # An agent an earlier start used and this one does not is kept as it was.
    for agent, entry in (before or {}).items():
        recorded.setdefault(agent, entry)
    return recorded


def _engine_settings(
    base: EngineSettings, env: RepoEnv, asked: dict[str, Any]
) -> EngineSettings:
    """The engine's settings for this run: the environment's commands, which
    are the ones its baseline was measured with, and what the run asked for.
    """
    return replace(
        base,
        install_cmd=env.install_cmd,
        test_cmd=env.test_cmd,
        python_version=env.python_version,
        max_repairs=asked["max_repairs"],
        validation_runs=asked["validation_runs"],
        blind_solve=asked["blind_solve"],
        partial_patch=asked["partial_patch"],
        # The workspace's threshold when the run started. A run made before
        # it could be set has none and keeps the engine's.
        duplicate_threshold=(
            asked["duplicate_percent"] / 100
            if asked.get("duplicate_percent") is not None
            else base.duplicate_threshold
        ),
    )


def _task_result(
    outcome: TaskOutcome,
    package: dict[str, str] | None,
    reason: str | None,
) -> dict[str, Any]:
    validation = outcome.validation
    accepted = package is not None
    return {
        "status": TaskStatus.ACCEPTED if accepted else TaskStatus.REJECTED,
        "attempts": outcome.attempts,
        "attempt_failures": outcome.attempt_failures,
        "reason": None if accepted else reason,
        "checks": [c.model_dump(mode="json") for c in validation.checks]
        if validation
        else None,
        "files_changed": outcome.files_changed,
        "lines_changed": outcome.lines_changed,
        "max_similarity": outcome.max_similarity,
        "duration_s": outcome.duration_s,
        # Kept only when the task was rejected: it is what explains why.
        "log_tail": (
            (validation.log_tail[-LOG_TAIL_CHARS:] or None)
            if validation and not accepted
            else None
        ),
        "finished_at": _now(),
    }


def run_generation(
    factory: sessionmaker[DbSession],
    run_id: uuid.UUID,
    worker: str,
    deps: RunDeps,
) -> None:
    """Carry out one run from where it is to its end.

    Never raises for a run that fails: the failure and the stage it happened
    in are stored, and that is the result.
    """
    with factory() as db:
        if not claim(db, run_id, worker):
            logger.info("run %s is not queued; nothing to do", run_id)
            return
        run = db.get(Run, run_id)
        repository = db.get(Repository, run.repository_id)
        environment = db.get(Environment, run.environment_id)
        workspace_id = run.workspace_id
        asked = dict(run.settings)
        attempt = run.attempts
        proposed_before = run.proposed is not None
        usage_before = run.models
        address = repository.address
        stored = stored_credential(repository.credential)
        # Loaded here because it is deferred: the full record of the
        # environment, with the names of the reliably passing tests.
        engine_env = environment.engine_env
        chosen = {
            agent: _chosen_model(db, workspace_id, asked.get(f"{agent}_model_id"))
            for agent in ("author", "designer")
        }
        # The limits the run recorded when it was started. A run from before
        # it recorded any uses the workspace's as they are now.
        limits = asked.get("sandbox") or db.scalar(
            select(Workspace.sandbox_limits).where(Workspace.id == workspace_id)
        )
    deps = sandbox.limited(deps, limits)

    writer = _Writer(factory, run_id, workspace_id, worker)
    workroot = deps.work_dir / f"run-{run_id}"
    # A worker that was killed never reached its clean-up, so the folder of an
    # earlier start may still be here, and a clone into it would be refused.
    # Found by killing a worker during a real run. Nothing in it is needed:
    # what a job has finished is in the database.
    shutil.rmtree(workroot, ignore_errors=True)
    stage = [STAGE_PREPARE]
    # The decrypted credential, once there is one, so that its secret can be
    # taken out of anything that is about to be stored or logged.
    opened: list[GitCredential | None] = [None]

    # The keys of the models this run uses, once decrypted, for the same
    # reason.
    keys: list[str] = []

    def clean(text: str) -> str:
        return scrub_keys(scrub(text, opened[0]), keys)

    def text_of(exc: BaseException) -> str:
        return clean(str(exc).strip() or type(exc).__name__)

    def enter(name: str) -> None:
        stage[0] = name
        writer.write(
            {"stage": name},
            event=(events.STAGE_STARTED, _STAGE_TEXT[name], {"stage": name}),
        )

    def fail(message: str) -> None:
        writer.close(
            RunStatus.FAILED,
            (events.RUN_FAILED, message, {"stage": stage[0]}),
            error=message,
            failed_stage=stage[0],
        )

    try:
        writer.write(
            {"stage": STAGE_PREPARE},
            event=(
                events.RUN_STARTED,
                "Run started."
                if attempt == 1
                else f"Run resumed after its worker stopped (start {attempt}).",
                {"attempt": attempt},
            ),
        )
        with Heartbeat(writer.beat, deps.heartbeat_s):
            _generate(
                writer,
                deps,
                asked,
                engine_env,
                address,
                stored,
                opened,
                workroot,
                proposed_before,
                usage_before,
                enter,
                chosen,
                keys,
            )
    except deps.passthrough:
        raise
    except _Lost:
        logger.info("run %s is no longer ours; stopping work on it", run_id)
    except (EngineError, AddressRefused, CloneFailed) as exc:
        # Expected failures, written to be shown: a clone that was refused,
        # an environment that cannot be rebuilt, missing model settings, a
        # designer that returned nothing usable.
        logger.info("run %s failed in %s: %s", run_id, stage[0], text_of(exc))
        try:
            fail(text_of(exc).splitlines()[0])
        except _Lost:
            logger.info("run %s is no longer ours; failure dropped", run_id)
    except Exception as exc:
        logger.error(
            "run %s failed unexpectedly\n%s",
            run_id,
            clean("".join(traceback.format_exception(exc))),
        )
        try:
            # An unexpected error's text may hold internals, so it is logged
            # above and replaced here.
            fail("The run failed unexpectedly.")
        except _Lost:
            logger.info("run %s is no longer ours; failure dropped", run_id)
    finally:
        shutil.rmtree(workroot, ignore_errors=True)


def _generate(
    writer: _Writer,
    deps: RunDeps,
    asked: dict[str, Any],
    engine_env: dict[str, Any] | None,
    address: str,
    stored,
    opened: list[GitCredential | None],
    workroot: Path,
    proposed_before: bool,
    usage_before: dict[str, dict[str, Any]] | None,
    enter: Callable[[str], None],
    chosen: dict[str, StoredModel | _Gone | None],
    keys: list[str],
) -> None:
    """The work of a run. Raises for anything that ends it early."""
    # --- prepare: nothing here asks a model anything ----------------------
    # The clients first: a missing model setting must stop the run before a
    # clone or a container is paid for, and before any request (RUN-06).
    saved = {
        agent: _open_chosen(
            choice,
            deps,
            REASONING if agent == "author" else NON_REASONING,
            keys,
        )
        for agent, choice in chosen.items()
    }
    with_solver = bool(asked["blind_solve"])
    models = (
        deps.make_models(with_solver, **saved)
        if any(saved.values())
        else deps.make_models(with_solver)
    )
    # The price of each agent's model: the saved model's own, or the
    # server's. The solver shares the author's model.
    prices = {
        agent: choice.price
        if isinstance(choice, StoredModel)
        else deps.server_prices.get(agent)
        for agent, choice in chosen.items()
    }
    prices["solver"] = prices.get("author")
    writer.usage = lambda: _usage(models, usage_before)
    writer.ledger = _Ledger(models, prices, writer.workspace_id, writer.run_id)
    if not engine_env:
        raise EngineError(
            "The environment check this run uses has no stored record. Check "
            "the repository again and start a new run."
        )
    env = RepoEnv.model_validate(engine_env)
    settings = _engine_settings(deps.engine_settings, env, asked)

    source = workroot / folder_name(address)
    opened[0] = open_credential(stored, address, deps.keyring)
    deps.clone(address, source, opened[0])
    if stored is not None:
        mark_used(writer.factory, stored.id)
    checkout = restore_environment(str(source), env, deps.runner, workroot / "work")

    # --- map ------------------------------------------------------------------
    enter(STAGE_MAP)
    repo_map = build_repo_map(checkout)
    _, test_files = source_files(checkout)

    # --- propose: once per run, however many times it is started ------------
    if not proposed_before:
        enter(STAGE_PROPOSE)
        types = [TaskType(t) for t in asked["types"]]
        sizes = [TaskSize(s) for s in asked["sizes"]]
        candidates = propose_tasks(
            models.designer, repo_map, asked["task_count"], types, sizes
        )
        specs, duplicates, invalid = select_specs(
            candidates,
            checkout,
            asked["task_count"],
            settings.duplicate_threshold,
            types,
            sizes,
        )

        def store_proposals(db: DbSession) -> None:
            for position, spec in enumerate(specs, start=1):
                db.add(
                    Task(
                        workspace_id=writer.workspace_id,
                        run_id=writer.run_id,
                        repository_id=_repository_id(db, writer.run_id),
                        position=position,
                        slug=task_id(position, spec.title),
                        title=spec.title[:500],
                        type=spec.type.value,
                        size=spec.size.value,
                        area=spec.area[:500],
                        spec=spec.model_dump(mode="json"),
                        status=TaskStatus.PENDING,
                    )
                )

        # The proposals, the counts and the usage so far are stored together,
        # so a run is never left with the designer paid for and nothing kept.
        writer.write(
            {
                "proposed": len(candidates),
                "dropped_as_duplicate": duplicates,
                "dropped_as_invalid": invalid,
                "models": _usage(models, usage_before),
            },
            event=(
                events.PROPOSALS_SELECTED,
                f"{len(candidates)} proposed: {len(specs)} kept, "
                f"{len(duplicates)} dropped as duplicate, "
                f"{len(invalid)} dropped as invalid.",
                {
                    "proposed": len(candidates),
                    "kept": len(specs),
                    "dropped_as_duplicate": duplicates,
                    "dropped_as_invalid": invalid,
                },
            ),
            then=store_proposals,
        )

    # --- build ------------------------------------------------------------------
    enter(STAGE_BUILD)
    with writer.factory() as db:
        rows = db.scalars(
            select(Task).where(Task.run_id == writer.run_id).order_by(Task.position)
        ).all()
        tasks = [
            (t.id, t.position, t.slug, TaskSpec.model_validate(t.spec)) for t in rows
        ]
        pending = [t.id for t in rows if t.status in _UNDECIDED]
    all_specs = [spec for _, _, _, spec in tasks]

    stopped = False
    for task_uuid, position, slug, spec in tasks:
        if task_uuid not in pending:
            continue
        if writer.stop_requested():
            stopped = True
            break

        writer.write(
            event=(
                events.TASK_STARTED,
                f"Task {position}: {spec.title}",
                {"position": position, "title": spec.title},
            ),
            then=writer.task(task_uuid, status=TaskStatus.BUILDING, attempts=0),
        )

        def on_attempt(
            number: int,
            problems: list[str],
            task_uuid: uuid.UUID = task_uuid,
            position: int = position,
        ) -> None:
            text = (
                f"Task {position}, attempt {number}: passed every check."
                if not problems
                else f"Task {position}, attempt {number}: " + "; ".join(problems)
            )
            writer.write(
                event=(
                    events.ATTEMPT_FINISHED,
                    text[:2000],
                    {"position": position, "attempt": number, "failures": problems},
                ),
                then=writer.task(task_uuid, attempts=number),
            )

        outcome = pipeline.build_task(
            spec,
            env,
            checkout,
            models.author,
            deps.runner,
            settings,
            workroot / f"task-{position}",
            test_files,
            models.solver,
            on_attempt=on_attempt,
            should_stop=writer.stop_requested,
        )
        if outcome.stopped:
            stopped = True
            break

        outcome.task_id = slug
        outcome.max_similarity = round(
            max((similarity(spec, o) for o in all_specs if o is not spec), default=0.0),
            2,
        )
        package: dict[str, str] | None = None
        reason: str | None = outcome.reason
        if outcome.accepted:
            try:
                package = package_files(
                    outcome,
                    env.model_copy(update={"source": address, "origin": address}),
                    settings,
                    {name: llm.describe() for name, llm in models.agents().items()},
                )
            except PackageError as exc:
                # Fail closed: a task that cannot be packaged is not accepted.
                reason = f"could not be packaged: {exc}"
        accepted = package is not None
        shown_reason = (reason or "no reason given")[:1500]
        writer.write(
            {"models": _usage(models, usage_before)},
            event=(
                events.TASK_ACCEPTED if accepted else events.TASK_REJECTED,
                f"Task {position} accepted after {outcome.attempts} "
                f"attempt{'s' if outcome.attempts != 1 else ''}."
                if accepted
                else f"Task {position} rejected: {shown_reason}",
                {"position": position, "attempts": outcome.attempts},
            ),
            then=writer.decided(
                task_uuid, _task_result(outcome, package, reason), package
            ),
        )

    # --- the end ----------------------------------------------------------------
    with writer.factory() as db:
        counts = dict(
            db.execute(
                select(Task.status, func.count())
                .where(Task.run_id == writer.run_id)
                .group_by(Task.status)
            ).all()
        )
    accepted_n = counts.get(TaskStatus.ACCEPTED, 0)
    rejected_n = counts.get(TaskStatus.REJECTED, 0)
    totals = {"accepted": accepted_n, "rejected": rejected_n}
    usage = {"models": _usage(models, usage_before)}
    if stopped:
        writer.close(
            RunStatus.STOPPED,
            (
                events.RUN_STOPPED,
                f"Stopped: {accepted_n} accepted and {rejected_n} rejected before "
                "the stop. Accepted tasks are kept.",
                totals,
            ),
            **usage,
        )
    else:
        writer.close(
            RunStatus.COMPLETED,
            (
                events.RUN_COMPLETED,
                f"Completed: {accepted_n} accepted, {rejected_n} rejected."
                if tasks
                else "Completed: no usable proposal was kept, so no task was built.",
                totals,
            ),
            **usage,
        )


class _Gone:
    """A saved model the run was asked to use, which is no longer there."""


def _chosen_model(
    db: DbSession, workspace_id: uuid.UUID, model_id: object
) -> StoredModel | _Gone | None:
    """The saved model a run was asked to use for one kind of work: the
    record, `_Gone` if it has been removed since, or None for the server's
    own model.
    """
    if not model_id:
        return None
    try:
        wanted = uuid.UUID(str(model_id))
    except ValueError:
        return _Gone()
    row = db.scalar(
        select(ModelCredential).where(
            ModelCredential.id == wanted,
            # The run's own workspace, whatever the stored id says.
            ModelCredential.workspace_id == workspace_id,
        )
    )
    return stored_model(row) or _Gone()


def _open_chosen(
    choice: StoredModel | _Gone | None, deps: RunDeps, role: str, keys: list[str]
):
    """The settings to build a client from, for a saved model; None for the
    server's own. Raises `EngineError`, which fails the run before it has
    done anything, if the model is gone or cannot be used. A run never falls
    back to another model than the one it was asked to use.
    """
    if choice is None:
        return None
    if isinstance(choice, _Gone):
        raise EngineError(
            "A model this run was asked to use has been removed. Start a new "
            "run and choose another."
        )
    try:
        settings = open_model(
            choice, deps.keyring, role, deps.model_hosts, deps.resolve_host
        )
    except ModelUnusable as exc:
        raise EngineError(str(exc)) from None
    keys.append(settings.api_key)
    return settings


def _repository_id(db: DbSession, run_id: uuid.UUID) -> uuid.UUID:
    return db.scalar(select(Run.repository_id).where(Run.id == run_id))


def time_limit_reached(
    factory: sessionmaker[DbSession],
    run_id: uuid.UUID,
    worker: str,
    limit_s: int,
) -> None:
    """Record that a run was ended for going on too long. What was accepted
    is kept.
    """
    with factory() as db:
        workspace_id = db.scalar(select(Run.workspace_id).where(Run.id == run_id))
    if workspace_id is None:
        return
    message = (
        f"The run went on longer than {limit_s // 3600} hours and was ended. "
        "Tasks already accepted are kept."
    )
    try:
        _Writer(factory, run_id, workspace_id, worker).close(
            RunStatus.FAILED,
            (events.RUN_FAILED, message, None),
            error=message,
            failed_stage=Run.stage,
        )
    except _Lost:
        logger.info("run %s is no longer ours; time limit not recorded", run_id)


def recover_stale(
    db: DbSession,
    stale_after_s: int,
    requeue_after_s: int,
    max_attempts: int,
    send: Callable[[uuid.UUID], None],
    now: datetime | None = None,
) -> tuple[int, int]:
    """Find runs that have lost their worker, or were never picked up, and
    put them right. Returns (sent to the queue again, ended).

    A running run whose heartbeat has stopped goes back to `queued` and is
    sent again, to carry on from what it had stored, until it has been
    started `max_attempts` times; then it is failed, keeping what was
    accepted. A run that was being stopped when its worker died is simply
    stopped. A queued run nobody picked up is sent again: sending twice is
    harmless, because only one worker can claim it.
    """
    now = now or _now()
    stale = db.scalars(
        select(Run)
        .where(
            Run.status.in_(_OURS),
            Run.heartbeat_at < now - timedelta(seconds=stale_after_s),
        )
        .with_for_update(skip_locked=True)
    ).all()
    to_send: list[uuid.UUID] = []
    ended = 0

    def end(run: Run, status: RunStatus, kind: str, message: str) -> None:
        run.status = status
        run.finished_at = now
        db.execute(
            update(Task)
            .where(Task.run_id == run.id, Task.status.in_(_UNDECIDED))
            .values(status=TaskStatus.SKIPPED, finished_at=now)
        )
        events.add_event(db, run, kind, message, None)
        db.flush()
        notifications.run_ended(db, run.id)

    for run in stale:
        if run.status is RunStatus.STOPPING:
            end(
                run,
                RunStatus.STOPPED,
                events.RUN_STOPPED,
                "Stopped. Accepted tasks are kept.",
            )
            ended += 1
        elif run.attempts >= max_attempts:
            run.error = (
                f"The worker carrying out this run stopped, {run.attempts} times. "
                "Tasks already accepted are kept."
            )
            run.failed_stage = run.stage
            end(run, RunStatus.FAILED, events.RUN_FAILED, run.error)
            ended += 1
        else:
            run.status = RunStatus.QUEUED
            run.worker = None
            to_send.append(run.id)

    waiting = db.scalars(
        select(Run.id).where(
            Run.status == RunStatus.QUEUED,
            Run.queued_at < now - timedelta(seconds=requeue_after_s),
        )
    ).all()
    db.commit()
    # Sent after the commit, so a worker finds the row as `queued`.
    send_ids = list(dict.fromkeys([*to_send, *waiting]))
    for run_id in send_ids:
        send(run_id)
    return len(send_ids), ended
