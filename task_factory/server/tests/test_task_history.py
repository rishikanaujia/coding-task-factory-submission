"""Tests for editing a task and for its history: submitting an edit, reading
what validating it found, listing and reading revisions, comparing two, and
restoring one.

The worker is not involved. Where a test needs an edit that has been
validated, it writes what a worker would have written; that the worker
validates an edit correctly is tested in `workers/tests/test_edits.py`.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    EditStatus,
    ReviewStatus,
    RevisionOrigin,
    Role,
    TaskEdit,
    TaskRevision,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import (
    PATCH,
    _base,
    _evidence,
    _package,
    _run,
    _task,
)

TEST_PATH = "tests/test_discount.py"
TEST_BODY = "def test_a():\n    assert True\n"
INSTRUCTION = "# Add discounts\n\nReduce an amount by a percentage.\n"


def _body(**changes) -> dict:
    """An edit of the default task: everything as it is, with `changes`."""
    body = {
        "based_on": 1,
        "instruction": INSTRUCTION,
        "patch": PATCH,
        "tests": [{"path": TEST_PATH, "content": TEST_BODY}],
    }
    return {**body, **changes}


def _submit(client, workspace, task, **changes):
    return client.post(f"{_base(workspace)}/{task.id}/edits", json=_body(**changes))


def _edits(db: DbSession) -> list[TaskEdit]:
    db.expire_all()
    return list(db.scalars(select(TaskEdit).order_by(TaskEdit.queued_at)))


def _finish(db: DbSession, edit_id: str, status: EditStatus, **values) -> None:
    """Mark an edit finished, as a worker would."""
    edit = db.get(TaskEdit, uuid.UUID(edit_id))
    edit.status = status
    for name, value in values.items():
        setattr(edit, name, value)
    db.flush()


# --- submitting an edit --------------------------------------------------------------


def test_submitting_an_edit_stores_it_and_sends_one_job(signed_in, owner, jobs, db):
    """202 and queued. The task itself is not changed: only a worker's
    validation can do that.
    """
    task = _task(db, _run(db, owner[1]), review=ReviewStatus.APPROVED)

    response = _submit(signed_in, owner[1], task, instruction="Reworded.\n")

    body = response.json()
    (edit,) = _edits(db)
    assert response.status_code == 202, response.text
    assert (body["status"], body["based_on"], body["revision"]) == ("queued", 1, None)
    assert body["instruction"] == "Reworded.\n"
    assert body["patch"] == PATCH
    assert body["tests"] == [{"path": TEST_PATH, "content": TEST_BODY}]
    assert body["by"] == {"id": str(owner[0].id), "name": "Ada"}
    assert body["checks"] == [] and body["log_tail"] is None
    assert jobs.edits == [edit.id]
    assert edit.created_by == owner[0].id
    db.refresh(task)
    assert (task.current_revision, task.review_status) == (1, ReviewStatus.APPROVED)
    assert db.scalars(select(TaskRevision)).one().number == 1


def test_the_job_is_sent_only_after_the_edit_is_committed(
    signed_in, owner, jobs, db, monkeypatch
):
    """A worker that received the job sooner would not find the row."""
    task = _task(db, _run(db, owner[1]))
    order: list[str] = []
    commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (order.append("commit"), commit())[1])
    monkeypatch.setattr(jobs, "validate_edit", lambda edit_id: order.append("send"))

    _submit(signed_in, owner[1], task, instruction="Reworded.\n")

    assert order.index("commit") < order.index("send")


def test_an_edit_of_a_revision_that_is_no_longer_current_is_refused(
    signed_in, owner, jobs, db
):
    """The page was opened on revision 1 and the task has moved on. The edit
    would silently undo what changed in between.
    """
    task = _task(db, _run(db, owner[1]))
    add_revision(db, task.id, task.workspace_id, _package())
    db.flush()

    response = _submit(signed_in, owner[1], task, instruction="Reworded.\n")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "revision_changed"
    assert jobs.edits == [] and _edits(db) == []


@pytest.mark.parametrize("status", [EditStatus.QUEUED, EditStatus.RUNNING])
def test_a_task_has_one_edit_in_progress_at_a_time(signed_in, owner, jobs, db, status):
    """A second is refused while the first is being validated, and allowed
    once it has finished, whatever it found.
    """
    task = _task(db, _run(db, owner[1]))
    first = _submit(signed_in, owner[1], task, instruction="First.\n").json()["id"]
    _finish(db, first, status)

    refused = _submit(signed_in, owner[1], task, instruction="Second.\n")
    _finish(db, first, EditStatus.INVALID)
    allowed = _submit(signed_in, owner[1], task, instruction="Second.\n")

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "edit_in_progress"
    assert allowed.status_code == 202
    assert len(jobs.edits) == 2


def test_an_edit_that_changes_nothing_is_refused(signed_in, owner, jobs, db):
    """There is nothing to validate."""
    task = _task(db, _run(db, owner[1]))

    response = _submit(signed_in, owner[1], task)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "nothing_changed"
    assert jobs.edits == []


@pytest.mark.parametrize(
    "tests",
    [
        [{"path": "tests/test_other.py", "content": TEST_BODY}],
        [
            {"path": TEST_PATH, "content": TEST_BODY},
            {"path": "tests/test_extra.py", "content": "x = 1\n"},
        ],
        [{"path": TEST_PATH, "content": "a"}, {"path": TEST_PATH, "content": "b"}],
        [{"path": "../outside.py", "content": TEST_BODY}],
    ],
)
def test_an_edit_cannot_add_remove_or_rename_a_test_file(
    signed_in, owner, jobs, db, tests
):
    """Only the content of the files the task has. A path that is not one of
    them is refused, wherever it points.
    """
    task = _task(db, _run(db, owner[1]))

    response = _submit(signed_in, owner[1], task, tests=tests)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "tests_changed"
    assert jobs.edits == []


@pytest.mark.parametrize(
    "changes",
    [
        {"instruction": ""},
        {"patch": ""},
        {"tests": []},
        {"based_on": 0},
        {"instruction": "x" * 100_001},
        {"setup_patch": "--- a/x\n+++ b/x\n"},
        {"status": "valid"},
        {"checks": [{"name": "patch_applies", "passed": True}]},
    ],
)
def test_an_edit_outside_the_limits_or_with_other_fields_is_refused(
    signed_in, owner, jobs, db, changes
):
    """Empty parts, too much text, and anything the form does not have: the
    planted defect cannot be sent, and neither can a status or a check's
    result. Nobody can declare their own edit valid.
    """
    task = _task(db, _run(db, owner[1]))

    assert _submit(signed_in, owner[1], task, **changes).status_code == 422
    assert jobs.edits == []


@pytest.mark.parametrize(
    "status", [TaskStatus.REJECTED, TaskStatus.PENDING, TaskStatus.SKIPPED]
)
def test_a_task_the_checks_did_not_accept_cannot_be_edited(
    signed_in, owner, jobs, db, status
):
    """It has no revision to edit, and editing is not a way round the checks."""
    task = _task(db, _run(db, owner[1]), status=status)

    response = _submit(signed_in, owner[1], task, instruction="Reworded.\n")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_editable"
    assert jobs.edits == []


# --- reading an edit ----------------------------------------------------------------


def test_an_edit_that_did_not_pass_shows_which_checks_failed_and_the_output(
    signed_in, owner, db
):
    """What was submitted stays readable, so it can be corrected."""
    task = _task(db, _run(db, owner[1]))
    edit_id = _submit(signed_in, owner[1], task, instruction="Reworded.\n").json()["id"]
    _finish(
        db,
        edit_id,
        EditStatus.INVALID,
        checks=[
            {"name": "patch_applies", "passed": True, "hard": True, "detail": "ok"},
            {
                "name": "new_tests_fail_without_patch",
                "passed": False,
                "hard": True,
                "detail": "No new test fails on the original code.",
                "data": {"internal": "CHECK-DATA"},
            },
        ],
        log_tail="2 passed in 0.01s",
    )

    response = signed_in.get(f"{_base(owner[1])}/{task.id}/edits/{edit_id}")

    body = response.json()
    assert body["status"] == "invalid"
    assert [(c["name"], c["passed"]) for c in body["checks"]] == [
        ("patch_applies", True),
        ("new_tests_fail_without_patch", False),
    ]
    assert body["log_tail"] == "2 passed in 0.01s"
    assert body["instruction"] == "Reworded.\n"
    assert "CHECK-DATA" not in response.text


def test_a_task_shows_its_open_edit_until_it_becomes_a_revision(signed_in, owner, db):
    """The task's page shows an edit being validated, and one that did not
    pass. Once an edit has become a revision there is nothing open.
    """
    task = _task(db, _run(db, owner[1]))
    url = f"{_base(owner[1])}/{task.id}"
    assert signed_in.get(url).json()["edit"] is None

    edit_id = _submit(signed_in, owner[1], task, instruction="Reworded.\n").json()["id"]
    queued = signed_in.get(url).json()["edit"]
    _finish(db, edit_id, EditStatus.FAILED, error="The repository could not be cloned.")
    failed = signed_in.get(url).json()["edit"]
    _finish(db, edit_id, EditStatus.VALID, revision=2)
    add_revision(db, task.id, task.workspace_id, _package(), RevisionOrigin.EDIT)
    db.flush()
    after = signed_in.get(url).json()

    assert (queued["id"], queued["status"]) == (edit_id, "queued")
    assert (failed["status"], failed["error"]) == (
        "failed",
        "The repository could not be cloned.",
    )
    assert (after["edit"], after["revision"]) == (None, 2)


def test_edits_are_listed_newest_first(signed_in, owner, db):
    """Those that became revisions and those that did not."""
    task = _task(db, _run(db, owner[1]))
    first = _submit(signed_in, owner[1], task, instruction="First.\n").json()["id"]
    _finish(db, first, EditStatus.INVALID)
    second = _submit(signed_in, owner[1], task, instruction="Second.\n").json()["id"]

    listed = signed_in.get(f"{_base(owner[1])}/{task.id}/edits").json()["edits"]

    assert [(e["id"], e["status"]) for e in listed] == [
        (second, "queued"),
        (first, "invalid"),
    ]
    assert "instruction" not in listed[0]


# --- revisions -----------------------------------------------------------------------


def _three_revisions(signed_in, owner, db):
    """A task generated, edited, and approved at revision 2."""
    task = _task(db, _run(db, owner[1]), review=ReviewStatus.AWAITING)
    base = f"{_base(owner[1])}/{task.id}"
    signed_in.post(f"{base}/reject", json={"revision": 1, "note": "Too vague."})
    add_revision(
        db,
        task.id,
        task.workspace_id,
        _package(
            **{
                "instruction.md": "A clearer requirement.\n",
                f"tests/{TEST_PATH}": "def test_a():\n    assert 1 == 1\n",
            }
        ),
        RevisionOrigin.EDIT,
        owner[0].id,
    )
    db.flush()
    signed_in.post(f"{base}/approve", json={"revision": 2})
    return task, base


def test_revisions_are_listed_with_where_each_came_from_and_how_it_was_reviewed(
    signed_in, owner, db
):
    """TSK-04. Newest first: its number, its origin, who made it, whether it
    is the task now, and the latest decision on it.
    """
    task, base = _three_revisions(signed_in, owner, db)

    revisions = signed_in.get(f"{base}/revisions").json()["revisions"]

    assert [
        (r["number"], r["origin"], r["current"], r["review"]) for r in revisions
    ] == [(2, "edit", True, "approved"), (1, "generated", False, "rejected")]
    assert revisions[0]["by"] == {"id": str(owner[0].id), "name": "Ada"}
    assert revisions[1]["by"] is None


def test_an_earlier_revision_can_be_read_in_full(signed_in, owner, db):
    """As the task's page shows the current one: its own package and checks."""
    task, base = _three_revisions(signed_in, owner, db)

    first = signed_in.get(f"{base}/revisions/1").json()
    second = signed_in.get(f"{base}/revisions/2").json()

    assert (first["number"], first["current"]) == (1, False)
    assert first["package"]["instruction"].startswith("# Add discounts")
    assert second["package"]["instruction"] == "A clearer requirement.\n"
    assert first["checks"][0]["name"] == "patch_applies"
    assert signed_in.get(f"{base}/revisions/9").status_code == 404


