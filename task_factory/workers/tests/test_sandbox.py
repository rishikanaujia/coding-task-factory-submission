"""Tests for putting a workspace's sandbox limits on a job
(docs/PLATFORM_SLICES.md, P16).
"""

# Fixtures of the other jobs' tests are imported and then asked for by name.
# ruff: noqa: F811
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import update

from task_factory.dal.models import (
    CheckStatus,
    EditStatus,
    Evaluation,
    Run,
    RunStatus,
    TaskEdit,
    Workspace,
)
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import RunnerError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.runner import DockerRunner, LocalRunner
from task_factory.utils import sandbox_limits
from task_factory.workers import checks, runs, sandbox
from task_factory.workers.edits import run_edit
from task_factory.workers.evaluations import run_evaluation
from task_factory.workers.runs import Models
from task_factory.workers.tests.test_checks import _deps as _check_deps
from task_factory.workers.tests.test_checks import _reload
from task_factory.workers.tests.test_edits import _deps as _edit_deps
from task_factory.workers.tests.test_edits import _edit, accepted, editor  # noqa: F401
from task_factory.workers.tests.test_evaluations import (  # noqa: F401
    _answers,
    _evaluation,
    _results,
    frozen,
)
from task_factory.workers.tests.test_evaluations import _deps as _evaluation_deps
from task_factory.workers.tests.test_runs import (
    DISCOUNT,
    DISCOUNT_ANSWER,
    WORKER,
    _designer,
)
from task_factory.workers.tests.test_runs import _deps as _run_deps

NO_ENV: dict[str, str] = {}


@dataclass(frozen=True)
class _Deps:
    runner: object
    engine_settings: EngineSettings = EngineSettings()


def _limits(**changes) -> dict:
    return {**sandbox_limits.RECOMMENDED, **changes}


# --- the limits on a job -----------------------------------------------------------


def test_a_jobs_containers_get_the_workspaces_time_memory_and_cores():
    """The engine's settings carry the time limit; the container runner is
    a new one, for this job, with the workspace's memory and cores.
    """
    shared = DockerRunner()
    deps = _Deps(runner=shared)

    limited = sandbox.limited(
        deps, _limits(time_limit_minutes=30, memory_gb=8, cpus=4), env=NO_ENV
    )

    assert limited.engine_settings.test_timeout_s == 30 * 60
    assert (limited.runner.memory, limited.runner.cpus) == ("8g", 4.0)
    assert limited.engine_settings.container_memory == "8g"
    # The runner the worker shares between jobs is not changed.
    assert limited.runner is not shared
    assert (shared.memory, shared.cpus) == ("4g", 2.0)


def test_a_workspace_with_no_limits_of_its_own_runs_under_the_recommended_ones():
    """Which are the engine's own."""
    limited = sandbox.limited(_Deps(runner=DockerRunner()), None, env=NO_ENV)

    assert limited.engine_settings == EngineSettings()
    assert (limited.runner.memory, limited.runner.cpus) == ("4g", 2.0)


def test_the_servers_ceiling_holds_limits_saved_before_it_was_lowered():
    """Whoever runs the server lowered the ceilings after the workspace
    saved more. The job runs under the ceiling.
    """
    limited = sandbox.limited(
        _Deps(runner=DockerRunner()),
        _limits(memory_gb=16, cpus=8, time_limit_minutes=60),
        env={"SANDBOX_MAX_MEMORY_GB": "2", "SANDBOX_MAX_CPUS": "1"},
    )

    assert (limited.runner.memory, limited.runner.cpus) == ("2g", 1.0)
    assert limited.engine_settings.test_timeout_s == 3600


@pytest.mark.parametrize("stored", ["nonsense", {"memory_gb": 4}, _limits(cpus=99)])
def test_limits_that_cannot_be_read_stop_every_build_and_every_test_run(stored):
    """Fail closed: nothing runs under limits nobody chose. The job is
    given a runner that refuses, saying why, so the refusal takes the path
    every job already has for an environment that cannot be built.
    """
    limited = sandbox.limited(_Deps(runner=DockerRunner()), stored, env=NO_ENV)

    with pytest.raises(RunnerError, match="sandbox limits can no longer be read"):
        limited.runner.prepare(Path("."), "pip install -e .", "3.12", "tag")
    with pytest.raises(RunnerError, match="An owner must save them again"):
        limited.runner.run_tests(Path("."), "image", "pytest")


