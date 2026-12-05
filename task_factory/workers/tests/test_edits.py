"""Tests for validating an edit of a task.

A task is first accepted by a real run (scripted models, the local runner, a
small repository), then edited. The edit is validated by the real engine, so
these show the whole path: a person's change, the same six checks, and either
a new revision or the task left as it was.
"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    EditStatus,
    ReviewStatus,
    RevisionOrigin,
    Task,
    TaskEdit,
    TaskRevision,
    User,
)
from task_factory.dal.revisions import add_revision
from task_factory.engine import pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.llm import FakeLLM
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.package import read_package
from task_factory.utils import task_package
from task_factory.utils.git_address import CloneFailed
from task_factory.utils.task_package import zip_package
from task_factory.workers import edits, runs
from task_factory.workers.edits import EditDeps, claim, recover_stale, run_edit
from task_factory.workers.tests.test_runs import (
    DISCOUNT,
    DISCOUNT_ANSWER,
    WORKER,
    Models,
    _designer,
)
from task_factory.workers.tests.test_runs import _deps as _run_deps

TOOTHLESS = (
    "from shop.cart import total\n\n\n"
    "def test_total_again():\n    assert total([5]) == 5\n"
)
TEST_PATH = "tests/test_discount.py"


@pytest.fixture
def accepted(session_factory, db, ready_run, shop_repo, tmp_path) -> Task:
    """A task a run accepted, at revision 1."""
    models = Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))
    runs.run_generation(
        session_factory, ready_run.id, WORKER, _run_deps(tmp_path, shop_repo, models)
    )
    db.expire_all()
    return db.scalars(select(Task).where(Task.run_id == ready_run.id)).one()


@pytest.fixture
def editor(db: DbSession) -> User:
    user = User(email="edith@example.com", name="Edith", password_hash="x")
    db.add(user)
    db.commit()
    return user


def _deps(tmp_path: Path, shop_repo: Path, **changes) -> EditDeps:
    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    values = {
        "clone": clone,
        "runner": LocalRunner(),
        "work_dir": tmp_path / "edit-sandbox",
        # Longer than any test: the shared test connection must not be used
        # from the heartbeat thread.
        "heartbeat_s": 3600,
    }
    return EditDeps(**{**values, **changes})


def _edit(db: DbSession, task: Task, user: User | None = None, **changes) -> TaskEdit:
    """An edit of the task's current revision, as the API stores it: what the
    revision holds, with `changes` applied.
    """
    view = task_package.read(task.package)
    edit = TaskEdit(
        workspace_id=task.workspace_id,
        task_id=task.id,
        based_on=task.current_revision,
        instruction=changes.get("instruction", view.instruction),
        patch=changes.get("patch", view.patch),
        tests=changes.get("tests", dict(view.tests)),
        status=EditStatus.QUEUED,
        created_by=user.id if user else None,
    )
    db.add(edit)
    db.commit()
    return edit


def _reload(db: DbSession, row):
    db.expire_all()
    return db.get(type(row), row.id)


def _revisions(db: DbSession, task: Task) -> list[TaskRevision]:
    db.expire_all()
    return list(
        db.scalars(
            select(TaskRevision)
            .where(TaskRevision.task_id == task.id)
            .order_by(TaskRevision.number)
        )
    )


# --- an edit that passes -------------------------------------------------------------


def test_an_edit_that_passes_becomes_the_next_revision_awaiting_review(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """TSK-03, TSK-04. The requirement is reworded. The same six checks pass,
    so the edit becomes revision 2, by its author, and the task awaits
    review again. Revision 1 is untouched.
    """
    first = dict(accepted.package)
    edit = _edit(
        db, accepted, editor, instruction="Add `apply_discount`. Reworded by hand.\n"
    )

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    edit = _reload(db, edit)
    task = _reload(db, accepted)
    one, two = _revisions(db, accepted)
    assert (edit.status, edit.revision, edit.error) == (EditStatus.VALID, 2, None)
    assert edit.finished_at and edit.attempts == 1
    assert (task.current_revision, task.review_status) == (2, ReviewStatus.AWAITING)
    assert (two.origin, two.created_by) == (RevisionOrigin.EDIT, editor.id)
    assert two.package["instruction.md"] == "Add `apply_discount`. Reworded by hand.\n"
    assert two.package["solution/patch.diff"] == first["solution/patch.diff"]
    assert one.package == first
    assert task.package == two.package


def test_the_six_hard_checks_are_what_passed_and_no_model_is_claimed(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """The edit's checks are the six that decide. The new evidence says the
    package was edited and from which revision, names no model and no
    person, and has no blind solve: a check that was not run is absent,
    never shown as passed.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    edit = _reload(db, edit)
    evidence = json.loads(_revisions(db, accepted)[1].package["evidence.json"])
    names = [check["name"] for check in edit.checks]
    assert sorted(names) == [
        "existing_tests_still_pass",
        "instruction_has_no_solution_code",
        "new_tests_fail_without_patch",
        "new_tests_pass_with_patch",
        "new_tests_stable_across_runs",
        "patch_applies",
    ]
    assert all(check["passed"] and check["hard"] for check in edit.checks)
    assert evidence["provenance"] == {"origin": "edit", "based_on": 1}
    assert evidence["models"] == {}
    assert "blind_solve" not in [check["name"] for check in evidence["checks"]]
    assert "edith" not in json.dumps(evidence).lower()
    assert evidence["repository"]["source"] == "https://github.com/acme/shop"


