"""Tests for reviewing tasks: approve, reject with a note, the review queue,
and downloads limited to approved tasks.
"""

from __future__ import annotations

import io
import uuid
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    ReviewDecision,
    ReviewStatus,
    Role,
    TaskReview,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import _base, _package, _run, _task

AWAITING = ReviewStatus.AWAITING


def _status(db: DbSession, task) -> ReviewStatus | None:
    db.expire_all()
    return task.review_status


def _approve(client, workspace, task, revision: int = 1, **body):
    return client.post(
        f"{_base(workspace)}/{task.id}/approve", json={"revision": revision, **body}
    )


def _reject(client, workspace, task, note="Not realistic.", revision: int = 1):
    return client.post(
        f"{_base(workspace)}/{task.id}/reject",
        json={"revision": revision, "note": note},
    )


# --- deciding ----------------------------------------------------------------------


def test_a_new_task_awaits_review(signed_in, owner, db):
    """Nobody has decided yet: no decision, and the revision to decide on."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)

    body = signed_in.get(f"{_base(owner[1])}/{task.id}").json()

    assert (body["review_status"], body["revision"], body["reviews"]) == (
        "awaiting",
        1,
        [],
    )


def test_approving_records_who_and_when(signed_in, owner, db):
    """TSK-02. The task is approved, and the decision is kept with its
    author, the revision it was about and an optional note.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)

    response = _approve(signed_in, owner[1], task, note="  Clear and realistic. ")

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["review_status"] == "approved"
    (review,) = body["reviews"]
    assert review["decision"] == "approved"
    assert review["revision"] == 1
    assert review["note"] == "Clear and realistic."
    assert review["by"] == {"id": str(owner[0].id), "name": "Ada"}
    assert review["at"]
    assert _status(db, task) is ReviewStatus.APPROVED


def test_approving_needs_no_note(signed_in, owner, db):
    """A note is for saying why not."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)

    response = _approve(signed_in, owner[1], task)

    assert response.status_code == 200
    assert response.json()["reviews"][0]["note"] is None


def test_rejecting_records_the_note(signed_in, owner, db):
    """TSK-02. The task stays readable, with why it was turned down."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)

    response = _reject(signed_in, owner[1], task, "The requirement is ambiguous.")

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["review_status"] == "rejected"
    assert body["status"] == "accepted"
    assert body["reviews"][0]["note"] == "The requirement is ambiguous."
    assert body["package"] is not None


@pytest.mark.parametrize("note", ["", "   ", None])
def test_rejecting_needs_a_note(signed_in, owner, db, note):
    """A rejection nobody can act on helps nobody. Nothing is recorded."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    body = {"revision": 1} if note is None else {"revision": 1, "note": note}

    response = signed_in.post(f"{_base(owner[1])}/{task.id}/reject", json=body)

    assert response.status_code == 422
    assert _status(db, task) is AWAITING
    assert db.scalars(select(TaskReview)).all() == []


def test_a_decision_can_be_changed_and_both_are_kept(signed_in, owner, db):
    """A changed mind is a new decision. The task's status is the latest;
    the history has both, newest first.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)

    _reject(signed_in, owner[1], task, "Too easy.")
    body = _approve(signed_in, owner[1], task, note="On reflection, fine.").json()

    assert body["review_status"] == "approved"
    assert [(r["decision"], r["note"]) for r in body["reviews"]] == [
        ("approved", "On reflection, fine."),
        ("rejected", "Too easy."),
    ]
    stored = db.scalars(select(TaskReview).order_by(TaskReview.created_at)).all()
    assert [r.decision for r in stored] == [
        ReviewDecision.REJECTED,
        ReviewDecision.APPROVED,
    ]


def test_a_decision_about_a_revision_that_is_no_longer_current_is_refused(
    signed_in, owner, db
):
    """Nobody approves something they did not read. The task changed after
    the page was opened: the decision is refused and nothing is recorded.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    add_revision(db, task.id, task.workspace_id, _package())
    db.flush()

    stale = _approve(signed_in, owner[1], task, revision=1)
    unknown = _reject(signed_in, owner[1], task, revision=9)

    for response in (stale, unknown):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "revision_changed"
    assert _status(db, task) is AWAITING
    assert db.scalars(select(TaskReview)).all() == []
    assert _approve(signed_in, owner[1], task, revision=2).status_code == 200


def test_a_new_revision_awaits_review_whatever_was_decided_before(signed_in, owner, db):
    """A decision is about what was read. The earlier decision stays in the
    history, against the revision it was made on.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    _approve(signed_in, owner[1], task)

    add_revision(db, task.id, task.workspace_id, _package())
    db.flush()
    body = signed_in.get(f"{_base(owner[1])}/{task.id}").json()

    assert (body["review_status"], body["revision"]) == ("awaiting", 2)
    assert [(r["revision"], r["decision"]) for r in body["reviews"]] == [
        (1, "approved")
    ]


