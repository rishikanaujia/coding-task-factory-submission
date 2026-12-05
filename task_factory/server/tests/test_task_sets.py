"""Tests for task sets: the working list, freezing, and what a frozen
version keeps.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    ReviewStatus,
    RevisionOrigin,
    Role,
    Task,
    TaskSetVersionItem,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import _package, _run, _task


def _url(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/task-sets"


def _tasks(db: DbSession, owner, count: int = 3) -> list[Task]:
    """Approved tasks of one run."""
    run = _run(db, owner[1])
    return [_task(db, run, n, title=f"Task {n}") for n in range(1, count + 1)]


def _new(client, owner, tasks=(), name: str = "Storefront benchmark", **body):
    return client.post(
        _url(owner), json={"name": name, "task_ids": [str(t.id) for t in tasks], **body}
    )


def _made(client, owner, tasks=(), **body) -> str:
    response = _new(client, owner, tasks, **body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _freeze(client, owner, set_id: str, note: str = ""):
    return client.post(f"{_url(owner)}/{set_id}/versions", json={"note": note})


def _edit(db: DbSession, task: Task, approve: bool = True) -> None:
    """A new revision of the task, as an edit that passed makes one."""
    add_revision(
        db,
        task.id,
        task.workspace_id,
        _package(**{"instruction.md": "# Reworded\n\nSomething else.\n"}),
        RevisionOrigin.EDIT,
    )
    if approve:
        db.get(Task, task.id).review_status = ReviewStatus.APPROVED
    db.flush()
    db.expire_all()


def _version(client, owner, set_id: str, number: int) -> dict:
    response = client.get(f"{_url(owner)}/{set_id}/versions/{number}")
    assert response.status_code == 200, response.text
    return response.json()


def _revisions(body: dict) -> dict[str, int]:
    return {item["title"]: item["revision"] for item in body["items"]}


# --- sets and the working list -----------------------------------------------------


def test_a_set_is_made_from_approved_tasks_and_starts_as_a_draft(signed_in, owner, db):
    """SET-01. It lists its tasks in the order chosen, with its mix."""
    one, two, three = _tasks(db, owner)
    db.get(Task, three.id).type = "bug_fix"
    db.get(Task, three.id).area = "src/shop/orders.py"
    db.flush()

    made = _new(signed_in, owner, [two, one, three], description=" For the shop. ")

    body = made.json()
    assert made.status_code == 201, made.text
    assert (body["name"], body["description"]) == (
        "Storefront benchmark",
        "For the shop.",
    )
    assert (body["state"], body["latest_version"], body["task_count"]) == (
        "draft",
        None,
        3,
    )
    assert [t["title"] for t in body["tasks"]] == ["Task 2", "Task 1", "Task 3"]
    assert body["mix"] == {
        "types": {"feature": 2, "bug_fix": 1},
        "sizes": {"small": 3},
        "areas": 2,
        "repositories": ["shop"],
    }
    assert body["created_by"]["name"] == "Ada"
    assert body["versions"] == [] and body["freeze_blocked"] is None
    assert (body["pending_added"], body["pending_changed"]) == (3, 0)


def test_only_approved_tasks_can_be_put_in_a_set_and_nothing_is_added_in_part(
    signed_in, owner, db
):
    """Awaiting review, rejected in review, and rejected by the checks are
    each refused, along with the approved one sent with them.
    """
    run = _run(db, owner[1])
    good = _task(db, run, 1)
    set_id = _made(signed_in, owner)
    for position, values in enumerate(
        [
            {"review": ReviewStatus.AWAITING},
            {"review": ReviewStatus.REJECTED},
            {"status": TaskStatus.REJECTED},
        ],
        start=2,
    ):
        bad = _task(db, run, position, **values)

        response = signed_in.post(
            f"{_url(owner)}/{set_id}/tasks",
            json={"task_ids": [str(good.id), str(bad.id)]},
        )

        assert response.status_code == 422, values
        assert response.json()["error"]["code"] == "not_approved"
    assert signed_in.get(f"{_url(owner)}/{set_id}").json()["tasks"] == []


def test_tasks_are_added_once_and_removed_from_the_working_list(signed_in, owner, db):
    """Adding a task that is already there changes nothing. Removing one
    that is not there is not found.
    """
    one, two, _ = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one])
    url = f"{_url(owner)}/{set_id}/tasks"

    added = signed_in.post(url, json={"task_ids": [str(one.id), str(two.id)]})
    removed = signed_in.delete(f"{url}/{one.id}")
    again = signed_in.delete(f"{url}/{one.id}")

    assert [t["title"] for t in added.json()["tasks"]] == ["Task 1", "Task 2"]
    assert [t["title"] for t in removed.json()["tasks"]] == ["Task 2"]
    assert again.status_code == 404


def test_a_set_is_renamed_and_two_sets_cannot_share_a_name(signed_in, owner):
    """They are chosen by name."""
    first = _made(signed_in, owner, name="First")
    _made(signed_in, owner, name="Second")

    renamed = signed_in.patch(f"{_url(owner)}/{first}", json={"name": " Renamed "})
    taken = signed_in.patch(f"{_url(owner)}/{first}", json={"name": "Second"})
    duplicate = _new(signed_in, owner, name="Second")

    assert renamed.json()["name"] == "Renamed"
    assert (taken.status_code, duplicate.status_code) == (409, 409)
    assert taken.json()["error"]["code"] == "name_taken"
    assert [s["name"] for s in signed_in.get(_url(owner)).json()] == [
        "Renamed",
        "Second",
    ]


def test_a_set_with_no_version_can_be_deleted_and_one_with_a_version_cannot(
    signed_in, owner, db
):
    """A frozen version is a record others will point at."""
    draft = _made(signed_in, owner, name="Draft")
    frozen = _made(signed_in, owner, _tasks(db, owner), name="Frozen")
    _freeze(signed_in, owner, frozen)

    assert signed_in.delete(f"{_url(owner)}/{draft}").status_code == 204
    kept = signed_in.delete(f"{_url(owner)}/{frozen}")

    assert kept.status_code == 409
    assert kept.json()["error"]["code"] == "set_is_frozen"
    assert [s["name"] for s in signed_in.get(_url(owner)).json()] == ["Frozen"]


# --- freezing ----------------------------------------------------------------------


def test_freezing_records_each_tasks_current_revision_and_counts_up(
    signed_in, owner, db
):
    """SET-02. Version 1 holds every task at revision 1, by whoever froze
    it, with the note. The set then stands as frozen and cannot be frozen
    again until it differs.
    """
    tasks = _tasks(db, owner)
    set_id = _made(signed_in, owner, tasks)

    frozen = _freeze(signed_in, owner, set_id, " First version ")
    again = _freeze(signed_in, owner, set_id)

    body = frozen.json()
    (version,) = body["versions"]
    assert frozen.status_code == 201, frozen.text
    assert (body["state"], body["latest_version"]) == ("frozen", 1)
    assert body["freeze_blocked"] == "unchanged"
    assert (version["number"], version["task_count"], version["note"]) == (
        1,
        3,
        "First version",
    )
    assert (version["added"], version["removed"], version["changed"]) == (3, 0, 0)
    assert version["frozen_by"]["name"] == "Ada"
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "freeze_unchanged"
    assert _revisions(_version(signed_in, owner, set_id, 1)) == {
        "Task 1": 1,
        "Task 2": 1,
        "Task 3": 1,
    }


def test_an_empty_set_cannot_be_frozen(signed_in, owner):
    """There is nothing to measure against."""
    set_id = _made(signed_in, owner)

    response = _freeze(signed_in, owner, set_id)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "freeze_empty"


@pytest.mark.parametrize("how", ["edited", "rejected"])
def test_a_task_that_is_no_longer_approved_blocks_the_freeze_until_it_is_dealt_with(
    signed_in, owner, db, how
):
    """Fail closed: a version never holds a revision nobody approved. The
    task was approved when it was added; it has since been edited, or
    rejected in review. It stays in the list, marked, and the set cannot be
    frozen until it is approved again or removed.
    """
    one, two, _ = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one, two])
    if how == "edited":
        _edit(db, two, approve=False)
    else:
        db.get(Task, two.id).review_status = ReviewStatus.REJECTED
        db.flush()

    blocked = _freeze(signed_in, owner, set_id)
    shown = signed_in.get(f"{_url(owner)}/{set_id}").json()
    signed_in.delete(f"{_url(owner)}/{set_id}/tasks/{two.id}")
    allowed = _freeze(signed_in, owner, set_id)

    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "freeze_unapproved"
    assert shown["freeze_blocked"] == "unapproved"
    assert [t["review_status"] for t in shown["tasks"]] == [
        "approved",
        "awaiting" if how == "edited" else "rejected",
    ]
    assert allowed.status_code == 201
    assert _revisions(_version(signed_in, owner, set_id, 1)) == {"Task 1": 1}


def test_a_frozen_version_reads_back_the_same_whatever_happens_afterwards(
    signed_in, owner, db
):
    """SET-02, SET-03. After version 1 is frozen: one task is edited to a
    new revision and approved, one is rejected in review, one is taken out
    of the list, and the set is renamed. Version 1 is read back and is what
    it was.
    """
    one, two, three = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one, two, three])
    _freeze(signed_in, owner, set_id, "First")
    before = _version(signed_in, owner, set_id, 1)
    stored = [
        (i.task_id, i.revision, i.position)
        for i in db.scalars(select(TaskSetVersionItem))
    ]

    _edit(db, one)
    db.get(Task, two.id).review_status = ReviewStatus.REJECTED
    db.flush()
    signed_in.delete(f"{_url(owner)}/{set_id}/tasks/{three.id}")
    signed_in.patch(f"{_url(owner)}/{set_id}", json={"name": "Renamed"})

    after = _version(signed_in, owner, set_id, 1)
    db.expire_all()
    assert (
        _revisions(after)
        == _revisions(before)
        == {
            "Task 1": 1,
            "Task 2": 1,
            "Task 3": 1,
        }
    )
    assert {k: v for k, v in after.items() if k not in ("items", "task_set")} == {
        k: v for k, v in before.items() if k not in ("items", "task_set")
    }
    assert [
        (i.task_id, i.revision, i.position)
        for i in db.scalars(select(TaskSetVersionItem))
    ] == stored
    # The page can say that a task has moved on since.
    assert {i["title"]: i["current_revision"] for i in after["items"]}["Task 1"] == 2


def test_the_next_version_says_what_changed_and_the_one_before_keeps_the_old_revision(
    signed_in, owner, db
):
    """SET-03. One task edited and approved again, one removed, one added:
    version 2 says so, and holds the new revision; version 1 still holds
    the old one.
    """
    one, two, three = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one, two])
    _freeze(signed_in, owner, set_id)

    _edit(db, one)
    signed_in.delete(f"{_url(owner)}/{set_id}/tasks/{two.id}")
    signed_in.post(f"{_url(owner)}/{set_id}/tasks", json={"task_ids": [str(three.id)]})
    pending = signed_in.get(f"{_url(owner)}/{set_id}").json()
    second = _freeze(signed_in, owner, set_id, "Reworded one").json()

    assert pending["state"] == "changed"
    assert (pending["pending_added"], pending["pending_removed"]) == (1, 1)
    assert pending["pending_changed"] == 1
    assert [
        (v["number"], v["added"], v["removed"], v["changed"])
        for v in second["versions"]
    ] == [
        (2, 1, 1, 1),
        (1, 2, 0, 0),
    ]
    assert _revisions(_version(signed_in, owner, set_id, 2)) == {
        "Task 1": 2,
        "Task 3": 1,
    }
    assert _revisions(_version(signed_in, owner, set_id, 1)) == {
        "Task 1": 1,
        "Task 2": 1,
    }
    assert {t["title"]: t["frozen_revision"] for t in second["tasks"]} == {
        "Task 1": 2,
        "Task 3": 1,
    }


def test_there_is_no_way_to_change_or_delete_a_version(signed_in, owner, db):
    """No route does it."""
    set_id = _made(signed_in, owner, _tasks(db, owner))
    _freeze(signed_in, owner, set_id)
    url = f"{_url(owner)}/{set_id}/versions/1"

    for method in ("put", "patch", "delete", "post"):
        assert getattr(signed_in, method)(url).status_code == 405


# --- what a version points at ------------------------------------------------------


def test_a_repository_with_a_task_in_a_frozen_version_cannot_be_removed(
    signed_in, owner, db
):
    """What a version points at stays. A repository whose tasks are only in
    a working list can go, and they leave that list.
    """
    frozen_tasks = _tasks(db, owner)
    other = _run(db, owner[1], "other")
    loose = _task(db, other, 1, title="Loose")
    frozen = _made(signed_in, owner, frozen_tasks, name="Frozen")
    _freeze(signed_in, owner, frozen)
    draft = _made(signed_in, owner, [loose], name="Draft")
    base = f"/api/v1/workspaces/{owner[1].id}/repositories"

    kept = signed_in.delete(f"{base}/{frozen_tasks[0].repository_id}")
    gone = signed_in.delete(f"{base}/{other.repository_id}")

    assert kept.status_code == 409
    assert kept.json()["error"]["code"] == "in_frozen_set"
    assert "Frozen" in kept.json()["error"]["message"]
    assert gone.status_code == 204
    assert signed_in.get(f"{_url(owner)}/{draft}").json()["tasks"] == []
    assert len(_version(signed_in, owner, frozen, 1)["items"]) == 3


def test_a_version_downloads_exactly_what_was_frozen(signed_in, owner, db):
    """After a task is edited, version 1 still downloads the old revision,
    with a list of what is in it. The same version downloads as the same
    bytes.
    """
    one, two, _ = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one, two])
    _freeze(signed_in, owner, set_id)
    _edit(db, one)
    url = f"{_url(owner)}/{set_id}/versions/1/download"

    response = signed_in.get(url)

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    manifest = json.loads(archive.read("task-set.json"))
    instructions = [n for n in names if n.endswith("instruction.md")]
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        'filename="Storefront-benchmark-v1.zip"'
        in response.headers["content-disposition"]
    )
    assert len(instructions) == 2
    assert all(b"Reworded" not in archive.read(n) for n in instructions)
    assert (manifest["task_set"], manifest["version"]) == ("Storefront benchmark", 1)
    assert [(t["title"], t["revision"]) for t in manifest["tasks"]] == [
        ("Task 1", 1),
        ("Task 2", 1),
    ]
    assert all(f"{t['folder']}/instruction.md" in names for t in manifest["tasks"])
    assert signed_in.get(url).content == response.content


def test_a_version_with_a_package_that_cannot_be_read_is_not_downloaded_in_part(
    signed_in, owner, db
):
    """Mirrors a damaged stored package. Nothing is downloaded."""
    from task_factory.dal.models import TaskRevision

    one, two, _ = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one, two])
    _freeze(signed_in, owner, set_id)
    revision = db.scalars(
        select(TaskRevision).where(TaskRevision.task_id == two.id)
    ).one()
    revision.package = {"instruction.md": "only this"}
    db.flush()

    response = signed_in.get(f"{_url(owner)}/{set_id}/versions/1/download")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "package_unreadable"


# --- who may do what ---------------------------------------------------------------


def test_task_sets_need_a_session(client, owner):
    """Every route answers 401 without one."""
    base, some = _url(owner), uuid.uuid4()

    assert client.get(base).status_code == 401
    assert _new(client, owner).status_code == 401
    assert client.get(f"{base}/{some}").status_code == 401
    assert client.patch(f"{base}/{some}", json={}).status_code == 401
    assert client.delete(f"{base}/{some}").status_code == 401
    assert (
        client.post(f"{base}/{some}/tasks", json={"task_ids": [str(some)]}).status_code
        == 401
    )
    assert client.delete(f"{base}/{some}/tasks/{some}").status_code == 401
    assert _freeze(client, owner, str(some)).status_code == 401
    assert client.get(f"{base}/{some}/versions/1").status_code == 401
    assert client.get(f"{base}/{some}/versions/1/download").status_code == 401


def test_a_viewer_reads_sets_and_versions_and_changes_and_downloads_nothing(
    signed_in, owner, client, db
):
    """As with tasks: reading is a viewer's, downloading is not."""
    one, two, _ = _tasks(db, owner)
    set_id = _made(signed_in, owner, [one])
    _freeze(signed_in, owner, set_id)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")
    base = f"{_url(owner)}/{set_id}"

    assert [s["name"] for s in client.get(_url(owner)).json()] == [
        "Storefront benchmark"
    ]
    assert client.get(base).status_code == 200
    assert client.get(f"{base}/versions/1").status_code == 200
    assert _new(client, owner, name="Mine").status_code == 403
    assert client.patch(base, json={"name": "x"}).status_code == 403
    assert client.delete(base).status_code == 403
    assert (
        client.post(f"{base}/tasks", json={"task_ids": [str(two.id)]}).status_code
        == 403
    )
    assert client.delete(f"{base}/tasks/{one.id}").status_code == 403
    assert _freeze(client, owner, set_id).status_code == 403
    assert client.get(f"{base}/versions/1/download").status_code == 403


def test_another_workspaces_sets_and_tasks_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a set that is not there. Another workspace's task
    cannot be put in one's own set: it answers like one that does not
    exist.
    """
    theirs = _tasks(db, owner)
    set_id = _made(signed_in, owner, theirs)
    _freeze(signed_in, owner, set_id)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    base = f"{_url(owner)}/{set_id}"
    mine = f"/api/v1/workspaces/{other[1].id}/task-sets"

    assert client.get(base).status_code == 404
    assert client.get(f"{base}/versions/1/download").status_code == 404
    assert client.get(f"{mine}/{set_id}").status_code == 404
    assert client.get(f"{mine}/{set_id}/versions/1").status_code == 404
    stolen = client.post(mine, json={"name": "Mine", "task_ids": [str(theirs[0].id)]})
    assert stolen.status_code == 422
    assert stolen.json()["error"]["code"] == "invalid_tasks"
    assert client.get(mine).json() == []