def test_comparing_two_revisions_shows_what_changed_file_by_file(signed_in, owner, db):
    """TSK-04. Added and removed lines for each file that differs. A file
    that is the same is not listed, and neither is the evidence, which the
    engine writes.
    """
    task, base = _three_revisions(signed_in, owner, db)

    body = signed_in.get(f"{base}/revisions/2/compare?with=1").json()

    assert (body["base"], body["revision"]) == (1, 2)
    assert [f["path"] for f in body["files"]] == [
        "instruction.md",
        f"tests/{TEST_PATH}",
    ]
    requirement = body["files"][0]["diff"]
    assert "--- a/instruction.md" in requirement
    assert "+++ b/instruction.md" in requirement
    assert "-# Add discounts" in requirement
    assert "+A clearer requirement." in requirement
    assert "+    assert 1 == 1" in body["files"][1]["diff"]


def test_comparing_a_revision_with_itself_or_one_that_is_not_there(
    signed_in, owner, db
):
    """Nothing differs; and a revision that does not exist is a 404."""
    task, base = _three_revisions(signed_in, owner, db)

    assert signed_in.get(f"{base}/revisions/2/compare?with=2").json()["files"] == []
    assert signed_in.get(f"{base}/revisions/2/compare?with=9").status_code == 404
    assert signed_in.get(f"{base}/revisions/2/compare").status_code == 422


