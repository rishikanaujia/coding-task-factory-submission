"""Tests for the environment check job.

The engine is replaced by a scripted stand-in for most cases, so each kind of
outcome can be produced on demand. One test runs the real engine with the
local runner on a small repository, so the two are known to fit together.
"""

from __future__ import annotations

import subprocess
import threading
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Repository,
    SourceCredential,
    Workspace,
)
from task_factory.engine.errors import GitError, RunnerError
from task_factory.engine.models import Baseline, RepoEnv
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.utils.crypto import Keyring, credential_context, generate_key
from task_factory.utils.git_address import AddressRefused, CloneFailed
from task_factory.workers import checks
from task_factory.workers.checks import CheckDeps, claim, recover_stale, run_check
from task_factory.workers.settings import WorkerSettings, WorkerSettingsError
from task_factory.workers.tests.conftest import ADDRESS

WORKER = "worker-1"


def _env(**changes) -> RepoEnv:
    values = {
        "name": "shop",
        "source": "/tmp/somewhere/shop",
        "commit": "a" * 40,
        "runner": "local",
        "image": "task-factory/shop:aaaa",
        "python_version": "3.12",
        "install_cmd": "pip install -e .",
        "test_cmd": "python -m pytest",
        "baseline": Baseline(
            runs=2,
            command="python -m pytest",
            stable_passing=["t::one", "t::two", "t::three"],
            failing=["t::broken"],
            flaky=["t::sometimes"],
        ),
    }
    return RepoEnv(**{**values, **changes})


def _no_clone(address: str, dest: Path, credential=None) -> None:
    dest.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(dest)], check=True)


def _deps(tmp_path: Path, prepare, clone=_no_clone) -> CheckDeps:
    # A heartbeat interval longer than any test: the shared test connection
    # must not be used from the heartbeat thread.
    return CheckDeps(
        clone=clone,
        prepare=prepare,
        runner=LocalRunner(),
        work_dir=tmp_path / "sandbox",
        heartbeat_s=3600,
    )


def _steps_then(result, steps=("clone", "detect", "build", "baseline")):
    """An engine stand-in that reports `steps`, then returns or raises."""

    def prepare(source, ref, settings, runner, workroot, on_step):
        prepare.calls.append({"source": source, "ref": ref, "settings": settings})
        for step in steps:
            on_step(step)
        if isinstance(result, BaseException):
            raise result
        return result

    prepare.calls = []
    return prepare


def _reload(db: DbSession, check: Environment) -> Environment:
    db.expire_all()
    return db.get(Environment, check.id)


# --- a check that succeeds -----------------------------------------------------


def test_a_successful_check_stores_what_the_engine_found(
    session_factory, db, queued, tmp_path
):
    """Commands, commit, image and the three counts; the names of the tests
    set aside; and the engine's full record for later runs.
    """
    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, _steps_then(_env())))

    check = _reload(db, queued)
    assert check.status is CheckStatus.READY
    assert check.step == "baseline"
    assert check.commit == "a" * 40
    assert check.install_cmd == "pip install -e ."
    assert check.test_cmd == "python -m pytest"
    assert check.python_version == "3.12"
    assert (check.passing_count, check.failing_count, check.flaky_count) == (3, 1, 1)
    assert check.failing_tests == ["t::broken"]
    assert check.flaky_tests == ["t::sometimes"]
    assert check.attempts == 1
    assert check.started_at and check.finished_at
    assert check.error is None and check.failed_step is None


def test_the_stored_engine_record_holds_the_address_not_a_local_path(
    session_factory, db, queued, tmp_path
):
    """The engine was given a folder on the worker. What is kept, and later
    written into task packages, is where the code came from.
    """
    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, _steps_then(_env())))

    record = _reload(db, queued).engine_env
    assert record["source"] == ADDRESS
    assert record["origin"] == ADDRESS
    assert "/tmp/somewhere" not in str(record)
    assert record["baseline"]["stable_passing"] == ["t::one", "t::two", "t::three"]
    assert RepoEnv.model_validate(record).commit == "a" * 40