def test_a_python_version_the_workspace_does_not_allow_is_refused_before_a_build():
    """Asked by an environment check, where a container is first built. An
    allowed version is not refused.
    """
    stored = _limits(python_versions=["3.12", "3.13"])
    deps = _Deps(runner=LocalRunner())

    refused = sandbox.limited(deps, stored, python_version="3.9", env=NO_ENV)
    allowed = sandbox.limited(deps, stored, python_version="3.13", env=NO_ENV)

    with pytest.raises(RunnerError) as raised:
        refused.runner.prepare(Path("."), "x", "3.9", "tag")
    assert str(raised.value).startswith(
        "Python 3.9 is not one of the versions this workspace allows (3.12, 3.13)."
    )
    assert allowed.runner is deps.runner


def test_the_local_runner_has_no_container_to_limit_and_keeps_the_time_limit():
    """Used by tests of the worker: the time limit still applies."""
    runner = LocalRunner()

    limited = sandbox.limited(
        _Deps(runner=runner), _limits(time_limit_minutes=5), env=NO_ENV
    )

    assert limited.runner is runner
    assert limited.engine_settings.test_timeout_s == 300


# --- in the jobs -------------------------------------------------------------------


def _engine_like(result):
    """An engine stand-in that builds through the runner it is given, as the
    engine does, and records the settings it was given.
    """

    def prepare(source, ref, settings, runner, workroot, on_step):
        prepare.settings = settings
        on_step("clone")
        on_step("detect")
        on_step("build")
        runner.prepare(Path(source), "pip install -e .", settings.python_version, "t")
        on_step("baseline")
        return result

    prepare.settings = None
    return prepare


def _workspace_limits(db, check, stored) -> None:
    db.execute(
        update(Workspace)
        .where(Workspace.id == check.workspace_id)
        .values(sandbox_limits=stored)
    )
    db.commit()


def test_a_check_runs_under_the_workspaces_limits(
    session_factory, db, queued, tmp_path
):
    """The engine is given the workspace's time limit."""
    from task_factory.workers.tests.test_checks import _env

    _workspace_limits(db, queued, _limits(time_limit_minutes=45))
    prepare = _engine_like(_env())

    checks.run_check(session_factory, queued.id, WORKER, _check_deps(tmp_path, prepare))

    assert _reload(db, queued).status is CheckStatus.READY
    assert prepare.settings.test_timeout_s == 45 * 60


def test_a_check_on_a_python_version_that_is_not_allowed_fails_saying_which_are(
    session_factory, db, queued, tmp_path
):
    """STG-08. The check fails at the build, before anything is built, with
    the versions the workspace allows.
    """
    from task_factory.workers.tests.test_checks import _env

    _workspace_limits(db, queued, _limits(python_versions=["3.13"]))

    checks.run_check(
        session_factory, queued.id, WORKER, _check_deps(tmp_path, _engine_like(_env()))
    )

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert check.failed_step == "build"
    assert "Python 3.12 is not one of the versions this workspace allows (3.13)" in (
        check.error
    )


def test_a_check_with_limits_that_cannot_be_read_fails_and_builds_nothing(
    session_factory, db, queued, tmp_path
):
    """Not the recommended limits in their place."""
    from task_factory.workers.tests.test_checks import _env

    _workspace_limits(db, queued, {"memory_gb": "a lot"})

    checks.run_check(
        session_factory, queued.id, WORKER, _check_deps(tmp_path, _engine_like(_env()))
    )

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert "sandbox limits can no longer be read" in check.error


