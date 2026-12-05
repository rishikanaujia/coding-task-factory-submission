"""Tests for notifications: what raises them, who is told, and each person's
own list and preferences.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import notifications
from task_factory.dal.models import (
    Notification,
    Role,
    Run,
    RunStatus,
    TaskStatus,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_members import NEW, NEW_PASSWORD, _accept, _fresh
from task_factory.server.tests.test_members import _token as _invitation
from task_factory.server.tests.test_tasks import _run, _task
from task_factory.utils.generation_defaults import RECOMMENDED


def _url(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/notifications"


def _tell(db: DbSession, owner, user, subject: str = "s", kind=notifications.RUN_ENDED):
    """One notification for `user` in the owner's workspace."""
    told = notifications.notify(
        db,
        owner[1].id,
        [user.id],
        kind,
        subject,
        f"Title {subject}",
        "Body.",
        "/runs/x",
    )
    db.flush()
    return told


def _of(db: DbSession, user) -> list[Notification]:
    db.expire_all()
    return list(
        db.scalars(
            select(Notification)
            .where(Notification.user_id == user.id)
            .order_by(Notification.created_at)
        )
    )


def _ended(db: DbSession, owner, status=RunStatus.COMPLETED, accepted=2, starter=None):
    run = _run(db, owner[1])
    run.status = status
    run.started_by = (starter or owner[0]).id
    for position in range(1, accepted + 1):
        _task(db, run, position)
    _task(db, run, 9, TaskStatus.REJECTED)
    db.flush()
    return run


# --- writing -----------------------------------------------------------------------


def test_a_person_is_told_once_however_often_the_event_is_recorded(owner, db):
    """Mirrors a run that is started again after its worker died and ends a
    second time in the code's eyes.
    """
    assert _tell(db, owner, owner[0]) == 1
    assert _tell(db, owner, owner[0]) == 0

    assert len(_of(db, owner[0])) == 1


def test_someone_who_is_not_in_the_workspace_is_not_told(owner, db):
    """Their account may exist; this workspace is not theirs to hear about."""
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")

    assert _tell(db, owner, other[0]) == 0
    assert notifications.notify(db, owner[1].id, [None], "k", "s", "t", "b", "/") == 0


def test_a_run_that_ends_tells_its_starter_and_tells_the_reviewers_tasks_wait(
    owner, db
):
    """The starter gets one notification that says both. Other editors and
    owners are told tasks are waiting. A viewer, who cannot review, is not.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    vera = add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    run = _ended(db, owner)

    notifications.run_ended(db, run.id)
    notifications.run_ended(db, run.id)

    (mine,) = _of(db, owner[0])
    (theirs,) = _of(db, edith)
    assert (mine.kind, mine.link) == ("run_ended", f"/runs/{run.id}")
    assert mine.title == "Run finished: 2 of 3 tasks accepted"
    assert mine.body == "shop. 2 tasks are waiting for review."
    assert (theirs.kind, theirs.link) == ("review_waiting", "/review")
    assert theirs.title == "2 tasks are waiting for review"
    assert _of(db, vera) == []


def test_a_run_that_accepted_nothing_tells_only_its_starter(owner, db):
    """Failed and stopped runs say so, with what was kept."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    failed = _ended(db, owner, RunStatus.FAILED, accepted=0)

    notifications.run_ended(db, failed.id)

    (mine,) = _of(db, owner[0])
    assert mine.title == "Run failed: 0 tasks accepted before it failed"
    assert mine.body == "shop."
    assert _of(db, edith) == []


def test_a_run_still_in_progress_tells_nobody(owner, db):
    """Called too early by mistake, it must not announce an end."""
    run = _ended(db, owner, RunStatus.RUNNING)

    notifications.run_ended(db, run.id)

    assert _of(db, owner[0]) == []