def test_the_commands_the_user_gave_are_passed_to_the_engine(
    session_factory, db, queued, tmp_path
):
    """REP-04: a given install command, test command and Python version are
    used instead of detection and the defaults. Nothing given: detection.
    """
    queued.requested_install_cmd = "pip install -e '.[test]'"
    queued.requested_test_cmd = "python -m pytest tests"
    queued.requested_python_version = "3.11"
    db.commit()
    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    settings = prepare.calls[0]["settings"]
    assert settings.install_cmd == "pip install -e '.[test]'"
    assert settings.test_cmd == "python -m pytest tests"
    assert settings.python_version == "3.11"


def test_with_nothing_given_the_engine_detects(session_factory, queued, tmp_path):
    """No install command means "detect it"; the others keep their defaults."""
    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    settings = prepare.calls[0]["settings"]
    assert settings.install_cmd is None
    assert settings.test_cmd == "python -m pytest"
    assert settings.python_version == "3.12"


def test_each_step_is_written_as_it_starts(session_factory, db, queued, tmp_path):
    """REP-02: the page shows the step in progress, so each one must reach
    the database when it starts, not when the check ends.
    """
    seen: list[str] = []

    def prepare(source, ref, settings, runner, workroot, on_step):
        for step in ("clone", "detect", "build", "baseline"):
            on_step(step)
            seen.append(_reload(db, queued).step)
        return _env()

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    assert seen == ["clone", "detect", "build", "baseline"]


def test_the_working_copies_are_removed_afterwards(session_factory, queued, tmp_path):
    """Whether it passes or fails, nothing is left in the sandbox folder."""
    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, _steps_then(_env())))

    assert list((tmp_path / "sandbox").iterdir()) == []


# --- a check that fails ----------------------------------------------------------


def test_a_build_failure_names_the_step_and_keeps_the_output(
    session_factory, db, queued, tmp_path
):
    """REP-05: the engine stopped in the build step. The page needs the step,
    one line saying what happened, and the end of the output.
    """
    error = RunnerError(
        "The test environment could not be built.\n"
        "Install command: pip install -e .\n"
        "End of the build output:\nERROR: No matching distribution found for nope"
    )
    prepare = _steps_then(error, steps=("clone", "detect", "build"))

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert check.failed_step == "build"
    assert check.error == "The test environment could not be built."
    assert "No matching distribution found for nope" in check.log_tail
    assert check.finished_at is not None
    assert check.passing_count is None and check.engine_env is None


def test_no_reliably_passing_test_fails_in_the_baseline_step(
    session_factory, db, queued, tmp_path
):
    """ENG-06 through the platform: the tests ran but none passed reliably."""
    prepare = _steps_then(RunnerError("no reliably passing test\noutput..."))

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "baseline")


@pytest.mark.parametrize(
    "error",
    [
        CloneFailed("The repository could not be cloned. Git said: not found"),
        AddressRefused("The host x is not on the public internet."),
    ],
)
def test_a_repository_that_cannot_be_cloned_fails_in_the_clone_step(
    session_factory, db, queued, tmp_path, error
):
    """The address is checked again when cloning, and a refusal or a failed
    clone is a failed check with the reason, not a crash. The engine is never
    called.
    """

    def clone(address: str, dest: Path, credential=None) -> None:
        raise error

    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare, clone))

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "clone")
    assert check.error == str(error)
    assert prepare.calls == []


def test_an_unknown_ref_fails_in_the_clone_step(session_factory, db, queued, tmp_path):
    """The branch, tag or commit asked for does not exist in the repository."""
    db.get(Repository, queued.repository_id).ref = "no-such-branch"
    db.commit()

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, _steps_then(_env())))

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "clone")
    assert "no-such-branch" in check.log_tail


def test_an_unexpected_error_is_recorded_without_its_text(
    session_factory, db, queued, tmp_path
):
    """A bug's message can hold internals. The check fails with a fixed
    message; the detail goes to the log, not to the user.
    """
    prepare = _steps_then(KeyError("secret-internal-detail"), steps=("clone",))

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert check.error == "The check failed unexpectedly."
    assert check.log_tail is None
    assert "secret-internal-detail" not in str(check.error)