# --- restoring -----------------------------------------------------------------------


def test_restoring_makes_an_exact_copy_the_task_again_awaiting_review(
    signed_in, owner, db
):
    """TSK-05. Revision 1 becomes revision 3, byte for byte, by whoever
    restored it. The task awaits review again: the decision made on
    revision 1 was made on revision 1.
    """
    task, base = _three_revisions(signed_in, owner, db)

    response = signed_in.post(f"{base}/revisions/1/restore")

    body = response.json()
    db.expire_all()
    revisions = {
        r.number: r
        for r in db.scalars(select(TaskRevision).where(TaskRevision.task_id == task.id))
    }
    assert response.status_code == 201, response.text
    assert (body["number"], body["origin"], body["current"]) == (3, "restore", True)
    assert body["review"] is None
    assert revisions[3].package == revisions[1].package
    assert revisions[3].created_by == owner[0].id
    page = signed_in.get(base).json()
    assert (page["revision"], page["review_status"]) == (3, "awaiting")
    assert page["package"]["instruction"].startswith("# Add discounts")


def test_restoring_is_refused_for_the_current_revision_and_while_an_edit_runs(
    signed_in, owner, jobs, db
):
    """There is nothing to restore to, or the task is about to change."""
    task, base = _three_revisions(signed_in, owner, db)

    current = signed_in.post(f"{base}/revisions/2/restore")
    signed_in.post(
        f"{base}/edits",
        json=_body(
            based_on=2,
            instruction="Changed again.\n",
            tests=[
                {"path": TEST_PATH, "content": "def test_a():\n    assert 1 == 1\n"}
            ],
        ),
    )
    busy = signed_in.post(f"{base}/revisions/1/restore")

    assert (current.status_code, current.json()["error"]["code"]) == (
        409,
        "already_current",
    )
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "edit_in_progress")
    assert signed_in.post(f"{base}/revisions/9/restore").status_code in (404, 409)