def test_partial_patch_runs_on_an_edit_when_the_run_had_it_on(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """It needs no model, so an edited revision keeps it. It is advisory:
    recorded after the six, and not one of them.
    """
    from task_factory.dal.models import Run

    run = db.get(Run, accepted.run_id)
    db.execute(
        update(Run)
        .where(Run.id == run.id)
        .values(settings={**run.settings, "partial_patch": True})
    )
    db.commit()
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    checks = _reload(db, edit).checks
    partial = [check for check in checks if check["name"] == "partial_patch"]
    assert len(checks) == 7
    assert len(partial) == 1 and partial[0]["hard"] is False


def test_editing_an_approved_task_makes_it_await_review_again(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """What was approved is revision 1. Revision 2 is something else, and
    nobody has read it.
    """
    db.execute(
        update(Task)
        .where(Task.id == accepted.id)
        .values(review_status=ReviewStatus.APPROVED)
    )
    db.commit()
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    assert _reload(db, accepted).review_status is ReviewStatus.AWAITING


def test_a_revision_made_from_an_edit_is_a_package_the_engine_accepts(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """The edited revision, zipped as the API zips it and unpacked, passes
    all six hard checks again from its own contents.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded by hand.\n")
    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))
    package_files = _revisions(db, accepted)[1].package

    unpacked = tmp_path / "download"
    zipfile.ZipFile(io.BytesIO(zip_package(package_files))).extractall(unpacked)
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

    assert package.instruction == "Reworded by hand.\n"
    assert result.accepted, [c.detail for c in result.failures()]


# --- an edit that does not pass -------------------------------------------------------


def test_an_edit_that_weakens_the_tests_is_refused_and_the_task_is_unchanged(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """The tests are replaced by ones that pass with or without the patch.
    The edit is invalid, names the check, keeps the end of the output, and
    never becomes a revision: nobody can edit a task into being valid.
    """
    before = dict(accepted.package)
    edit = _edit(db, accepted, editor, tests={TEST_PATH: TOOTHLESS})

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    edit = _reload(db, edit)
    task = _reload(db, accepted)
    failed = [check["name"] for check in edit.checks if not check["passed"]]
    assert (edit.status, edit.revision) == (EditStatus.INVALID, None)
    assert failed == ["new_tests_fail_without_patch"]
    assert edit.log_tail and "passed" in edit.log_tail
    assert len(_revisions(db, accepted)) == 1
    assert (task.current_revision, task.review_status) == (1, ReviewStatus.AWAITING)
    assert task.package == before


def test_a_patch_that_does_not_apply_fails_the_first_check(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """A hand-edited diff with a wrong line is the likely mistake. It fails
    `patch_applies`, the only check that can be made, and no test is run.
    """
    broken = accepted.package["solution/patch.diff"].replace(
        "    return sum(prices)", "    return a_line_that_is_not_there"
    )
    edit = _edit(db, accepted, editor, patch=broken)

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    edit = _reload(db, edit)
    assert edit.status is EditStatus.INVALID
    assert [(c["name"], c["passed"]) for c in edit.checks] == [("patch_applies", False)]
    assert _reload(db, accepted).current_revision == 1


def test_an_approved_task_stays_approved_when_an_edit_of_it_fails(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """A failed edit changes nothing, including what was decided."""
    db.execute(
        update(Task)
        .where(Task.id == accepted.id)
        .values(review_status=ReviewStatus.APPROVED)
    )
    db.commit()
    edit = _edit(db, accepted, editor, tests={TEST_PATH: TOOTHLESS})

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    assert _reload(db, accepted).review_status is ReviewStatus.APPROVED


# --- an edit that cannot be validated -------------------------------------------------


def test_an_edit_whose_repository_cannot_be_cloned_fails_saying_why(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """Not invalid: nothing was found out about the edit. It can be
    submitted again.
    """

    def refused(address, dest, credential=None):
        raise CloneFailed("The repository could not be cloned. Git said: not found")

    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    run_edit(
        session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo, clone=refused)
    )

    edit = _reload(db, edit)
    assert edit.status is EditStatus.FAILED
    assert "could not be cloned" in edit.error
    assert edit.checks is None
    assert _reload(db, accepted).current_revision == 1


def test_an_unexpected_error_is_recorded_without_its_text(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """A bug's message can hold internals."""

    def broken(address, dest, credential=None):
        raise KeyError("secret-internal-detail")

    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo, clone=broken))

    edit = _reload(db, edit)
    assert edit.status is EditStatus.FAILED
    assert "secret-internal-detail" not in edit.error
    assert "unexpected error" in edit.error


def test_an_edit_is_not_applied_if_the_task_changed_while_it_was_validated(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """What was validated was an edit of revision 1. If the task has moved to
    another revision by the time validation ends, the edit is not applied
    on top of something nobody validated it against.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    def clone_and_move_on(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)
        with session_factory() as other:
            task = other.get(Task, accepted.id)
            add_revision(other, task.id, task.workspace_id, dict(task.package))
            other.commit()

    run_edit(
        session_factory,
        edit.id,
        WORKER,
        _deps(tmp_path, shop_repo, clone=clone_and_move_on),
    )

    edit = _reload(db, edit)
    assert edit.status is EditStatus.FAILED
    assert "changed while the edit was being validated" in edit.error
    assert [r.origin for r in _revisions(db, accepted)] == [
        RevisionOrigin.GENERATED,
        RevisionOrigin.GENERATED,
    ]


def test_the_work_folder_is_removed_and_a_leftover_one_does_not_stop_a_retry(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """A killed worker runs no clean-up (found with a real run, slice P3), so
    its folder is left here by hand, with a clone in it.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")
    left = tmp_path / "edit-sandbox" / f"edit-{edit.id}" / "shop"
    left.mkdir(parents=True)
    (left / "half-cloned").write_text("left by a killed worker")

    def strict_clone(address: str, dest: Path, credential=None) -> None:
        assert not dest.exists(), f"destination path {dest} already exists"
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    run_edit(
        session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo, clone=strict_clone)
    )

    assert _reload(db, edit).status is EditStatus.VALID
    assert list((tmp_path / "edit-sandbox").iterdir()) == []


# --- one worker at a time -------------------------------------------------------------


def test_an_edit_can_be_claimed_once(session_factory, db, accepted, editor):
    """Two workers given the same job: the second finds nothing to take."""
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    assert claim(db, edit.id, "worker-1") is True
    assert claim(db, edit.id, "worker-2") is False
    assert _reload(db, edit).worker == "worker-1"


def test_a_worker_that_lost_its_edit_cannot_make_it_a_revision(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """The edit is taken back and given to another worker while the first is
    still validating. The first worker's result is dropped: no revision is
    added by a worker that no longer has the edit.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")

    def clone_and_lose_it(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)
        with session_factory() as other:
            other.execute(
                update(TaskEdit).where(TaskEdit.id == edit.id).values(worker="worker-2")
            )
            other.commit()

    run_edit(
        session_factory,
        edit.id,
        WORKER,
        _deps(tmp_path, shop_repo, clone=clone_and_lose_it),
    )

    edit = _reload(db, edit)
    assert (edit.status, edit.worker) == (EditStatus.RUNNING, "worker-2")
    assert len(_revisions(db, accepted)) == 1
    assert _reload(db, accepted).current_revision == 1


def _running(db: DbSession, edit: TaskEdit, **values) -> None:
    db.execute(
        update(TaskEdit)
        .where(TaskEdit.id == edit.id)
        .values(
            **{
                "status": EditStatus.RUNNING,
                "worker": WORKER,
                "attempts": 1,
                "heartbeat_at": datetime.now(UTC),
                **values,
            }
        )
    )
    db.commit()


def test_a_stale_edit_is_sent_again_and_then_given_up_on(
    session_factory, db, accepted, editor
):
    """As for checks: queued again until it has been started three times,
    then failed, saying why. A recent heartbeat is left alone.
    """
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")
    _running(db, edit)
    later = datetime.now(UTC) + timedelta(minutes=5)
    sent: list = []

    assert recover_stale(db, 60, 120, 3, sent.append) == (0, 0)
    assert recover_stale(db, 60, 120, 3, sent.append, now=later) == (1, 0)
    assert (sent, _reload(db, edit).status) == ([edit.id], EditStatus.QUEUED)

    _running(db, edit, attempts=3)
    assert recover_stale(db, 60, 120, 3, sent.append, now=later) == (0, 1)
    edit = _reload(db, edit)
    assert edit.status is EditStatus.FAILED
    assert "stopped, 3 times" in edit.error


def test_a_queued_edit_nobody_picked_up_is_sent_again(
    session_factory, db, accepted, editor
):
    """The queue was down when it was submitted, say."""
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")
    sent: list = []
    later = datetime.now(UTC) + timedelta(minutes=5)

    assert recover_stale(db, 60, 120, 3, sent.append, now=later) == (1, 0)
    assert sent == [edit.id]


def test_an_edit_past_its_time_limit_is_failed(session_factory, db, accepted, editor):
    """The job runner's signal. Another worker's edit is not touched."""
    edit = _edit(db, accepted, editor, instruction="Reworded.\n")
    _running(db, edit)

    edits.time_limit_reached(session_factory, edit.id, "someone-else", 1800)
    assert _reload(db, edit).status is EditStatus.RUNNING

    edits.time_limit_reached(session_factory, edit.id, WORKER, 1800)
    edit = _reload(db, edit)
    assert edit.status is EditStatus.FAILED
    assert "longer than 30 minutes" in edit.error


# --- an edit that ends tells whoever made it -----------------------------------------


def _member(db: DbSession, task: Task, user: User) -> None:
    from task_factory.dal.models import Membership, Role

    db.add(
        Membership(user_id=user.id, workspace_id=task.workspace_id, role=Role.EDITOR)
    )
    db.commit()


def _told(db: DbSession, user: User) -> list[tuple[str, str, str]]:
    from task_factory.dal.models import Notification

    db.expire_all()
    return [
        (n.kind, n.title, n.link)
        for n in db.scalars(select(Notification).where(Notification.user_id == user.id))
    ]


def test_an_edit_that_passes_tells_its_author_which_revision_it_became(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """NTF-01. An edit is validated in the background, so its author is
    told how it ended.
    """
    _member(db, accepted, editor)
    edit = _edit(db, accepted, editor, instruction="Add `apply_discount`. Reworded.\n")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    assert _told(db, editor) == [
        (
            "edit_ended",
            "Your edit passed and is now revision 2",
            f"/tasks/{accepted.id}",
        )
    ]


def test_an_edit_that_fails_a_check_tells_its_author_the_task_is_unchanged(
    session_factory, db, accepted, editor, shop_repo, tmp_path
):
    """The patch is emptied, so the new tests no longer pass."""
    _member(db, accepted, editor)
    edit = _edit(db, accepted, editor, patch="")

    run_edit(session_factory, edit.id, WORKER, _deps(tmp_path, shop_repo))

    assert _reload(db, edit).status is not EditStatus.VALID
    ((kind, title, _),) = _told(db, editor)
    assert kind == "edit_ended"
    assert title in (
        "Your edit did not pass the checks",
        "Your edit could not be validated",
    )