def test_a_very_long_output_is_cut_to_its_end(session_factory, db, queued, tmp_path):
    """The end of the output is what explains a failure."""
    prepare = _steps_then(RunnerError("failed\n" + "x" * 50_000 + "\nTHE LAST LINE"))

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    tail = _reload(db, queued).log_tail
    assert len(tail) == checks.LOG_TAIL_CHARS
    assert tail.endswith("THE LAST LINE")


def test_the_time_limit_signal_reaches_the_job_runner(
    session_factory, queued, tmp_path
):
    """The job runner stops a check that runs too long by raising inside it.
    That must not be recorded as an ordinary failure and swallowed.
    """

    class TimeLimit(Exception):
        pass

    deps = _deps(tmp_path, _steps_then(TimeLimit(), steps=("clone", "detect", "build")))
    deps = CheckDeps(**{**deps.__dict__, "passthrough": (TimeLimit,)})

    with pytest.raises(TimeLimit):
        run_check(session_factory, queued.id, WORKER, deps)
    assert list((tmp_path / "sandbox").iterdir()) == []


def test_a_check_stopped_at_the_time_limit_says_so(session_factory, db, queued):
    """The step it was in, and a message with the limit."""
    with session_factory() as other:
        claim(other, queued.id, WORKER)
    queued.step = "build"
    db.commit()

    checks.time_limit_reached(session_factory, queued.id, WORKER, 1800)

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "build")
    assert check.error == "The check took longer than 30 minutes and was stopped."


# --- running a check exactly once ---------------------------------------------


def test_only_one_worker_can_claim_a_check(session_factory, db, queued):
    """The same job delivered twice: the first claim wins, the second is told
    there is nothing to take.
    """
    with session_factory() as one, session_factory() as two:
        assert claim(one, queued.id, "worker-1") is True
        assert claim(two, queued.id, "worker-2") is False

    check = _reload(db, queued)
    assert (check.status, check.worker, check.attempts) == (
        CheckStatus.RUNNING,
        "worker-1",
        1,
    )


def test_a_check_that_is_not_queued_is_left_alone(
    session_factory, db, queued, tmp_path
):
    """Already finished, or deleted: the engine is not called."""
    queued.status = CheckStatus.READY
    db.commit()
    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))
    run_check(session_factory, uuid.uuid4(), WORKER, _deps(tmp_path, prepare))

    assert prepare.calls == []


def test_a_worker_that_lost_its_check_cannot_overwrite_the_result(
    session_factory, db, queued, tmp_path
):
    """The check was taken back after a missed heartbeat and given to another
    worker while the first was still working. The first one's result is
    dropped.
    """

    def prepare(source, ref, settings, runner, workroot, on_step):
        check = _reload(db, queued)
        check.worker = "worker-2"
        db.commit()
        return _env()

    run_check(session_factory, queued.id, "worker-1", _deps(tmp_path, prepare))

    check = _reload(db, queued)
    assert (check.status, check.worker) == (CheckStatus.RUNNING, "worker-2")
    assert check.passing_count is None


def test_a_repository_deleted_during_its_check_ends_the_check_quietly(
    session_factory, db, queued, tmp_path
):
    """Nothing to write the result to, and that is not an error."""

    def prepare(source, ref, settings, runner, workroot, on_step):
        db.execute(delete(Repository).where(Repository.id == queued.repository_id))
        db.commit()
        return _env()

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    db.expire_all()
    assert db.scalar(select(Environment)) is None


# --- recovering checks -----------------------------------------------------------


def _running(db: DbSession, check: Environment, heartbeat_ago_s: int, attempts: int):
    check.status = CheckStatus.RUNNING
    check.worker = "dead-worker"
    check.step = "build"
    check.attempts = attempts
    check.heartbeat_at = datetime.now(UTC) - timedelta(seconds=heartbeat_ago_s)
    db.commit()


def test_a_check_whose_worker_died_is_queued_and_sent_again(db, queued):
    """REL-02: the heartbeat stopped. The check goes back to queued, and the
    job is sent again after that is committed.
    """
    _running(db, queued, heartbeat_ago_s=300, attempts=1)
    sent: list[uuid.UUID] = []

    result = recover_stale(db, 60, 120, 3, sent.append)

    check = _reload(db, queued)
    assert result == (1, 0)
    assert (check.status, check.worker) == (CheckStatus.QUEUED, None)
    assert sent == [queued.id]


