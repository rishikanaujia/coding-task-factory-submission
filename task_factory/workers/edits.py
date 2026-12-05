"""Validating a member's edit of a task (docs/PLATFORM_SLICES.md, P5b).

An edit is held to exactly the standard a generated task is. This job gives
the edited requirement, patch and tests to the engine's `validate_patch`: the
function that validates a candidate in a run and a package under
`task-factory validate`. If every hard check passes, the edit becomes the
task's next revision and the task awaits review. If one fails, the edit
records which and why, and the task is as it was. Nothing here decides
anything: the checks do.

No model is involved. Blind solve, which needs one, is not run again, so it
is absent from the new revision's evidence; a check that was not run is never
recorded as passed.

The functions take what they depend on as arguments, so tests replace the
clone and the runner and need no network or Docker.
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

from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker, undefer

from task_factory.dal import notifications
from task_factory.dal.models import (
    EditStatus,
    Environment,
    Repository,
    RevisionOrigin,
    Run,
    Task,
    TaskEdit,
    TaskRevision,
    Workspace,
)
from task_factory.dal.revisions import add_revision
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError
from task_factory.engine.models import (
    FileContent,
    Implementation,
    RepoEnv,
    TaskOutcome,
    TaskSpec,
)
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.stages.environment import restore_environment
from task_factory.engine.stages.package import package_files
from task_factory.engine.stages.validate import (
    patch_stats,
    run_partial_patch,
    validate_patch,
)
from task_factory.utils import task_package
from task_factory.utils.crypto import Keyring
from task_factory.utils.git_address import (
    AddressRefused,
    CloneFailed,
    GitCredential,
    scrub,
)
from task_factory.utils.task_package import PackageInvalid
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

# The most of an edit's test output kept in the database. The end is what
# explains a failure.
LOG_TAIL_CHARS = 20_000


@dataclass(frozen=True)
class EditDeps:
    """What validating an edit needs from outside this module."""

    clone: Clone
    runner: TestRunner
    work_dir: Path
    heartbeat_s: float = 10.0
    engine_settings: EngineSettings = EngineSettings()
    keyring: Keyring = Keyring()
    # Exceptions that must reach the caller instead of being recorded as a
    # failed edit: the job runner's "time limit reached" signal.
    passthrough: tuple[type[BaseException], ...] = ()


class _Lost(Exception):
    """The edit is no longer this worker's. What was about to be written is
    dropped.
    """


def _now() -> datetime:
    return datetime.now(UTC)


def claim(db: DbSession, edit_id: uuid.UUID, worker: str) -> bool:
    """Take a queued edit, or report that it is not there to take. One
    conditional update, so only one of two workers given the same job
    changes the row (docs/TDD.md, 7.2).
    """
    now = _now()
    result = db.execute(
        update(TaskEdit)
        .where(TaskEdit.id == edit_id, TaskEdit.status == EditStatus.QUEUED)
        .values(
            status=EditStatus.RUNNING,
            worker=worker,
            started_at=now,
            heartbeat_at=now,
            attempts=TaskEdit.attempts + 1,
            checks=None,
            log_tail=None,
            error=None,
        )
    )
    db.commit()
    return result.rowcount == 1


# The states an edit ends in.
_ENDED = (EditStatus.VALID, EditStatus.INVALID, EditStatus.FAILED)


def _write(
    factory: sessionmaker[DbSession],
    edit_id: uuid.UUID,
    worker: str,
    values: dict[str, Any],
    then: Callable[[DbSession], dict[str, Any] | None] | None = None,
) -> None:
    """Change an edit this worker is still running, in one transaction that
    first checks it is still ours. `then` may do more in that transaction
    and return further values for the edit. Raises `_Lost`, writing nothing,
    if the edit is not ours any more.
    """
    with factory() as db:
        ours = (
            TaskEdit.id == edit_id,
            TaskEdit.status == EditStatus.RUNNING,
            TaskEdit.worker == worker,
        )
        # Checked and locked first, so that whatever `then` does is done
        # only for an edit that is still this worker's.
        held = db.scalar(select(TaskEdit.id).where(*ours).with_for_update())
        if held is None:
            db.rollback()
            raise _Lost
        more = then(db) if then is not None else None
        final = {**values, **(more or {})}
        db.execute(update(TaskEdit).where(*ours).values(**final))
        if final.get("status") in _ENDED:
            # In the same transaction as the end itself.
            notifications.edit_ended(db, edit_id)
        db.commit()


def _beat(factory: sessionmaker[DbSession], edit_id: uuid.UUID, worker: str) -> None:
    with factory() as db:
        db.execute(
            update(TaskEdit)
            .where(
                TaskEdit.id == edit_id,
                TaskEdit.status == EditStatus.RUNNING,
                TaskEdit.worker == worker,
            )
            .values(heartbeat_at=_now())
        )
        db.commit()


def _checks(result) -> list[dict[str, Any]]:
    return [check.model_dump(mode="json") for check in result.checks]


def run_edit(
    factory: sessionmaker[DbSession],
    edit_id: uuid.UUID,
    worker: str,
    deps: EditDeps,
) -> None:
    """Validate one edit from start to finish.

    Never raises for an edit that fails: which checks failed, or why it could
    not be validated, is stored, and that is the result.
    """
    with factory() as db:
        if not claim(db, edit_id, worker):
            logger.info("edit %s is not queued; nothing to do", edit_id)
            return
        edit = db.get(TaskEdit, edit_id)
        task = db.get(Task, edit.task_id)
        run = db.get(Run, task.run_id)
        repository = db.get(Repository, task.repository_id)
        environment = db.get(Environment, run.environment_id)
        based_on = db.scalar(
            select(TaskRevision)
            .where(
                TaskRevision.task_id == task.id,
                TaskRevision.number == edit.based_on,
            )
            .options(undefer(TaskRevision.package))
        )
        task_id, workspace_id = task.id, task.workspace_id
        deps = sandbox.limited(
            deps,
            db.scalar(
                select(Workspace.sandbox_limits).where(Workspace.id == workspace_id)
            ),
        )
        spec, slug = dict(task.spec), task.slug
        instruction, patch = edit.instruction, edit.patch
        tests = dict(edit.tests)
        author, number = edit.created_by, edit.based_on
        asked = dict(run.settings)
        address = repository.address
        stored = stored_credential(repository.credential)
        engine_env = environment.engine_env
        base_package = based_on.package if based_on is not None else None

    workroot = deps.work_dir / f"edit-{edit_id}"
    # A worker that was killed never reached its clean-up, so the folder of
    # an earlier start may still be here, and a clone into it would be
    # refused. Nothing in it is needed.
    shutil.rmtree(workroot, ignore_errors=True)
    opened: list[GitCredential | None] = [None]

    def text_of(exc: BaseException) -> str:
        return scrub(str(exc).strip() or type(exc).__name__, opened[0])

    def fail(message: str) -> None:
        try:
            _write(
                factory,
                edit_id,
                worker,
                {"status": EditStatus.FAILED, "error": message, "finished_at": _now()},
            )
        except _Lost:
            logger.info("edit %s is no longer ours; failure dropped", edit_id)

    try:
        with Heartbeat(lambda: _beat(factory, edit_id, worker), deps.heartbeat_s):
            if not engine_env or base_package is None:
                raise EngineError(
                    "The task's environment or the revision that was edited is "
                    "no longer stored, so the edit cannot be validated."
                )
            # The planted defect of a bug-fix task is not editable: it comes
            # from the revision that was edited.
            setup_patch = task_package.read(base_package).setup_patch
            env = RepoEnv.model_validate(engine_env)
            settings = replace(
                deps.engine_settings,
                install_cmd=env.install_cmd,
                test_cmd=env.test_cmd,
                python_version=env.python_version,
                # As many test runs as the run that made the task.
                validation_runs=asked.get(
                    "validation_runs", deps.engine_settings.validation_runs
                ),
                partial_patch=bool(asked.get("partial_patch", True)),
                # Needs a model, and an edit uses none.
                blind_solve=False,
            )

            source = workroot / folder_name(address)
            opened[0] = open_credential(stored, address, deps.keyring)
            deps.clone(address, source, opened[0])
            if stored is not None:
                mark_used(factory, stored.id)
            checkout = restore_environment(
                str(source), env, deps.runner, workroot / "work"
            )

            result = validate_patch(
                instruction,
                patch,
                tests,
                env,
                checkout,
                deps.runner,
                settings,
                workroot / "validate",
                setup_patch,
            )
            if result.accepted and settings.partial_patch:
                # Advisory, and run after the decision: it cannot change it.
                result.checks.append(
                    run_partial_patch(
                        tests,
                        result,
                        env,
                        checkout,
                        deps.runner,
                        settings,
                        workroot / "partial",
                    )
                )

        if not result.accepted:
            _write(
                factory,
                edit_id,
                worker,
                {
                    "status": EditStatus.INVALID,
                    "checks": _checks(result),
                    "log_tail": result.log_tail[-LOG_TAIL_CHARS:] or None,
                    "finished_at": _now(),
                },
            )
            return

        files_changed, lines_changed = patch_stats(result.patch)
        outcome = TaskOutcome(
            spec=TaskSpec.model_validate(spec),
            task_id=slug,
            accepted=True,
            attempts=1,
            implementation=Implementation(
                instruction=instruction,
                edits=[],
                new_files=[],
                test_files=[
                    FileContent(path=path, content=content)
                    for path, content in sorted(tests.items())
                ],
            ),
            validation=result,
            files_changed=files_changed,
            lines_changed=lines_changed,
        )
        # No model wrote this revision, and no person is named in a package:
        # it holds nothing private. It says it was edited, and from what.
        package = package_files(
            outcome,
            env.model_copy(update={"source": address, "origin": address}),
            settings,
            {},
            provenance={"origin": "edit", "based_on": number},
        )

        def become_a_revision(db: DbSession) -> dict[str, Any]:
            # The task is locked, and must still be at the revision that was
            # edited: an edit of something else is not what was validated.
            current = db.scalar(
                select(Task.current_revision)
                .where(Task.id == task_id)
                .with_for_update()
            )
            if current != number:
                return {
                    "status": EditStatus.FAILED,
                    "error": "The task changed while the edit was being "
                    "validated, so the edit was not applied. Edit it again.",
                }
            revision = add_revision(
                db, task_id, workspace_id, package, RevisionOrigin.EDIT, author
            )
            db.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(files_changed=files_changed, lines_changed=lines_changed)
            )
            return {"status": EditStatus.VALID, "revision": revision.number}

        _write(
            factory,
            edit_id,
            worker,
            {"checks": _checks(result), "finished_at": _now()},
            then=become_a_revision,
        )
    except deps.passthrough:
        raise
    except _Lost:
        logger.info("edit %s is no longer ours; stopping work on it", edit_id)
    except (EngineError, AddressRefused, CloneFailed, PackageInvalid) as exc:
        logger.info("edit %s could not be validated: %s", edit_id, text_of(exc))
        fail(text_of(exc).splitlines()[0])
    except Exception as exc:
        logger.error(
            "edit %s failed unexpectedly\n%s",
            edit_id,
            scrub("".join(traceback.format_exception(exc)), opened[0]),
        )
        # An unexpected error's text may hold internals, so it is logged
        # above and replaced here.
        fail("The edit could not be validated because of an unexpected error.")
    finally:
        shutil.rmtree(workroot, ignore_errors=True)


def time_limit_reached(
    factory: sessionmaker[DbSession],
    edit_id: uuid.UUID,
    worker: str,
    limit_s: int,
) -> None:
    """Record that validating an edit was stopped for taking too long."""
    try:
        _write(
            factory,
            edit_id,
            worker,
            {
                "status": EditStatus.FAILED,
                "finished_at": _now(),
                "error": f"Validating the edit took longer than {limit_s // 60} "
                "minutes and was stopped.",
            },
        )
    except _Lost:
        logger.info("edit %s is no longer ours; time limit not recorded", edit_id)


def recover_stale(
    db: DbSession,
    stale_after_s: int,
    requeue_after_s: int,
    max_attempts: int,
    send: Callable[[uuid.UUID], None],
    now: datetime | None = None,
) -> tuple[int, int]:
    """Find edits that have lost their worker, or were never picked up, and
    put them right. Returns (sent to the queue again, given up on). As for
    checks: a stale one is queued again until it has been started
    `max_attempts` times, then failed.
    """
    now = now or _now()
    stale = db.scalars(
        select(TaskEdit)
        .where(
            TaskEdit.status == EditStatus.RUNNING,
            TaskEdit.heartbeat_at < now - timedelta(seconds=stale_after_s),
        )
        .with_for_update(skip_locked=True)
    ).all()
    to_send: list[uuid.UUID] = []
    failed = 0
    for edit in stale:
        if edit.attempts >= max_attempts:
            edit.status = EditStatus.FAILED
            edit.finished_at = now
            edit.error = (
                "The worker validating this edit stopped, "
                f"{edit.attempts} times. Submit the edit again."
            )
            db.flush()
            notifications.edit_ended(db, edit.id)
            failed += 1
        else:
            edit.status = EditStatus.QUEUED
            edit.worker = None
            to_send.append(edit.id)

    waiting = db.scalars(
        select(TaskEdit.id).where(
            TaskEdit.status == EditStatus.QUEUED,
            TaskEdit.queued_at < now - timedelta(seconds=requeue_after_s),
        )
    ).all()
    db.commit()
    send_ids = list(dict.fromkeys([*to_send, *waiting]))
    for edit_id in send_ids:
        send(edit_id)
    return len(send_ids), failed
