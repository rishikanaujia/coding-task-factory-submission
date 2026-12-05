"""Tests for the generation run job.

Scripted models stand in for the agents and the local runner for containers,
on a small repository in a temporary folder, so the real engine runs end to
end with no model, network or Docker. The clone is replaced by a local one.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal  # noqa: E402
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    Repository,
    Run,
    RunEvent,
    RunStatus,
    SourceCredential,
    Task,
    TaskStatus,
    UsageLine,  # noqa: E402
)
from task_factory.engine.errors import ConfigError, LLMError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import (
    Implementation,
    TaskSize,
    TaskSpec,
    TaskSpecList,
    TaskType,
)
from task_factory.engine.runner import LocalRunner
from task_factory.engine.tests.conftest import (
    DISCOUNT_EDIT,
    DISCOUNT_INSTRUCTION,
    DISCOUNT_TESTS,
)
from task_factory.utils.crypto import Keyring, credential_context, generate_key
from task_factory.utils.pricing import Price  # noqa: E402
from task_factory.workers import runs
from task_factory.workers.runs import Models, RunDeps, claim, recover_stale

WORKER = "worker-1"
CART = "src/shop/cart.py"

DISCOUNT = TaskSpec(
    title="Add percentage discounts",
    type=TaskType.FEATURE,
    size=TaskSize.SMALL,
    area=CART,
    summary="Reduce an amount by a percentage, rejecting invalid percentages.",
    target_files=[CART],
    target_definitions=["total"],
)
COUNT = TaskSpec(
    title="Count the items in a cart",
    type=TaskType.FEATURE,
    size=TaskSize.SMALL,
    area=CART,
    summary="Report how many prices a cart holds.",
    target_files=[CART],
    target_definitions=["total"],
)

DISCOUNT_ANSWER = Implementation.model_validate(
    {
        "instruction": DISCOUNT_INSTRUCTION,
        "edits": [DISCOUNT_EDIT],
        "new_files": [],
        "test_files": [{"path": "tests/test_discount.py", "content": DISCOUNT_TESTS}],
    }
)
COUNT_ANSWER = Implementation.model_validate(
    {
        "instruction": "Add `count_items(prices)` to `shop/cart.py`. It returns "
        "how many prices there are.",
        "edits": [
            {
                "path": CART,
                "old_text": "    return sum(prices)\n",
                "new_text": (
                    "    return sum(prices)\n\n\n"
                    "def count_items(prices):\n"
                    '    """Return how many prices there are."""\n'
                    "    return len(prices)\n"
                ),
            }
        ],
        "new_files": [],
        "test_files": [
            {
                "path": "tests/test_count.py",
                "content": (
                    "from shop.cart import count_items\n\n\n"
                    "def test_count_items():\n"
                    "    assert count_items([1, 2, 3]) == 3\n"
                ),
            }
        ],
    }
)
# Its tests pass with or without the change, so it fails a hard check.
TOOTHLESS_ANSWER = DISCOUNT_ANSWER.model_copy(
    update={
        "test_files": [
            DISCOUNT_ANSWER.test_files[0].model_copy(
                update={
                    "content": "from shop.cart import total\n\n\n"
                    "def test_total_again():\n    assert total([5]) == 5\n"
                }
            )
        ]
    }
)


def _designer(*specs: TaskSpec) -> FakeLLM:
    return FakeLLM([TaskSpecList(tasks=list(specs))])


def _deps(tmp_path: Path, shop_repo: Path, models: Models, **changes) -> RunDeps:
    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    values = {
        "clone": clone,
        "runner": LocalRunner(),
        "work_dir": tmp_path / "sandbox",
        "make_models": lambda with_solver: models,
        # Longer than any test: the shared test connection must not be used
        # from the heartbeat thread.
        "heartbeat_s": 3600,
    }
    return RunDeps(**{**values, **changes})


def _reload(db: DbSession, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def _tasks(db: DbSession, run: Run) -> list[Task]:
    db.expire_all()
    return list(
        db.scalars(select(Task).where(Task.run_id == run.id).order_by(Task.position))
    )


def _kinds(db: DbSession, run: Run) -> list[str]:
    return [
        e.kind
        for e in db.scalars(
            select(RunEvent).where(RunEvent.run_id == run.id).order_by(RunEvent.seq)
        )
    ]


# --- a run to completion ---------------------------------------------------------


def test_a_run_builds_each_kept_proposal_and_stores_what_became_of_it(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Two proposals, two accepted tasks: the run is completed, each task has
    its result, and the counts are recorded.
    """
    models = Models(
        _designer(DISCOUNT, COUNT), FakeLLM([DISCOUNT_ANSWER, COUNT_ANSWER])
    )

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    first, second = _tasks(db, ready_run)
    assert run.status is RunStatus.COMPLETED
    assert (run.stage, run.error, run.attempts) == ("build", None, 1)
    assert (run.proposed, run.dropped_as_duplicate, run.dropped_as_invalid) == (
        2,
        [],
        [],
    )
    assert run.started_at and run.finished_at
    assert (first.title, first.status, first.attempts) == (
        "Add percentage discounts",
        TaskStatus.ACCEPTED,
        1,
    )
    assert (second.title, second.status) == (
        "Count the items in a cart",
        TaskStatus.ACCEPTED,
    )
    assert first.slug == "001-add-percentage-discounts"
    assert first.reason is None and first.finished_at
    assert (first.files_changed, first.type, first.size) == (1, "feature", "small")
    assert {c["name"] for c in first.checks} >= {
        "patch_applies",
        "new_tests_fail_without_patch",
    }
    assert all(c["passed"] for c in first.checks)