def test_a_check_with_a_recent_heartbeat_is_left_running(db, queued):
    """A slow step is not a dead worker."""
    _running(db, queued, heartbeat_ago_s=20, attempts=1)
    sent: list[uuid.UUID] = []

    assert recover_stale(db, 60, 120, 3, sent.append) == (0, 0)
    assert _reload(db, queued).status is CheckStatus.RUNNING
    assert sent == []


def test_a_check_that_keeps_killing_its_worker_is_given_up_on(db, queued):
    """After three starts it is marked failed, with the step it reached, and
    is not sent again: something about this repository takes workers down.
    """
    _running(db, queued, heartbeat_ago_s=300, attempts=3)
    sent: list[uuid.UUID] = []

    result = recover_stale(db, 60, 120, 3, sent.append)

    check = _reload(db, queued)
    assert result == (0, 1)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "build")
    assert "stopped, 3 times" in check.error
    assert sent == []


def test_a_queued_check_nobody_picked_up_is_sent_again(db, queued):
    """The job was lost (the queue was down when it was sent, say). The check
    is still queued in the database, so it is sent again; one just queued is
    left alone.
    """
    queued.queued_at = datetime.now(UTC) - timedelta(seconds=600)
    db.commit()
    sent: list[uuid.UUID] = []

    assert recover_stale(db, 60, 120, 3, sent.append) == (1, 0)
    assert sent == [queued.id]

    queued.queued_at = datetime.now(UTC)
    db.commit()
    sent.clear()
    assert recover_stale(db, 60, 120, 3, sent.append) == (0, 0)


# --- with the real engine ------------------------------------------------------


def test_the_job_and_the_real_engine_fit_together(
    session_factory, db, queued, tmp_path, shop_repo
):
    """The real environment stage, with the local runner, on a small
    repository: the commit, the detected install command and the two passing
    tests end up in the database.
    """

    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    deps = _deps(tmp_path, prepare_environment, clone)

    run_check(session_factory, queued.id, WORKER, deps)

    check = _reload(db, queued)
    assert check.status is CheckStatus.READY, check.log_tail
    assert len(check.commit) == 40
    assert (check.passing_count, check.failing_count, check.flaky_count) == (2, 0, 0)
    assert check.test_cmd == "python -m pytest"
    assert check.install_cmd
    assert check.engine_env["baseline"]["stable_passing"] == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]


def test_a_branch_other_than_the_default_can_be_checked(
    session_factory, db, queued, tmp_path, shop_repo
):
    """In a fresh clone another branch exists only as `origin/<name>`. Asking
    for it by its plain name must still work.
    """
    subprocess.run(["git", "branch", "release"], cwd=shop_repo, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=shop_repo, capture_output=True, text=True
    ).stdout.strip()
    db.get(Repository, queued.repository_id).ref = "release"
    db.commit()

    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare, clone))

    assert prepare.calls[0]["ref"] == head
    assert _reload(db, queued).status is CheckStatus.READY


def test_an_engine_failure_from_a_real_repository_is_recorded(
    session_factory, db, queued, tmp_path, make_repo
):
    """A repository whose only test fails: the real engine raises, and the
    check fails in the baseline step with the test output kept.
    """
    broken = make_repo({"test_bad.py": "def test_bad():\n    assert 1 == 2\n"})

    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(broken), str(dest)], check=True)

    run_check(
        session_factory, queued.id, WORKER, _deps(tmp_path, prepare_environment, clone)
    )

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "baseline")
    assert "no reliably passing test" in check.error
    assert "test_bad" in check.log_tail


# --- heartbeat and settings ------------------------------------------------------