def test_someone_who_switched_a_kind_off_is_not_told_and_others_are(
    signed_in, owner, client, db
):
    """The choice is read when the notification is written. Switching it
    off removes none that exist, and switching it on again tells again.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    _tell(db, owner, owner[0], "before")
    saved = signed_in.put(
        "/api/v1/account/notification-preferences",
        json={"preferences": [{"kind": "run_ended", "in_app": False}]},
    )

    _tell(db, owner, owner[0], "while off")
    _tell(db, owner, edith, "while off")
    _tell(db, owner, owner[0], "other kind", notifications.REVIEW_WAITING)
    signed_in.put(
        "/api/v1/account/notification-preferences",
        json={"preferences": [{"kind": "run_ended", "in_app": True}]},
    )
    _tell(db, owner, owner[0], "after")

    assert saved.status_code == 200
    assert {p["kind"]: p["in_app"] for p in saved.json()["preferences"]} == {
        "run_ended": False,
        "evaluation_ended": True,
        "model_worse": True,
        "review_waiting": True,
        "edit_ended": True,
        "member_joined": True,
        "member_left": True,
        "spend_limit": True,
        "schedule_skipped": True,
    }
    assert [n.subject for n in _of(db, owner[0])] == ["before", "other kind", "after"]
    assert [n.subject for n in _of(db, edith)] == ["while off"]


def test_old_notifications_are_deleted(owner, db):
    """After ninety days. Newer ones stay."""
    _tell(db, owner, owner[0], "old")
    _tell(db, owner, owner[0], "new")
    old = _of(db, owner[0])[0]
    old.created_at = datetime.now(UTC) - timedelta(days=91)
    db.flush()

    assert notifications.delete_old(db) == 1
    assert [n.subject for n in _of(db, owner[0])] == ["new"]


# --- what the API raises -----------------------------------------------------------


def test_the_owners_are_told_when_someone_joins_and_the_joiner_is_not(
    signed_in, owner, client, db
):
    """ACC-02, NTF-01. Told who and as what."""
    token = _invitation(signed_in, owner)

    accepted = _accept(_fresh(client), token, name="Nadia", password=NEW_PASSWORD)

    (told,) = _of(db, owner[0])
    assert accepted.status_code == 200, accepted.text
    assert (told.kind, told.link) == ("member_joined", "/settings/members")
    assert told.title == "Nadia joined the workspace"
    assert told.body == "Accepted an invitation as an editor."
    assert db.scalars(
        select(Notification).where(Notification.kind == "member_joined")
    ).all() == [told]
    assert NEW not in told.title


def test_the_other_owners_are_told_when_a_member_is_removed(signed_in, owner, db):
    """Not whoever removed them, and not the person removed."""
    second = add_member(db, owner[1], "olga@example.com", Role.OWNER)
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)

    response = signed_in.delete(f"/api/v1/workspaces/{owner[1].id}/members/{edith.id}")

    (told,) = _of(db, second)
    assert response.status_code == 204
    assert told.title == "edith@example.com was removed from the workspace"
    assert told.body == "Removed by Ada."
    assert _of(db, owner[0]) == [] and _of(db, edith) == []


def test_stopping_someone_elses_queued_run_tells_them_and_ones_own_does_not(
    signed_in, owner, db
):
    """A queued run ends at once, in the API. The person who stopped it
    knows; the person who started it may not.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    theirs = _run(db, owner[1])
    theirs.status, theirs.started_by = RunStatus.QUEUED, edith.id
    mine = _run(db, owner[1], "other")
    mine.status, mine.started_by = RunStatus.QUEUED, owner[0].id
    for run in (theirs, mine):
        # A whole record, as the API stores one: the answer shows it.
        run.settings = {**RECOMMENDED, "author_model_id": None}
    db.flush()
    base = f"/api/v1/workspaces/{owner[1].id}/runs"

    for run in (theirs, mine):
        assert signed_in.post(f"{base}/{run.id}/stop").status_code == 200

    (told,) = _of(db, edith)
    assert told.title == "Run stopped: 0 tasks accepted before the stop"
    assert _of(db, owner[0]) == []
    assert db.get(Run, theirs.id).status is RunStatus.STOPPED