def test_an_accepted_task_is_stored_with_its_whole_package(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Exactly the files the engine would write to disk, so nothing accepted
    can be lost with a worker's disk. The package names the repository's
    address, not the worker's folder.
    """
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    (task,) = _tasks(db, ready_run)
    package = task.package
    assert sorted(package) == [
        "evidence.json",
        "instruction.md",
        "solution/patch.diff",
        "task.toml",
        "tests/tests/test_discount.py",
    ]
    assert "apply_discount" in package["solution/patch.diff"]
    evidence = json.loads(package["evidence.json"])
    assert evidence["accepted"] is True
    assert evidence["task_id"] == "001-add-percentage-discounts"
    assert evidence["repository"]["source"] == "https://github.com/acme/shop"
    assert str(tmp_path) not in json.dumps(package)


def test_the_events_tell_the_run_in_order(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Numbered from 1 without gaps, in the order things happened."""
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    events = list(
        db.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == ready_run.id)
            .order_by(RunEvent.seq)
        )
    )
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert [e.kind for e in events] == [
        "run_started",
        "stage_started",  # map
        "stage_started",  # propose
        "proposals_selected",
        "stage_started",  # build
        "task_started",
        "attempt_finished",
        "task_accepted",
        "run_completed",
    ]
    assert events[3].data["kept"] == 1
    assert events[6].data == {"position": 1, "attempt": 1, "failures": []}
    assert events[-1].message == "Completed: 1 accepted, 0 rejected."
    assert [e.created_at for e in events] == sorted(e.created_at for e in events)