def test_a_running_check_reports_that_it_is_alive(engine, tmp_path):
    """While a long step runs, the heartbeat time keeps moving. This test
    uses real, separate connections, because the heartbeat is its own thread,
    and removes its rows afterwards.
    """
    from task_factory.dal.session import make_session_factory

    factory = make_session_factory(engine)
    with factory() as db:
        workspace = Workspace(name="Beat", slug=f"beat-{uuid.uuid4().hex[:8]}")
        db.add(workspace)
        db.flush()
        repository = Repository(workspace_id=workspace.id, name="r", address=ADDRESS)
        db.add(repository)
        db.flush()
        check = Environment(
            workspace_id=workspace.id,
            repository_id=repository.id,
            status=CheckStatus.QUEUED,
        )
        db.add(check)
        db.commit()
        check_id, workspace_id = check.id, workspace.id

    beats: list[datetime] = []
    release = threading.Event()

    def prepare(source, ref, settings, runner, workroot, on_step):
        deadline = time.monotonic() + 5
        while len(beats) < 3 and time.monotonic() < deadline:
            with factory() as db:
                at = db.get(Environment, check_id).heartbeat_at
            if not beats or at > beats[-1]:
                beats.append(at)
            release.wait(0.02)
        return _env()

    deps = CheckDeps(
        clone=_no_clone,
        prepare=prepare,
        runner=LocalRunner(),
        work_dir=tmp_path / "sandbox",
        heartbeat_s=0.05,
    )
    try:
        run_check(factory, check_id, WORKER, deps)
        assert len(beats) >= 3
        assert beats == sorted(beats)
    finally:
        with factory() as db:
            db.execute(delete(Workspace).where(Workspace.id == workspace_id))
            db.commit()


def test_worker_settings_name_what_is_missing_and_need_an_absolute_folder():
    """A clear message at start-up. The sandbox folder is mounted into test
    containers by path, so a relative one cannot work.
    """
    with pytest.raises(WorkerSettingsError, match="SANDBOX_WORK_DIR"):
        WorkerSettings.from_env({"DATABASE_URL": "x", "REDIS_URL": "y"})
    with pytest.raises(WorkerSettingsError, match="absolute"):
        WorkerSettings.from_env(
            {"DATABASE_URL": "x", "REDIS_URL": "y", "SANDBOX_WORK_DIR": "relative/dir"}
        )

    settings = WorkerSettings.from_env(
        {"DATABASE_URL": "x", "REDIS_URL": "y", "SANDBOX_WORK_DIR": "/srv/sandbox"}
    )
    assert settings.work_dir == Path("/srv/sandbox")
    assert settings.runner == "docker"


def test_git_error_is_an_expected_failure_shown_to_the_user(
    session_factory, db, queued, tmp_path
):
    """A git failure inside the engine is reported like any other."""
    prepare = _steps_then(
        GitError("git checkout failed:\nfatal: bad object"), ("clone",)
    )

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    check = _reload(db, queued)
    assert check.error == "git checkout failed:"
    assert "fatal: bad object" in check.log_tail


def test_a_retried_check_clears_the_folder_a_killed_worker_left_behind(
    session_factory, db, queued, tmp_path
):
    """Mirrors a real failure, found in a run and equally true of a check: a
    killed worker never removes its work folder, and the retry's clone was
    refused because the destination already existed.
    """
    left = tmp_path / "sandbox" / f"check-{queued.id}" / "shop"
    left.mkdir(parents=True)
    (left / "half-cloned").write_text("left by a killed worker")

    def strict_clone(address: str, dest: Path, credential=None) -> None:
        # As git does: refuse a destination that exists and is not empty.
        assert not dest.exists(), f"destination path {dest} already exists"
        _no_clone(address, dest)

    run_check(
        session_factory,
        queued.id,
        WORKER,
        _deps(tmp_path, _steps_then(_env()), strict_clone),
    )

    check = _reload(db, queued)
    assert (check.status, check.error) == (CheckStatus.READY, None)


# --- private repositories (P2b) ------------------------------------------------

SECRET = "tkn-value-used-only-in-tests"
KEYRING = Keyring.from_text(f"1:{generate_key()}")


