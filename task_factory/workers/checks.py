"""The environment check as a background job (docs/PLATFORM_SLICES.md, P2).

This is engine stage 1 run for a repository record: clone the repository,
detect how to install it, build its test environment, and run its tests to
find the ones that pass reliably. The engine does the work and decides
nothing here changes that; this module moves the result into the database and
makes sure a check is run once, shows its progress, and is never left
"running" for ever.

The functions take what they depend on (the clone, the engine call, the
runner) as arguments, so tests replace them and need no network or Docker.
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

from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Repository,
    Workspace,
)
from task_factory.engine import gitutil
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError
from task_factory.engine.models import RepoEnv
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.stages.environment import STEP_CLONE
from task_factory.utils import generation_defaults
from task_factory.utils.crypto import Keyring
from task_factory.utils.git_address import (
    AddressRefused,
    CloneFailed,
    GitCredential,
    scrub,
)
from task_factory.workers import sandbox
from task_factory.workers.cloning import (
    Clone,
    folder_name,
    mark_used,
    open_credential,
    stored_credential,
)
from task_factory.workers.heartbeat import Heartbeat

logger = logging.getLogger(__name__)

# The most of a failure's output kept in the database. The end is what
# explains a failure; the full log goes to object storage in a later slice.
LOG_TAIL_CHARS = 20_000

Prepare = Callable[..., RepoEnv]


@dataclass(frozen=True)
class CheckDeps:
    """What a check needs from outside this module."""

    clone: Clone
    prepare: Prepare
    runner: TestRunner
    work_dir: Path
    heartbeat_s: float = 10.0
    engine_settings: EngineSettings = EngineSettings()
    # The keys that decrypt stored credentials. Empty means a repository with
    # a credential cannot be cloned, and its check fails saying so.
    keyring: Keyring = Keyring()
    # Exceptions that must reach the caller instead of being recorded as a
    # failed check: the job runner's "time limit reached" signal.
    passthrough: tuple[type[BaseException], ...] = ()


def _now() -> datetime:
    return datetime.now(UTC)


def claim(db: DbSession, environment_id: uuid.UUID, worker: str) -> bool:
    """Take a queued check, or report that it is not there to take.

    One conditional update: if two workers receive the same job, only one
    changes the row (docs/TDD.md, 7.2). Also false when the check was deleted
    or has already been run.
    """
    now = _now()
    result = db.execute(
        update(Environment)
        .where(
            Environment.id == environment_id,
            Environment.status == CheckStatus.QUEUED,
        )
        .values(
            status=CheckStatus.RUNNING,
            worker=worker,
            started_at=now,
            heartbeat_at=now,
            attempts=Environment.attempts + 1,
            step=STEP_CLONE,
            failed_step=None,
            error=None,
            log_tail=None,
        )
    )
    db.commit()
    return result.rowcount == 1


def _update_running(
    factory: sessionmaker[DbSession],
    environment_id: uuid.UUID,
    worker: str,
    **values: object,
) -> bool:
    """Change a check this worker is still running. False if it is no longer
    ours: deleted, or taken back after a missed heartbeat. Every write goes
    through here, so a worker that lost its check cannot overwrite the result
    of the one that has it now.
    """
    with factory() as db:
        result = db.execute(
            update(Environment)
            .where(
                Environment.id == environment_id,
                Environment.status == CheckStatus.RUNNING,
                Environment.worker == worker,
            )
            .values(**values)
        )
        db.commit()
        return result.rowcount == 1


def _resolve(source: Path, ref: str | None) -> str | None:
    """The commit `ref` names in a fresh clone, or None for the default branch.

    A branch other than the default exists in a clone only as `origin/<name>`,
    so that form is tried too. Raises `GitError` if neither names a commit.
    """
    if ref is None:
        return None
    try:
        return gitutil.resolve_commit(source, ref)
    except EngineError:
        return gitutil.resolve_commit(source, f"origin/{ref}")


def _failure_text(text: str) -> tuple[str, str]:
    """(one line saying what failed, the end of the detail)."""
    first = text.splitlines()[0]
    return first, text[-LOG_TAIL_CHARS:]


def run_check(
    factory: sessionmaker[DbSession],
    environment_id: uuid.UUID,
    worker: str,
    deps: CheckDeps,
) -> None:
    """Run one environment check from start to finish.

    Never raises for a check that fails: the failure, the step it happened in
    and the end of the output are stored, and that is the result.
    """
    with factory() as db:
        if not claim(db, environment_id, worker):
            logger.info("check %s is not queued; nothing to do", environment_id)
            return
        check = db.get(Environment, environment_id)
        repository = db.get(Repository, check.repository_id)
        address, ref = repository.address, repository.ref
        stored = stored_credential(repository.credential)
        workspace = db.get(Workspace, repository.workspace_id)
        try:
            baseline_runs = generation_defaults.read(workspace.generation_defaults)[
                "baseline_runs"
            ]
        except generation_defaults.DefaultsInvalid:
            # Fail closed, below: not some other number in its place.
            baseline_runs = None
        # The workspace's limits, on the engine's settings and the runner.
        deps = sandbox.limited(deps, workspace.sandbox_limits)
        settings = replace(
            deps.engine_settings,
            **({"baseline_runs": baseline_runs} if baseline_runs else {}),
            install_cmd=check.requested_install_cmd,
            **(
                {"test_cmd": check.requested_test_cmd}
                if check.requested_test_cmd
                else {}
            ),
            **(
                {"python_version": check.requested_python_version}
                if check.requested_python_version
                else {}
            ),
        )
        # A check is where a container is first built: a Python version the
        # workspace does not allow is refused here, before any build.
        deps = sandbox.limited(
            deps, workspace.sandbox_limits, python_version=settings.python_version
        )

    workroot = deps.work_dir / f"check-{environment_id}"
    # A worker that was killed never reached its clean-up, so the folder of an
    # earlier start may still be here, and a clone into it would be refused.
    # Found by killing a worker during a real run. Nothing in it is needed:
    # what a job has finished is in the database.
    shutil.rmtree(workroot, ignore_errors=True)
    current = [STEP_CLONE]
    # The decrypted credential, once there is one, so that its secret can be
    # taken out of anything that is about to be stored or logged.
    opened: list[GitCredential | None] = [None]

    def text_of(exc: BaseException) -> str:
        return scrub(str(exc).strip() or type(exc).__name__, opened[0])

    def on_step(step: str) -> None:
        if step != current[0]:
            current[0] = step
            _update_running(
                factory, environment_id, worker, step=step, heartbeat_at=_now()
            )

    def finish(**values: object) -> None:
        if not _update_running(
            factory, environment_id, worker, finished_at=_now(), **values
        ):
            logger.info("check %s is no longer ours; result dropped", environment_id)

    def fail(exc: BaseException, shown: bool) -> None:
        error, tail = _failure_text(text_of(exc))
        finish(
            status=CheckStatus.FAILED,
            failed_step=current[0],
            # An unexpected error's text may hold internals, so it is logged
            # and replaced; an expected one was written to be shown.
            error=error if shown else "The check failed unexpectedly.",
            log_tail=tail if shown else None,
        )

    try:

        def beat() -> None:
            _update_running(factory, environment_id, worker, heartbeat_at=_now())

        with Heartbeat(beat, deps.heartbeat_s):
            if baseline_runs is None:
                raise EngineError(
                    "This workspace's generation defaults can no longer be "
                    "read. An owner must save them again in Settings, then "
                    "check the repository again."
                )
            source = workroot / folder_name(address)
            opened[0] = open_credential(stored, address, deps.keyring)
            deps.clone(address, source, opened[0])
            if stored is not None:
                mark_used(factory, stored.id)
            commit = _resolve(source, ref)
            env = deps.prepare(
                str(source), commit, settings, deps.runner, workroot / "work", on_step
            )
    except deps.passthrough:
        raise
    except (EngineError, AddressRefused, CloneFailed) as exc:
        logger.info(
            "check %s failed in %s: %s", environment_id, current[0], text_of(exc)
        )
        fail(exc, shown=True)
    except Exception as exc:
        # The traceback is logged with the credential's secret taken out, in
        # case the failing code had it in a message.
        logger.error(
            "check %s failed unexpectedly\n%s",
            environment_id,
            scrub("".join(traceback.format_exception(exc)), opened[0]),
        )
        fail(exc, shown=False)
    else:
        # The engine recorded the local folder it was given as the source;
        # what belongs in the record is the address it came from.
        env = env.model_copy(update={"source": address, "origin": address})
        baseline = env.baseline
        finish(
            status=CheckStatus.READY,
            commit=env.commit,
            install_cmd=env.install_cmd,
            test_cmd=env.test_cmd,
            python_version=env.python_version,
            image=env.image,
            passing_count=len(baseline.stable_passing),
            failing_count=len(baseline.failing),
            flaky_count=len(baseline.flaky),
            failing_tests=baseline.failing,
            flaky_tests=baseline.flaky,
            engine_env=env.model_dump(mode="json"),
        )
    finally:
        shutil.rmtree(workroot, ignore_errors=True)


def time_limit_reached(
    factory: sessionmaker[DbSession],
    environment_id: uuid.UUID,
    worker: str,
    limit_s: int,
) -> None:
    """Record that a check was stopped for running too long."""
    _update_running(
        factory,
        environment_id,
        worker,
        status=CheckStatus.FAILED,
        finished_at=_now(),
        failed_step=Environment.step,
        error=f"The check took longer than {limit_s // 60} minutes and was stopped.",
    )


def recover_stale(
    db: DbSession,
    stale_after_s: int,
    requeue_after_s: int,
    max_attempts: int,
    send: Callable[[uuid.UUID], None],
    now: datetime | None = None,
) -> tuple[int, int]:
    """Find checks that have lost their worker, or were never picked up, and
    put them right. Returns (sent to the queue again, given up on).

    A running check whose heartbeat has stopped goes back to `queued` and is
    sent again, until it has been started `max_attempts` times; then it is
    marked failed. A queued check nobody picked up is sent again: sending
    twice is harmless, because only one worker can claim it.
    """
    now = now or _now()
    stale = db.scalars(
        select(Environment)
        .where(
            Environment.status == CheckStatus.RUNNING,
            Environment.heartbeat_at < now - timedelta(seconds=stale_after_s),
        )
        .with_for_update(skip_locked=True)
    ).all()
    to_send: list[uuid.UUID] = []
    failed = 0
    for check in stale:
        if check.attempts >= max_attempts:
            check.status = CheckStatus.FAILED
            check.failed_step = check.step
            check.finished_at = now
            check.error = (
                "The worker running this check stopped, "
                f"{check.attempts} times. Run the check again."
            )
            failed += 1
        else:
            check.status = CheckStatus.QUEUED
            check.worker = None
            check.queued_at = now
            to_send.append(check.id)

    waiting = db.scalars(
        select(Environment.id).where(
            Environment.status == CheckStatus.QUEUED,
            Environment.queued_at < now - timedelta(seconds=requeue_after_s),
        )
    ).all()
    db.commit()
    # Sent after the commit, so a worker finds the row as `queued`.
    for check_id in [*to_send, *waiting]:
        send(check_id)
    return len(to_send) + len(waiting), failed