# --- reading and marking -----------------------------------------------------------


def test_a_person_lists_their_own_newest_first_with_how_many_are_unread(
    signed_in, owner, db
):
    """And nothing of anyone else's."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    for subject in ("one", "two", "three"):
        _tell(db, owner, owner[0], subject)
    _tell(db, owner, edith, "hers")

    body = signed_in.get(_url(owner)).json()

    assert [n["title"] for n in body["notifications"]] == [
        "Title three",
        "Title two",
        "Title one",
    ]
    assert body["unread"] == 3
    assert set(body["notifications"][0]) == {
        "id",
        "kind",
        "title",
        "body",
        "link",
        "created_at",
        "read",
    }
    assert signed_in.get(_url(owner), params={"limit": 0}).json() == {
        "notifications": [],
        "unread": 3,
    }


def test_marking_some_or_all_as_read_touches_only_ones_own(signed_in, owner, db):
    """An id of someone else's notification changes nothing."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    for subject in ("one", "two", "three"):
        _tell(db, owner, owner[0], subject)
    _tell(db, owner, edith, "hers")
    one, two, _ = _of(db, owner[0])
    (hers,) = _of(db, edith)

    some = signed_in.post(
        f"{_url(owner)}/read",
        json={"ids": [str(one.id), str(hers.id), str(uuid.uuid4())]},
    )
    unread = signed_in.get(_url(owner), params={"unread": True}).json()
    everything = signed_in.post(f"{_url(owner)}/read", json={})

    assert some.json()["unread"] == 2
    assert [n["title"] for n in unread["notifications"]] == ["Title three", "Title two"]
    assert everything.json()["unread"] == 0
    assert all(n["read"] for n in everything.json()["notifications"])
    assert _of(db, edith)[0].read_at is None


def test_a_removed_member_no_longer_sees_what_the_workspace_told_them(
    signed_in, owner, client, db
):
    """The list goes through the workspace's membership check."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    _tell(db, owner, edith)
    # A second browser: the two fixtures are one, and signing in as someone
    # else there would replace the owner's session.
    hers = sign_in_as(_fresh(client), "edith@example.com")
    before = hers.get(_url(owner))

    removed = signed_in.delete(f"/api/v1/workspaces/{owner[1].id}/members/{edith.id}")

    assert before.json()["unread"] == 1
    assert removed.status_code == 204
    assert hers.get(_url(owner)).status_code == 404
    assert hers.post(f"{_url(owner)}/read", json={}).status_code == 404


def test_preferences_list_every_kind_and_refuse_one_that_does_not_exist(
    signed_in, owner
):
    """On by default. A kind left out of a save stays as it is."""
    url = "/api/v1/account/notification-preferences"

    start = signed_in.get(url).json()["preferences"]
    bad = signed_in.put(
        url, json={"preferences": [{"kind": "gossip", "in_app": False}]}
    )
    signed_in.put(url, json={"preferences": [{"kind": "member_left", "in_app": False}]})
    after = signed_in.put(url, json={"preferences": []}).json()["preferences"]

    assert [p["kind"] for p in start] == list(notifications.KINDS)
    assert all(p["in_app"] for p in start)
    assert bad.status_code == 422
    assert [p["kind"] for p in after if not p["in_app"]] == ["member_left"]


def test_notifications_need_a_session(client, owner):
    """Every route answers 401 without one."""
    assert client.get(_url(owner)).status_code == 401
    assert client.post(f"{_url(owner)}/read", json={}).status_code == 401
    assert client.get("/api/v1/account/notification-preferences").status_code == 401
    assert (
        client.put(
            "/api/v1/account/notification-preferences", json={"preferences": []}
        ).status_code
        == 401
    )


def test_another_workspaces_notifications_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there."""
    _tell(db, owner, owner[0])
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    assert client.get(_url(owner)).status_code == 404
    assert client.post(f"{_url(owner)}/read", json={}).status_code == 404
    assert _of(db, owner[0])[0].read_at is None