def _with_credential(
    db: DbSession, check: Environment, host: str = "github.com", keyring=KEYRING
) -> SourceCredential:
    """Give the queued check's repository a stored, encrypted credential."""
    credential_id = uuid.uuid4()
    blob, version = keyring.encrypt(
        SECRET, credential_context(check.workspace_id, credential_id)
    )
    credential = SourceCredential(
        id=credential_id,
        workspace_id=check.workspace_id,
        name="Acme read-only",
        host=host,
        username="ada",
        secret=blob,
        key_version=version,
    )
    db.add(credential)
    db.flush()
    db.get(Repository, check.repository_id).credential_id = credential_id
    db.commit()
    return credential


def _recording_clone(seen: list):
    def clone(address: str, dest: Path, credential=None) -> None:
        seen.append(credential)
        _no_clone(address, dest)

    return clone


def test_a_repository_with_a_credential_is_cloned_with_it_decrypted(
    session_factory, db, queued, tmp_path
):
    """The clone gets the token, its host and user name; the use is recorded;
    and the check is ready like any other.
    """
    stored = _with_credential(db, queued)
    seen: list = []
    deps = replace(
        _deps(tmp_path, _steps_then(_env()), _recording_clone(seen)), keyring=KEYRING
    )

    run_check(session_factory, queued.id, WORKER, deps)

    (credential,) = seen
    assert (credential.secret, credential.host) == (SECRET, "github.com")
    assert (credential.username, credential.name) == ("ada", "Acme read-only")
    assert _reload(db, queued).status is CheckStatus.READY
    assert db.get(SourceCredential, stored.id).last_used_at is not None


def test_a_public_repository_is_cloned_without_a_credential(
    session_factory, queued, tmp_path
):
    """No credential on the repository: none is given to the clone."""
    seen: list = []
    deps = _deps(tmp_path, _steps_then(_env()), _recording_clone(seen))

    run_check(session_factory, queued.id, WORKER, deps)

    assert seen == [None]


def test_a_credential_for_another_host_fails_the_check_before_it_is_decrypted(
    session_factory, db, queued, tmp_path
):
    """Mirrors a record changed behind the API's back. The token must never be
    offered to a host it was not saved for: nothing is decrypted, nothing is
    cloned, and the check says why.
    """
    stored = _with_credential(db, queued, host="gitlab.com")
    seen: list = []

    class Untouchable(Keyring):
        def decrypt(self, *args, **kwargs):
            raise AssertionError("must not decrypt")

    deps = replace(
        _deps(tmp_path, _steps_then(_env()), _recording_clone(seen)),
        keyring=Untouchable(KEYRING.keys),
    )

    run_check(session_factory, queued.id, WORKER, deps)

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "clone")
    assert "is for gitlab.com, not github.com" in check.error
    assert seen == []
    assert db.get(SourceCredential, stored.id).last_used_at is None


@pytest.mark.parametrize(
    "keyring",
    [Keyring(), Keyring.from_text(f"1:{generate_key()}")],
    ids=["no key configured", "a different key"],
)
def test_a_credential_that_cannot_be_decrypted_fails_the_check(
    session_factory, db, queued, tmp_path, keyring
):
    """Fail closed: the check never falls back to cloning without the
    credential. The user is told to save it again.
    """
    _with_credential(db, queued)
    seen: list = []
    deps = replace(
        _deps(tmp_path, _steps_then(_env()), _recording_clone(seen)), keyring=keyring
    )

    run_check(session_factory, queued.id, WORKER, deps)

    check = _reload(db, queued)
    assert (check.status, check.failed_step) == (CheckStatus.FAILED, "clone")
    assert "can no longer be read by this server" in check.error
    assert "save its secret again" in check.error
    assert seen == []


def test_the_secret_is_removed_from_a_failure_before_it_is_stored_or_logged(
    session_factory, db, queued, tmp_path, caplog
):
    """Whatever a failing step prints, expected or not, the token does not
    reach the database or the log.
    """
    _with_credential(db, queued)

    def clone(address: str, dest: Path, credential=None) -> None:
        raise CloneFailed(f"Git said: denied for {credential.secret}\nmore {SECRET}")

    deps = replace(_deps(tmp_path, _steps_then(_env()), clone), keyring=KEYRING)
    with caplog.at_level("DEBUG"):
        run_check(session_factory, queued.id, WORKER, deps)

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert "[removed]" in check.error and "[removed]" in check.log_tail
    assert SECRET not in check.error + check.log_tail
    assert SECRET not in caplog.text