@pytest.mark.parametrize(
    "status", [TaskStatus.REJECTED, TaskStatus.PENDING, TaskStatus.SKIPPED]
)
def test_a_task_the_checks_did_not_accept_cannot_be_reviewed(
    signed_in, owner, db, status
):
    """Review decides whether a valid task is wanted. It cannot make a task
    valid: approving one the checks rejected is refused, and it has no
    review status at all.
    """
    task = _task(db, _run(db, owner[1]), status=status)

    approved = _approve(signed_in, owner[1], task)
    rejected = _reject(signed_in, owner[1], task)

    for response in (approved, rejected):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "not_reviewable"
    assert _status(db, task) is None
    assert signed_in.get(f"{_base(owner[1])}/{task.id}").json()["review_status"] is None


def test_a_review_request_cannot_carry_anything_else(signed_in, owner, db):
    """Unknown fields are refused, so a request cannot pretend to set a
    status or a check's result.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    url = f"{_base(owner[1])}/{task.id}/approve"

    for extra in ({"status": "accepted"}, {"review_status": "approved"}):
        assert signed_in.post(url, json={"revision": 1, **extra}).status_code == 422
    assert signed_in.post(url, json={}).status_code == 422
    assert signed_in.post(url, json={"revision": 0}).status_code == 422


# --- who may do what -----------------------------------------------------------------


def test_review_needs_a_session(client, owner):
    """Both routes answer 401 without one."""
    base, some_id = _base(owner[1]), uuid.uuid4()

    assert (
        client.post(f"{base}/{some_id}/approve", json={"revision": 1}).status_code
        == 401
    )
    assert (
        client.post(
            f"{base}/{some_id}/reject", json={"revision": 1, "note": "x"}
        ).status_code
        == 401
    )


def test_a_viewer_sees_the_review_and_decides_nothing(signed_in, owner, client, db):
    """Every status and note is visible to a viewer; the decision is not
    theirs to make.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    _reject(signed_in, owner[1], task, "Too vague.")
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    page = client.get(f"{_base(owner[1])}/{task.id}").json()

    assert page["review_status"] == "rejected"
    assert page["reviews"][0]["note"] == "Too vague."
    assert _approve(client, owner[1], task).status_code == 403
    assert _reject(client, owner[1], task).status_code == 403
    assert _status(db, task) is ReviewStatus.REJECTED


def test_an_editor_reviews(signed_in, owner, client, db):
    """Editors do the work; they need not be owners. The decision carries
    the editor's name.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")

    response = _approve(client, owner[1], task)

    assert response.status_code == 200
    assert response.json()["reviews"][0]["by"]["name"] == "edith@example.com"


def test_another_workspaces_task_cannot_be_reviewed(signed_in, owner, client, db):
    """The same 404 as a task that is not there, and nothing is recorded."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    assert _approve(client, owner[1], task).status_code == 404
    # Bob's own workspace, Ada's task.
    assert _approve(client, other[1], task).status_code == 404
    assert _reject(client, other[1], task).status_code == 404
    assert _status(db, task) is AWAITING


# --- the queue and the library --------------------------------------------------------


def test_the_review_queue_is_what_awaits_review_oldest_first(signed_in, owner, db):
    """TSK-06: what has waited longest comes first. Decided tasks and tasks
    the checks rejected are not in it.
    """
    run = _run(db, owner[1])
    _task(db, run, 1, title="First to wait", review=AWAITING)
    _task(db, run, 2, title="Already approved")
    _task(db, run, 3, title="Second to wait", review=AWAITING)
    _task(db, run, 4, TaskStatus.REJECTED, title="Rejected by the checks")
    _task(db, run, 5, title="Turned down", review=ReviewStatus.REJECTED)

    queue = signed_in.get(f"{_base(owner[1])}?review_status=awaiting&order=oldest")

    body = queue.json()
    assert [t["title"] for t in body["tasks"]] == ["First to wait", "Second to wait"]
    assert body["total"] == 2
    assert {t["review_status"] for t in body["tasks"]} == {"awaiting"}