def test_the_models_used_are_recorded_without_where_they_are(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Model name and usage per agent. A count the model did not report is
    unknown, not zero. No endpoint is stored.
    """

    class Reporting(FakeLLM):
        def describe(self):
            return {
                "provider": "openai-compatible",
                "role": "REASONING",
                "endpoint": "https://gateway.invalid/v1",
                "model": "some-model",
                "structured_output": "tool_auto",
                "requests": len(self.requests),
                "input_tokens": 100,
                "output_tokens": 40,
            }

    models = Models(_designer(DISCOUNT), Reporting([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    recorded = _reload(db, ready_run).models
    assert recorded["author"] == {
        "provider": "openai-compatible",
        "role": "REASONING",
        "model": "some-model",
        "structured_output": "tool_auto",
        "requests": 1,
        "input_tokens": 100,
        "output_tokens": 40,
    }
    assert recorded["designer"]["requests"] == 1
    assert recorded["designer"]["input_tokens"] is None
    assert "solver" not in recorded
    assert "gateway.invalid" not in json.dumps(recorded)


def test_the_work_folder_is_removed_afterwards(
    session_factory, ready_run, shop_repo, tmp_path
):
    """Nothing of the repository is left on the worker."""
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    assert list((tmp_path / "sandbox").iterdir()) == []


# --- tasks that are not accepted --------------------------------------------------


def test_a_rejected_task_carries_its_reason_and_the_run_goes_on(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """REL-03: one task failing never fails the run. The rejected task says
    which check it failed; the next is built.
    """
    models = Models(
        _designer(DISCOUNT, COUNT), FakeLLM([TOOTHLESS_ANSWER, COUNT_ANSWER])
    )

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    first, second = _tasks(db, ready_run)
    assert _reload(db, ready_run).status is RunStatus.COMPLETED
    assert first.status is TaskStatus.REJECTED
    assert first.attempt_failures == [["new_tests_fail_without_patch"]]
    assert first.reason and "fail" in first.reason.lower()
    assert first.package is None
    assert second.status is TaskStatus.ACCEPTED
    assert "task_rejected" in _kinds(db, ready_run)


def test_a_model_failure_in_one_task_does_not_stop_the_next(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The author's failure is that task's result."""
    models = Models(
        _designer(DISCOUNT, COUNT), FakeLLM([LLMError("gateway timeout"), COUNT_ANSWER])
    )

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    first, second = _tasks(db, ready_run)
    assert (first.status, first.reason) == (
        TaskStatus.REJECTED,
        "model error: gateway timeout",
    )
    assert second.status is TaskStatus.ACCEPTED
    assert _reload(db, ready_run).status is RunStatus.COMPLETED


def test_a_run_with_no_usable_proposal_completes_with_nothing_built(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The designer answered, nothing could be kept, and the run says so. The
    author is never asked.
    """
    nowhere = DISCOUNT.model_copy(update={"target_files": ["src/shop/missing.py"]})
    author = FakeLLM([])
    models = Models(_designer(nowhere), author)

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    assert run.status is RunStatus.COMPLETED
    assert (run.proposed, len(run.dropped_as_invalid)) == (1, 1)
    assert "target file does not exist" in run.dropped_as_invalid[0]
    assert _tasks(db, ready_run) == []
    assert author.requests == []


def test_only_the_types_and_sizes_asked_for_are_kept(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """RUN-01: the designer is told the limits, and a proposal outside them is
    dropped by code and named.
    """
    db.execute(
        update(Run)
        .where(Run.id == ready_run.id)
        .values(settings={**ready_run.settings, "types": ["feature"]})
    )
    db.commit()
    bug = COUNT.model_copy(update={"type": TaskType.BUG_FIX})
    designer = _designer(DISCOUNT, bug)
    models = Models(designer, FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    assert "Propose only tasks of these types: feature" in designer.requests[0][1]
    assert [t.title for t in _tasks(db, ready_run)] == ["Add percentage discounts"]
    assert run.dropped_as_invalid == [
        "Count the items in a cart (type bug_fix was not asked for)"
    ]


def test_an_accepted_task_is_stored_as_revision_one_awaiting_review(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The checks decide whether a task is valid; a person then decides
    whether it is wanted. A task the checks rejected has no revision and no
    review status: it is never reviewed.
    """
    from task_factory.dal.models import ReviewStatus, RevisionOrigin, TaskRevision

    models = Models(
        _designer(DISCOUNT, COUNT), FakeLLM([TOOTHLESS_ANSWER, COUNT_ANSWER])
    )

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    rejected, accepted = _tasks(db, ready_run)
    (revision,) = db.scalars(select(TaskRevision)).all()
    assert (accepted.current_revision, accepted.review_status) == (
        1,
        ReviewStatus.AWAITING,
    )
    assert (revision.task_id, revision.number, revision.origin) == (
        accepted.id,
        1,
        RevisionOrigin.GENERATED,
    )
    assert revision.created_by is None
    assert revision.package == accepted.package
    assert (rejected.current_revision, rejected.review_status) == (None, None)
    assert rejected.package is None


def test_a_rejected_task_keeps_the_end_of_its_test_output(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """So its page can show why it failed. An accepted task keeps none: its
    evidence says what it passed.
    """
    models = Models(
        _designer(DISCOUNT, COUNT), FakeLLM([TOOTHLESS_ANSWER, COUNT_ANSWER])
    )

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    rejected, accepted = _tasks(db, ready_run)
    assert rejected.status is TaskStatus.REJECTED
    assert rejected.log_tail and "passed" in rejected.log_tail
    assert len(rejected.log_tail) <= runs.LOG_TAIL_CHARS
    assert accepted.log_tail is None


def test_a_download_of_a_stored_package_is_a_package_the_engine_accepts(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The claim behind every download, tested end to end: a task accepted by
    a run, its stored package zipped as the API zips it, unpacked, and given
    to the engine, passes all six hard checks again with no model.
    """
    import io
    import zipfile

    from task_factory.engine import pipeline
    from task_factory.engine.config import EngineSettings
    from task_factory.engine.stages.package import read_package
    from task_factory.utils.task_package import zip_package

    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )
    (task,) = _tasks(db, ready_run)

    unpacked = tmp_path / "download"
    zipfile.ZipFile(io.BytesIO(zip_package(task.package))).extractall(unpacked)
    package = read_package(unpacked)
    _, result = pipeline.revalidate(
        package,
        str(shop_repo),
        EngineSettings(
            install_cmd=package.install_cmd,
            test_cmd=package.test_cmd,
            python_version=package.python_version,
        ),
        LocalRunner(),
        tmp_path / "revalidate",
    )

    assert package.task_id == "001-add-percentage-discounts"
    assert result.accepted, [c.detail for c in result.failures()]
    assert len(result.checks) == 6


# --- a run that cannot start -------------------------------------------------------


def test_a_run_without_model_settings_fails_before_it_costs_anything(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """RUN-06: no clone, no container, no model request; the cause is stated."""

    def no_models(with_solver: bool) -> Models:
        raise ConfigError("model settings are incomplete; set REASONING_MODEL")

    def no_clone(address, dest, credential=None):
        raise AssertionError("must not clone")

    deps = _deps(tmp_path, shop_repo, None, make_models=no_models, clone=no_clone)

    runs.run_generation(session_factory, ready_run.id, WORKER, deps)

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "prepare")
    assert run.error == "model settings are incomplete; set REASONING_MODEL"
    assert run.proposed is None and run.models is None
    assert _kinds(db, ready_run) == ["run_started", "run_failed"]


def test_a_run_whose_repository_cannot_be_cloned_fails_without_asking_a_model(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The clone is refused before the designer is asked."""
    from task_factory.utils.git_address import CloneFailed

    def refused(address, dest, credential=None):
        raise CloneFailed("The repository could not be cloned. Git said: not found")

    designer = _designer(DISCOUNT)
    deps = _deps(tmp_path, shop_repo, Models(designer, FakeLLM([])), clone=refused)

    runs.run_generation(session_factory, ready_run.id, WORKER, deps)

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "prepare")
    assert "could not be cloned" in run.error
    assert designer.requests == []


def test_a_designer_that_fails_fails_the_run_in_the_propose_stage(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Without proposals there is nothing to build."""
    models = Models(FakeLLM([LLMError("no usable answer")]), FakeLLM([]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "propose")
    assert run.error == "no usable answer"


def test_an_unexpected_error_is_recorded_without_its_text(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """A bug's message can hold internals. The run fails with a fixed message."""

    def broken(address, dest, credential=None):
        raise KeyError("secret-internal-detail")

    deps = _deps(tmp_path, shop_repo, Models(FakeLLM([]), FakeLLM([])), clone=broken)

    runs.run_generation(session_factory, ready_run.id, WORKER, deps)

    run = _reload(db, ready_run)
    assert (run.status, run.error) == (RunStatus.FAILED, "The run failed unexpectedly.")


def test_a_private_repository_is_cloned_with_its_credential(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The same rules as a check: decrypted here, given to the clone, and the
    use recorded.
    """
    keyring = Keyring.from_text(f"1:{generate_key()}")
    credential = SourceCredential(
        workspace_id=ready_run.workspace_id,
        name="Acme read-only",
        host="github.com",
        username="",
        secret=b"",
        key_version=1,
    )
    db.add(credential)
    db.flush()
    credential.secret, _ = keyring.encrypt(
        "tkn-value-used-only-in-tests",
        credential_context(ready_run.workspace_id, credential.id),
    )
    db.get(Repository, ready_run.repository_id).credential_id = credential.id
    db.commit()
    seen: list = []

    def clone(address, dest, given=None):
        seen.append(given)
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    deps = _deps(tmp_path, shop_repo, models, clone=clone, keyring=keyring)

    runs.run_generation(session_factory, ready_run.id, WORKER, deps)

    assert seen[0].secret == "tkn-value-used-only-in-tests"
    assert _reload(db, ready_run).status is RunStatus.COMPLETED
    assert db.get(SourceCredential, credential.id).last_used_at is not None
    (task,) = _tasks(db, ready_run)
    assert "tkn-value-used-only-in-tests" not in json.dumps(task.package)


# --- stopping ----------------------------------------------------------------------


class _Hook(FakeLLM):
    """An author that does something just before it answers."""

    def __init__(self, answers, before) -> None:
        super().__init__(answers)
        self._before = before

    def generate(self, system, prompt, schema):
        self._before(len(self.requests) + 1)
        return super().generate(system, prompt, schema)


def test_stopping_keeps_what_was_accepted_and_skips_the_rest(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """RUN-04. A stop is requested while the first task is being built. That
    task finishes and is kept; the second is never started.
    """

    def ask_to_stop(request: int) -> None:
        with session_factory() as other:
            other.execute(
                update(Run)
                .where(Run.id == ready_run.id)
                .values(status=RunStatus.STOPPING)
            )
            other.commit()

    author = _Hook([DISCOUNT_ANSWER, COUNT_ANSWER], ask_to_stop)
    models = Models(_designer(DISCOUNT, COUNT), author)

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    first, second = _tasks(db, ready_run)
    assert run.status is RunStatus.STOPPED
    assert run.finished_at and run.error is None
    assert (first.status, second.status) == (TaskStatus.ACCEPTED, TaskStatus.SKIPPED)
    assert first.package is not None
    assert author.remaining == 1
    assert _kinds(db, ready_run)[-1] == "run_stopped"


def test_a_stop_between_attempts_leaves_the_task_undecided(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The first attempt fails and a stop arrives. The author is not asked for
    a repair, and the task is skipped, not rejected: it was never decided.
    """
    db.execute(
        update(Run)
        .where(Run.id == ready_run.id)
        .values(settings={**ready_run.settings, "max_repairs": 2})
    )
    db.commit()

    def ask_to_stop(request: int) -> None:
        with session_factory() as other:
            other.execute(
                update(Run)
                .where(Run.id == ready_run.id)
                .values(status=RunStatus.STOPPING)
            )
            other.commit()

    author = _Hook([TOOTHLESS_ANSWER, DISCOUNT_ANSWER], ask_to_stop)
    models = Models(_designer(DISCOUNT), author)

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    (task,) = _tasks(db, ready_run)
    assert _reload(db, ready_run).status is RunStatus.STOPPED
    assert task.status is TaskStatus.SKIPPED
    assert author.remaining == 1


# --- one worker at a time, and carrying on after one dies ---------------------------


def test_a_run_can_be_claimed_once(session_factory, db, ready_run):
    """Two workers given the same job: the second finds nothing to take."""
    assert claim(db, ready_run.id, "worker-1") is True
    assert claim(db, ready_run.id, "worker-2") is False
    assert _reload(db, ready_run).worker == "worker-1"


def test_a_run_that_is_not_queued_is_left_alone(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """A run stopped before it started: the job arrives and does nothing."""
    db.execute(
        update(Run).where(Run.id == ready_run.id).values(status=RunStatus.STOPPED)
    )
    db.commit()
    designer = _designer(DISCOUNT)

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(tmp_path, shop_repo, Models(designer, FakeLLM([]))),
    )

    assert _reload(db, ready_run).status is RunStatus.STOPPED
    assert designer.requests == []
    assert _kinds(db, ready_run) == []


class _Died(BaseException):
    """Stands in for a worker process ending in the middle of a run."""


def _die_on(request_number: int):
    def before(request: int) -> None:
        if request == request_number:
            raise _Died

    return before


def test_a_resumed_run_does_not_propose_again_or_rebuild_what_is_finished(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The worker dies while building the second task. The run is sent again:
    the designer is not asked a second time, the finished task is left as it
    is, and only the unfinished one is built.
    """
    first_models = Models(
        _designer(DISCOUNT, COUNT), _Hook([DISCOUNT_ANSWER], _die_on(2))
    )
    with pytest.raises(_Died):
        runs.run_generation(
            session_factory,
            ready_run.id,
            WORKER,
            _deps(tmp_path, shop_repo, first_models, passthrough=(_Died,)),
        )
    stuck = _reload(db, ready_run)
    kept_at = _tasks(db, ready_run)[0].finished_at
    assert stuck.status is RunStatus.RUNNING
    assert [t.status for t in _tasks(db, ready_run)] == [
        TaskStatus.ACCEPTED,
        TaskStatus.BUILDING,
    ]

    sent: list = []
    recover_stale(
        db, 60, 120, 3, sent.append, now=datetime.now(UTC) + timedelta(minutes=5)
    )
    assert sent == [ready_run.id]

    # A designer with no answers: asking it would be an error.
    second_models = Models(FakeLLM([]), FakeLLM([COUNT_ANSWER]))
    runs.run_generation(
        session_factory,
        ready_run.id,
        "worker-2",
        _deps(tmp_path, shop_repo, second_models),
    )

    run = _reload(db, ready_run)
    first, second = _tasks(db, ready_run)
    assert (run.status, run.attempts, run.worker) == (
        RunStatus.COMPLETED,
        2,
        "worker-2",
    )
    assert (first.status, second.status) == (TaskStatus.ACCEPTED, TaskStatus.ACCEPTED)
    assert first.finished_at == kept_at
    assert second_models.designer.requests == []
    assert run.proposed == 2
    kinds = _kinds(db, ready_run)
    assert kinds.count("proposals_selected") == 1
    assert kinds.count("run_started") == 2


def test_a_resumed_run_clears_the_folder_a_killed_worker_left_behind(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Mirrors a real failure: a worker was killed during a run, so it never
    removed its work folder, and the resumed run's clone was refused because
    the destination already existed. A killed process runs no clean-up, which
    the simulated death above does not reproduce, so the folder is left here
    by hand, with a clone in it.
    """
    left = tmp_path / "sandbox" / f"run-{ready_run.id}" / "shop"
    left.mkdir(parents=True)
    (left / "half-cloned").write_text("left by a killed worker")

    def strict_clone(address: str, dest: Path, credential=None) -> None:
        # As git does: refuse a destination that exists and is not empty.
        assert not dest.exists(), f"destination path {dest} already exists"
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(tmp_path, shop_repo, models, clone=strict_clone),
    )

    run = _reload(db, ready_run)
    assert (run.status, run.error) == (RunStatus.COMPLETED, None)
    assert list((tmp_path / "sandbox").iterdir()) == []


def test_usage_from_before_a_resume_is_added_to_usage_after_it(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The clients count from when a worker made them, so what an earlier
    start recorded is added, not replaced.
    """
    first_models = Models(
        _designer(DISCOUNT, COUNT), _Hook([DISCOUNT_ANSWER], _die_on(2))
    )
    with pytest.raises(_Died):
        runs.run_generation(
            session_factory,
            ready_run.id,
            WORKER,
            _deps(tmp_path, shop_repo, first_models, passthrough=(_Died,)),
        )
    assert _reload(db, ready_run).models["author"]["requests"] == 1
    recover_stale(
        db, 60, 120, 3, lambda _: None, now=datetime.now(UTC) + timedelta(minutes=5)
    )

    runs.run_generation(
        session_factory,
        ready_run.id,
        "worker-2",
        _deps(tmp_path, shop_repo, Models(FakeLLM([]), FakeLLM([COUNT_ANSWER]))),
    )

    recorded = _reload(db, ready_run).models
    assert recorded["author"]["requests"] == 2
    assert recorded["designer"]["requests"] == 1


def test_a_worker_that_lost_its_run_cannot_write_to_it(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The run is taken back and given to another worker while the first is
    still building. The first worker's result is dropped, not written over
    what the second has.
    """

    def lose_the_run(request: int) -> None:
        with session_factory() as other:
            other.execute(
                update(Run).where(Run.id == ready_run.id).values(worker="worker-2")
            )
            other.commit()

    models = Models(_designer(DISCOUNT), _Hook([DISCOUNT_ANSWER], lose_the_run))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )

    run = _reload(db, ready_run)
    (task,) = _tasks(db, ready_run)
    assert (run.status, run.worker) == (RunStatus.RUNNING, "worker-2")
    assert task.status is TaskStatus.BUILDING
    assert "task_accepted" not in _kinds(db, ready_run)


# --- the scheduler ------------------------------------------------------------------


def _running(db: DbSession, run: Run, **values) -> None:
    db.execute(
        update(Run)
        .where(Run.id == run.id)
        .values(
            **{
                "status": RunStatus.RUNNING,
                "worker": WORKER,
                "attempts": 1,
                "stage": "build",
                "heartbeat_at": datetime.now(UTC),
                **values,
            }
        )
    )
    db.add(
        Task(
            workspace_id=run.workspace_id,
            run_id=run.id,
            repository_id=run.repository_id,
            position=1,
            slug="001-x",
            title="x",
            type="feature",
            size="small",
            area="a",
            spec=DISCOUNT.model_dump(mode="json"),
            status=TaskStatus.BUILDING,
        )
    )
    db.commit()


def test_a_run_with_a_recent_heartbeat_is_left_alone(session_factory, db, ready_run):
    """A busy run is not a dead one."""
    _running(db, ready_run)
    sent: list = []

    assert recover_stale(db, 60, 120, 3, sent.append) == (0, 0)
    assert _reload(db, ready_run).status is RunStatus.RUNNING


def test_a_run_started_too_many_times_is_failed_keeping_its_record(
    session_factory, db, ready_run
):
    """After the last allowed start the run is ended, its undecided tasks are
    skipped, and it says why.
    """
    _running(db, ready_run, attempts=3)
    later = datetime.now(UTC) + timedelta(minutes=5)

    assert recover_stale(db, 60, 120, 3, lambda _: None, now=later) == (0, 1)

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "build")
    assert "stopped, 3 times" in run.error
    assert _tasks(db, ready_run)[0].status is TaskStatus.SKIPPED
    assert _kinds(db, ready_run) == ["run_failed"]


def test_a_run_being_stopped_when_its_worker_died_is_stopped(
    session_factory, db, ready_run
):
    """Nobody is left to notice the request, so the scheduler ends it."""
    _running(db, ready_run)
    db.execute(
        update(Run).where(Run.id == ready_run.id).values(status=RunStatus.STOPPING)
    )
    db.commit()
    later = datetime.now(UTC) + timedelta(minutes=5)

    assert recover_stale(db, 60, 120, 3, lambda _: None, now=later) == (0, 1)

    assert _reload(db, ready_run).status is RunStatus.STOPPED
    assert _tasks(db, ready_run)[0].status is TaskStatus.SKIPPED


def test_a_queued_run_nobody_picked_up_is_sent_again(session_factory, db, ready_run):
    """The queue was down when it was started, say. Sending twice is harmless."""
    sent: list = []
    later = datetime.now(UTC) + timedelta(minutes=5)

    assert recover_stale(db, 60, 120, 3, sent.append, now=later) == (1, 0)
    assert sent == [ready_run.id]
    assert _reload(db, ready_run).status is RunStatus.QUEUED


def test_a_run_past_its_time_limit_is_failed_keeping_what_was_accepted(
    session_factory, db, ready_run
):
    """The job runner's signal: the run is ended, saying why."""
    _running(db, ready_run)

    runs.time_limit_reached(session_factory, ready_run.id, WORKER, 6 * 3600)

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "build")
    assert "longer than 6 hours" in run.error
    assert _tasks(db, ready_run)[0].status is TaskStatus.SKIPPED


def test_the_time_limit_of_a_run_that_is_not_ours_changes_nothing(
    session_factory, db, ready_run
):
    """The signal reaches a worker that has already lost the run."""
    _running(db, ready_run)

    runs.time_limit_reached(session_factory, ready_run.id, "someone-else", 6 * 3600)

    assert _reload(db, ready_run).status is RunStatus.RUNNING


# --- the duplicate threshold comes from the run's record ---------------------------


@pytest.mark.parametrize(
    "recorded, expected", [({"duplicate_percent": 35}, 0.35), ({}, 0.6)]
)
def test_a_run_drops_duplicates_at_the_threshold_it_recorded(
    session_factory, db, ready_run, shop_repo, tmp_path, monkeypatch, recorded, expected
):
    """The workspace's threshold when the run started is what the engine is
    given. A run made before it could be set has none and keeps the
    engine's.
    """
    from sqlalchemy import update

    db.execute(
        update(Run)
        .where(Run.id == ready_run.id)
        .values(settings={**ready_run.settings, **recorded})
    )
    db.commit()
    seen: list[float] = []
    real = runs.select_specs

    def watching(candidates, checkout, count, threshold, *rest):
        seen.append(threshold)
        return real(candidates, checkout, count, threshold, *rest)

    monkeypatch.setattr(runs, "select_specs", watching)

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(
            tmp_path, shop_repo, Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
        ),
    )

    assert seen == [expected]
    assert _reload(db, ready_run).status is RunStatus.COMPLETED


# --- a run that ends tells people ----------------------------------------------------


def _people(db: DbSession, run: Run) -> dict[str, uuid.UUID]:
    """A starter and another editor in the run's workspace."""
    from task_factory.dal.models import Membership, Role, User

    ids = {}
    for name, role in (("ada", Role.OWNER), ("edith", Role.EDITOR)):
        user = User(email=f"{name}@example.com", name=name.title(), password_hash="x")
        db.add(user)
        db.flush()
        db.add(Membership(user_id=user.id, workspace_id=run.workspace_id, role=role))
        ids[name] = user.id
    db.execute(update(Run).where(Run.id == run.id).values(started_by=ids["ada"]))
    db.commit()
    return ids


def _told(db: DbSession) -> list[tuple[uuid.UUID, str, str]]:
    from task_factory.dal.models import Notification

    db.expire_all()
    return sorted(
        (n.user_id, n.kind, n.title) for n in db.scalars(select(Notification))
    )


def test_a_run_that_completes_tells_its_starter_and_the_other_reviewers(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """NTF-01. Written with the run's end: the starter learns how it went,
    and the other editor that a task is waiting.
    """
    people = _people(db, ready_run)

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(
            tmp_path, shop_repo, Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
        ),
    )

    assert _reload(db, ready_run).status is RunStatus.COMPLETED
    assert _told(db) == sorted(
        [
            (people["ada"], "run_ended", "Run finished: 1 of 1 task accepted"),
            (people["edith"], "review_waiting", "1 task is waiting for review"),
        ]
    )


def test_a_run_that_fails_tells_its_starter_and_nobody_else(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Nothing was accepted, so nothing waits for review."""
    people = _people(db, ready_run)
    refusing = Models(FakeLLM([LLMError("the model refused")]), FakeLLM([]))

    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, refusing)
    )

    assert _reload(db, ready_run).status is RunStatus.FAILED
    assert _told(db) == [
        (people["ada"], "run_ended", "Run failed: 0 tasks accepted before it failed")
    ]


def test_a_run_given_up_on_by_the_scheduler_tells_its_starter(db, ready_run):
    """The worker died too often. The run is failed by the scheduler, which
    tells whoever started it, in the same transaction.
    """
    people = _people(db, ready_run)
    db.execute(
        update(Run)
        .where(Run.id == ready_run.id)
        .values(
            status=RunStatus.RUNNING,
            worker="gone",
            attempts=3,
            heartbeat_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    db.commit()

    runs.recover_stale(db, 60, 60, 3, lambda run_id: None)

    assert _reload(db, ready_run).status is RunStatus.FAILED
    assert [(who, kind) for who, kind, _ in _told(db)] == [(people["ada"], "run_ended")]


# --- what a run cost ---------------------------------------------------------------


class _Metered(FakeLLM):
    """A scripted model that reports tokens: 1,000 in and 100 out for each
    request it has answered.
    """

    def __init__(self, answers, model: str = "metered") -> None:
        super().__init__(answers)
        self.model = model

    def describe(self):
        made = len(self.requests)
        return {
            "provider": "fake",
            "model": self.model,
            "requests": made,
            "input_tokens": 1000 * made,
            "output_tokens": 100 * made,
        }


def _lines(db: DbSession, run: Run) -> list[UsageLine]:
    db.expire_all()
    return list(
        db.scalars(
            select(UsageLine)
            .where(UsageLine.run_id == run.id)
            .order_by(UsageLine.agent, UsageLine.at)
        )
    )


def test_what_a_run_used_goes_to_the_ledger_with_its_cost_and_is_counted_once(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Two tasks, so the usage is stored several times. The lines of each
    agent add up to exactly what the run records, and the cost is those
    tokens at the price in force: 3 in and 15 out for a million.
    """
    author = _Metered([DISCOUNT_ANSWER, COUNT_ANSWER], "writes")
    models = Models(
        _Metered([TaskSpecList(tasks=[DISCOUNT, COUNT])], "designs"), author
    )
    price = Price(Decimal("3"), Decimal("15"))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(tmp_path, shop_repo, models, server_prices={"author": price}),
    )

    run = _reload(db, ready_run)
    lines = _lines(db, ready_run)
    by_agent = {
        agent: [line for line in lines if line.agent == agent]
        for agent in ("author", "designer")
    }
    assert run.status is RunStatus.COMPLETED
    for agent, mine in by_agent.items():
        assert (
            sum(line.input_tokens for line in mine) == run.models[agent]["input_tokens"]
        )
        assert sum(line.requests for line in mine) == run.models[agent]["requests"]
    # One line for each task the author wrote: its usage was stored twice.
    assert [line.input_tokens for line in by_agent["author"]] == [1000, 1000]
    assert [line.cost for line in by_agent["author"]] == [Decimal("0.0045")] * 2
    assert {line.model for line in by_agent["author"]} == {"writes"}
    assert {(line.price_input, line.price_output) for line in by_agent["author"]} == {
        (Decimal("3"), Decimal("15"))
    }
    # The designer's model has no price: its tokens are kept, its cost unknown.
    (designed,) = by_agent["designer"]
    assert (designed.input_tokens, designed.output_tokens) == (1000, 100)
    assert designed.cost is None and designed.price_input is None
    assert {line.kind for line in lines} == {"run"}
    assert {line.repository_name for line in lines} == {"shop"}
    assert {line.repository_id for line in lines} == {run.repository_id}


def test_a_run_that_fails_still_records_what_it_used(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The designer was asked and paid for, then answered nothing usable.
    The run fails; the request is on the run and in the ledger.
    """
    designer = _Metered([LLMError("the model returned nothing usable")])
    models = Models(designer, FakeLLM([]))
    price = Price(Decimal("1"), Decimal("1"))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(tmp_path, shop_repo, models, server_prices={"designer": price}),
    )

    run = _reload(db, ready_run)
    (line,) = _lines(db, ready_run)
    assert run.status is RunStatus.FAILED
    assert run.models["designer"]["requests"] == 1
    assert (line.agent, line.requests, line.input_tokens) == ("designer", 1, 1000)
    assert line.cost == Decimal("0.0011")


def test_a_model_that_reports_no_tokens_has_a_line_with_no_cost(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Unknown is not nought, even with a price: the requests are recorded,
    the tokens and the cost are not known.
    """
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    price = Price(Decimal("3"), Decimal("15"))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _deps(
            tmp_path,
            shop_repo,
            models,
            server_prices={"author": price, "designer": price},
        ),
    )

    lines = _lines(db, ready_run)
    assert sorted(line.agent for line in lines) == ["author", "designer"]
    assert all(line.requests == 1 for line in lines)
    assert all(line.input_tokens is None and line.cost is None for line in lines)


# --- a task as a SWE-bench style record --------------------------------------------


def test_a_record_is_enough_to_reproduce_its_task(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The claim behind the export (docs/PLATFORM_SLICES.md, P12), tested end
    to end: a task accepted by a real run, written as a record, and worked
    through by hand as the download's README says. On a fresh clone at the
    base commit, with the test patch applied, none of the tests that must
    start to pass passes; with the patch applied too, every one of them and
    every test that must keep passing passes.
    """
    from task_factory.dal.models import TaskRevision
    from task_factory.utils import swe_bench

    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    runs.run_generation(
        session_factory, ready_run.id, WORKER, _deps(tmp_path, shop_repo, models)
    )
    (task,) = _tasks(db, ready_run)
    revision = db.scalars(
        select(TaskRevision).where(TaskRevision.task_id == task.id)
    ).one()
    made = swe_bench.record(
        swe_bench.Item(
            task_id=str(task.id),
            revision=revision.number,
            title=task.title,
            created_at=revision.created_at,
            files=revision.package,
        )
    )
    fail_to_pass = json.loads(made["FAIL_TO_PASS"])
    pass_to_pass = json.loads(made["PASS_TO_PASS"])
    ours = made["task_factory"]

    clone = tmp_path / "by-hand"
    subprocess.run(["git", "clone", "-q", str(shop_repo), str(clone)], check=True)
    subprocess.run(
        ["git", "checkout", "-q", made["base_commit"]], cwd=clone, check=True
    )

    def apply(name: str) -> None:
        patch = tmp_path / f"{name}.diff"
        patch.write_text(made[name], encoding="utf-8")
        subprocess.run(["git", "apply", str(patch)], cwd=clone, check=True)

    runner = LocalRunner()
    apply("test_patch")
    before = runner.run_tests(clone, "", ours["test_cmd"], ours["test_files"])
    apply("patch")
    after = runner.run_tests(clone, "", ours["test_cmd"])

    assert fail_to_pass and pass_to_pass
    assert [n for n in fail_to_pass if before.outcomes.get(n) == "passed"] == []
    assert {
        n: after.outcomes.get(n) for n in fail_to_pass + pass_to_pass
    } == dict.fromkeys(fail_to_pass + pass_to_pass, "passed")
    # The record's test files are exactly the ones the test patch added.
    assert all((clone / path).is_file() for path in ours["test_files"])