class _Timed(LocalRunner):
    """Records the time limit each test run was given."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def run_tests(self, workdir, image, test_cmd, paths=(), timeout_s=900):
        self.limits.append(timeout_s)
        return super().run_tests(workdir, image, test_cmd, paths, timeout_s)


def test_a_run_uses_the_limits_it_recorded_when_it_was_started(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The workspace changed its limits after the run was started. Every
    test run of the run is given the limit the run recorded.
    """
    db.execute(
        update(Run)
        .where(Run.id == ready_run.id)
        .values(
            settings={**ready_run.settings, "sandbox": _limits(time_limit_minutes=7)}
        )
    )
    _workspace_limits(db, ready_run, _limits(time_limit_minutes=55))
    runner = _Timed()
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(tmp_path, shop_repo, models, runner=runner),
    )

    db.expire_all()
    assert db.get(Run, ready_run.id).status is RunStatus.COMPLETED
    assert runner.limits and set(runner.limits) == {7 * 60}


def test_a_run_whose_limits_cannot_be_read_fails_before_it_asks_a_model(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The environment cannot be restored, so the run fails in preparing,
    and the designer is never asked.
    """
    _workspace_limits(db, ready_run, "unreadable")
    designer = _designer(DISCOUNT)
    models = Models(designer, FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _run_deps(tmp_path, shop_repo, models)
    )

    db.expire_all()
    run = db.get(Run, ready_run.id)
    assert run.status is RunStatus.FAILED
    assert "sandbox limits can no longer be read" in run.error
    assert designer.requests == []


def test_an_edit_is_validated_under_the_workspaces_limits(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """Every test run of the validation is given the workspace's time
    limit, as it is when the edit is validated.
    """
    _workspace_limits(db, accepted, _limits(time_limit_minutes=9))
    runner = _Timed()
    edit = _edit(db, accepted, editor, instruction="Add `apply_discount`. Reworded.\n")

    run_edit(
        session_factory, edit.id, WORKER, _edit_deps(tmp_path, shop_repo, runner=runner)
    )

    db.expire_all()
    assert db.get(TaskEdit, edit.id).status is EditStatus.VALID
    assert runner.limits and set(runner.limits) == {9 * 60}


def test_an_edit_is_not_validated_under_limits_that_cannot_be_read(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """It does not become a revision, and says why."""
    _workspace_limits(db, accepted, ["not", "limits"])
    edit = _edit(db, accepted, editor, instruction="Add `apply_discount`. Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _edit_deps(tmp_path, shop_repo))

    db.expire_all()
    edit = db.get(TaskEdit, edit.id)
    assert edit.status is not EditStatus.VALID and edit.revision is None
    assert "sandbox limits can no longer be read" in edit.error
    assert db.get(type(accepted), accepted.id).current_revision == 1


def test_an_evaluation_uses_the_limits_it_recorded_when_it_was_started(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """The workspace changed its limits afterwards. Every test run of the
    evaluation is given the limit the evaluation recorded.
    """
    evaluation = _evaluation(db, frozen)
    db.execute(
        update(Evaluation)
        .where(Evaluation.id == evaluation.id)
        .values(
            settings={**evaluation.settings, "sandbox": _limits(time_limit_minutes=11)}
        )
    )
    _workspace_limits(db, evaluation, _limits(time_limit_minutes=44))
    runner = _Timed()

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _evaluation_deps(tmp_path, shop_repo, [FakeLLM(_answers())], runner=runner),
    )

    (result,) = _results(db, evaluation)
    assert result.outcome == "solved"
    assert runner.limits and set(runner.limits) == {11 * 60}


def test_an_evaluation_under_limits_that_cannot_be_read_solves_nothing(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Anything that cannot be judged is not solved: no attempt is judged
    under limits nobody chose.
    """
    evaluation = _evaluation(db, frozen)
    _workspace_limits(db, evaluation, {"cpus": "all of them"})

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _evaluation_deps(tmp_path, shop_repo, [FakeLLM(_answers())]),
    )

    db.expire_all()
    results = _results(db, evaluation)
    assert all(result.outcome != "solved" for result in results)
    said = " ".join(
        [db.get(Evaluation, evaluation.id).error or ""]
        + [result.detail or "" for result in results]
    )
    assert "sandbox limits can no longer be read" in said