def test_the_library_shows_and_filters_by_review_status(signed_in, owner, db):
    """TSK-07. Every accepted task says where its review stands."""
    run = _run(db, owner[1])
    _task(db, run, 1, title="Waiting", review=AWAITING)
    _task(db, run, 2, title="Approved")
    _task(db, run, 3, title="Turned down", review=ReviewStatus.REJECTED)
    base = _base(owner[1])

    def titles(query: str) -> list[str]:
        return sorted(
            t["title"] for t in signed_in.get(f"{base}?{query}").json()["tasks"]
        )

    everything = signed_in.get(base).json()["tasks"]
    assert {t["title"]: t["review_status"] for t in everything} == {
        "Waiting": "awaiting",
        "Approved": "approved",
        "Turned down": "rejected",
    }
    assert titles("review_status=approved") == ["Approved"]
    assert titles("review_status=rejected") == ["Turned down"]
    assert signed_in.get(f"{base}?review_status=maybe").status_code == 422
    assert signed_in.get(f"{base}?order=random").status_code == 422


# --- only approved tasks are handed out -----------------------------------------------


def test_approving_a_task_is_what_makes_it_downloadable(signed_in, owner, db):
    """TSK-08. Refused while it awaits review, with the reason; allowed once
    approved, and the download is the stored package, unchanged.
    """
    files = _package()
    task = _task(db, _run(db, owner[1]), package=files, review=AWAITING)
    url = f"{_base(owner[1])}/{task.id}/package"

    before = signed_in.get(url)
    _approve(signed_in, owner[1], task)
    after = signed_in.get(url)

    assert before.status_code == 409
    assert before.json()["error"]["code"] == "not_approved"
    assert "awaiting review" in before.json()["error"]["message"]
    assert after.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(after.content))
    assert {name: archive.read(name).decode() for name in archive.namelist()} == files


def test_a_task_rejected_in_review_cannot_be_downloaded(signed_in, owner, db):
    """And approving it again brings it back."""
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    url = f"{_base(owner[1])}/{task.id}/package"
    _reject(signed_in, owner[1], task)

    refused = signed_in.get(url)

    assert refused.status_code == 409
    assert "rejected in review" in refused.json()["error"]["message"]
    _approve(signed_in, owner[1], task)
    assert signed_in.get(url).status_code == 200


def test_one_unapproved_task_refuses_the_whole_selection(signed_in, owner, db):
    """A download never silently leaves a task out. The answer says how many
    are not approved.
    """
    run = _run(db, owner[1])
    good = _task(db, run, 1)
    waiting = _task(db, run, 2, review=AWAITING)
    turned_down = _task(db, run, 3, review=ReviewStatus.REJECTED)
    url = f"{_base(owner[1])}/export"

    one = signed_in.post(url, json={"task_ids": [str(good.id), str(waiting.id)]})
    two = signed_in.post(
        url, json={"task_ids": [str(good.id), str(waiting.id), str(turned_down.id)]}
    )
    fine = signed_in.post(url, json={"task_ids": [str(good.id)]})

    assert (one.status_code, two.status_code, fine.status_code) == (422, 422, 200)
    assert one.json()["error"]["code"] == "not_approved"
    assert "1 of the chosen tasks is not approved" in one.json()["error"]["message"]
    assert "2 of the chosen tasks are not approved" in two.json()["error"]["message"]


def test_what_is_downloaded_is_the_revision_that_was_approved(signed_in, owner, db):
    """The download is the task's current revision. A newer revision awaits
    review, so the task is not handed out until that one is approved, and
    then it is the newer package that goes out.
    """
    task = _task(db, _run(db, owner[1]), review=AWAITING)
    _approve(signed_in, owner[1], task)
    url = f"{_base(owner[1])}/{task.id}/package"
    newer = _package(**{"instruction.md": "A newer requirement.\n"})

    add_revision(db, task.id, task.workspace_id, newer)
    db.flush()
    while_waiting = signed_in.get(url)
    _approve(signed_in, owner[1], task, revision=2)
    after = signed_in.get(url)

    assert while_waiting.status_code == 409
    archive = zipfile.ZipFile(io.BytesIO(after.content))
    assert archive.read("instruction.md").decode() == "A newer requirement.\n"