def test_the_secret_is_removed_from_the_log_of_an_unexpected_failure(
    session_factory, db, queued, tmp_path, caplog
):
    """A bug's traceback is logged in full, except for the token."""
    _with_credential(db, queued)

    def clone(address: str, dest: Path, credential=None) -> None:
        raise RuntimeError(f"unexpected, holding {credential.secret}")

    deps = replace(_deps(tmp_path, _steps_then(_env()), clone), keyring=KEYRING)
    with caplog.at_level("DEBUG"):
        run_check(session_factory, queued.id, WORKER, deps)

    assert _reload(db, queued).error == "The check failed unexpectedly."
    assert "RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_the_working_copy_and_the_engine_never_hold_the_secret(
    session_factory, db, queued, shop_repo, tmp_path
):
    """With the real engine: the folder handed to the engine, which is what
    test containers mount, contains the token nowhere, and neither does the
    stored record of the environment.
    """
    _with_credential(db, queued)
    found: list[str] = []

    def clone(address: str, dest: Path, credential=None) -> None:
        assert credential.secret == SECRET
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    def prepare(source, ref, settings, runner, workroot, on_step):
        for path in Path(source).rglob("*"):
            if path.is_file() and SECRET.encode() in path.read_bytes():
                found.append(str(path))
        return prepare_environment(source, ref, settings, runner, workroot, on_step)

    deps = replace(_deps(tmp_path, prepare, clone), keyring=KEYRING)
    run_check(session_factory, queued.id, WORKER, deps)

    check = _reload(db, queued)
    assert check.status is CheckStatus.READY, check.error
    assert found == []
    assert SECRET not in str(check.engine_env)


def test_worker_settings_read_the_keys_and_refuse_a_malformed_one():
    """A key the worker cannot use stops it at start-up."""
    base = {"DATABASE_URL": "x", "REDIS_URL": "y", "SANDBOX_WORK_DIR": "/srv/sandbox"}

    assert WorkerSettings.from_env(base).keyring.configured is False
    assert WorkerSettings.from_env(
        {**base, "ENCRYPTION_KEYS": f"1:{generate_key()}"}
    ).keyring.configured
    with pytest.raises(WorkerSettingsError, match="ENCRYPTION_KEYS"):
        WorkerSettings.from_env({**base, "ENCRYPTION_KEYS": "nonsense"})


# --- baseline runs come from the workspace's defaults ------------------------------


def _set_defaults(db: DbSession, check: Environment, stored) -> None:
    db.get(Workspace, check.workspace_id).generation_defaults = stored
    db.commit()


def test_a_check_runs_the_number_of_baseline_runs_the_workspace_set(
    session_factory, db, queued, tmp_path
):
    """The engine is given the workspace's number, not its own."""
    from task_factory.utils.generation_defaults import RECOMMENDED

    _set_defaults(db, queued, {**RECOMMENDED, "baseline_runs": 4})
    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    assert prepare.calls[0]["settings"].baseline_runs == 4
    assert _reload(db, queued).status is CheckStatus.READY


def test_a_check_in_a_workspace_with_no_defaults_runs_the_recommended_number(
    session_factory, db, queued, tmp_path
):
    """Which is the engine's own."""
    prepare = _steps_then(_env())

    run_check(session_factory, queued.id, WORKER, _deps(tmp_path, prepare))

    assert prepare.calls[0]["settings"].baseline_runs == 2


def test_a_check_fails_if_the_workspaces_defaults_cannot_be_read(
    session_factory, db, queued, tmp_path
):
    """Fail closed: the engine and the clone are never started with some
    other number in place of the one nobody can read.
    """
    _set_defaults(db, queued, {"baseline_runs": 3})
    prepare = _steps_then(_env())

    def must_not_clone(address, dest, credential=None):
        raise AssertionError("must not clone")

    run_check(
        session_factory, queued.id, WORKER, _deps(tmp_path, prepare, must_not_clone)
    )

    check = _reload(db, queued)
    assert check.status is CheckStatus.FAILED
    assert "generation defaults can no longer be read" in check.error
    assert prepare.calls == []