def test_a_restored_revision_keeps_the_size_of_its_own_change(signed_in, owner, db):
    """The library shows files and lines changed; after a restore they are
    the restored package's.
    """
    task = _task(
        db,
        _run(db, owner[1]),
        package=_package(
            **{
                "evidence.json": _evidence(
                    change={"files_changed": 4, "lines_changed": 40}
                )
            }
        ),
    )
    add_revision(db, task.id, task.workspace_id, _package())
    task.files_changed, task.lines_changed = 1, 2
    db.flush()

    signed_in.post(f"{_base(owner[1])}/{task.id}/revisions/1/restore")

    db.refresh(task)
    assert (task.files_changed, task.lines_changed) == (4, 40)


# --- who may do what -----------------------------------------------------------------


def test_history_needs_a_session(client, owner):
    """Every route answers 401 without one."""
    base = f"{_base(owner[1])}/{uuid.uuid4()}"

    assert client.post(f"{base}/edits", json=_body()).status_code == 401
    assert client.get(f"{base}/edits").status_code == 401
    assert client.get(f"{base}/edits/{uuid.uuid4()}").status_code == 401
    assert client.get(f"{base}/revisions").status_code == 401
    assert client.get(f"{base}/revisions/1").status_code == 401
    assert client.get(f"{base}/revisions/2/compare?with=1").status_code == 401
    assert client.post(f"{base}/revisions/1/restore").status_code == 401


def test_a_viewer_reads_the_history_and_changes_nothing(
    signed_in, owner, client, jobs, db
):
    """Edits, revisions and comparisons are for every member to read."""
    task, base = _three_revisions(signed_in, owner, db)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert client.get(f"{base}/edits").status_code == 200
    assert client.get(f"{base}/revisions").status_code == 200
    assert client.get(f"{base}/revisions/1").status_code == 200
    assert client.get(f"{base}/revisions/2/compare?with=1").status_code == 200
    assert client.post(f"{base}/edits", json=_body(based_on=2)).status_code == 403
    assert client.post(f"{base}/revisions/1/restore").status_code == 403
    assert jobs.edits == []
    db.refresh(task)
    assert task.current_revision == 2


def test_an_editor_edits_and_restores(signed_in, owner, client, jobs, db):
    """Editors do the work; they need not be owners."""
    task, base = _three_revisions(signed_in, owner, db)
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")

    restored = client.post(f"{base}/revisions/1/restore")
    edited = client.post(
        f"{base}/edits", json=_body(based_on=3, instruction="By an editor.\n")
    )

    assert (restored.status_code, edited.status_code) == (201, 202)
    assert edited.json()["by"]["name"] == "edith@example.com"


def test_another_workspaces_history_does_not_exist(signed_in, owner, client, jobs, db):
    """The same 404 as a task that is not there, on every route."""
    task, base = _three_revisions(signed_in, owner, db)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = f"{_base(other[1])}/{task.id}"

    for url in (base, mine):
        assert client.get(f"{url}/edits").status_code == 404
        assert client.get(f"{url}/revisions").status_code == 404
        assert client.get(f"{url}/revisions/1").status_code == 404
        assert client.get(f"{url}/revisions/2/compare?with=1").status_code == 404
        assert client.post(f"{url}/edits", json=_body(based_on=2)).status_code == 404
        assert client.post(f"{url}/revisions/1/restore").status_code == 404
    assert jobs.edits == []
    db.refresh(task)
    assert task.current_revision == 2
