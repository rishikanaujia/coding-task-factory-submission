"""Tests for schedules: when one is due, what it starts and as whom, and the
routes that manage them.

No job is run here. The scheduler is called directly, with the jobs it
would send collected in a list.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import notifications, schedules
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Evaluation,
    EvaluationStatus,
    Membership,
    Notification,
    Repository,
    Role,
    Run,
    RunStatus,
    Schedule,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_evaluations import _frozen, _result
from task_factory.server.tests.test_members import _fresh
from task_factory.utils.generation_defaults import RECOMMENDED

SERVER_MODELS = ("server-author-model", "server-designer-model")
MONDAY_3 = {"frequency": "weekly", "weekday": 0, "hour": 3, "minute": 0}


def _url(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/schedules"


def _repository(
    client, owner, db: DbSession, name: str = "itsdangerous", ready=True
) -> str:
    added = client.post(
        f"/api/v1/workspaces/{owner[1].id}/repositories",
        json={"address": f"https://github.com/pallets/{name}"},
    ).json()
    check = db.scalars(
        select(Environment).where(Environment.repository_id == uuid.UUID(added["id"]))
    ).one()
    check.status = CheckStatus.READY if ready else CheckStatus.FAILED
    db.flush()
    return added["id"]


def _recheck(client, owner, **changes):
    return client.post(
        _url(owner), json={"name": "Re-check", "kind": "recheck", **MONDAY_3, **changes}
    )


def _evaluation_schedule(client, owner, set_id: str, **changes):
    body = {
        "name": "Weekly benchmark",
        "kind": "evaluation",
        **MONDAY_3,
        "evaluation": {"task_set_id": set_id, "version": 1, "model_ids": [None]},
    }
    return client.post(_url(owner), json={**body, **changes})


def _run_schedule(client, owner, repository_id: str, **changes):
    body = {
        "name": "Fresh tasks",
        "kind": "run",
        **MONDAY_3,
        "run": {"repository_id": repository_id, "task_count": 6},
    }
    return client.post(_url(owner), json={**body, **changes})


def _row(db: DbSession, response) -> Schedule:
    assert response.status_code == 201, response.text
    db.expire_all()
    return db.get(Schedule, uuid.UUID(response.json()["id"]))


def _due(db: DbSession, schedule: Schedule, minutes_ago: int = 1) -> None:
    schedule.next_run_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    db.commit()


def _run_due(session_factory) -> list[tuple[str, uuid.UUID]]:
    sent: list[tuple[str, uuid.UUID]] = []
    schedules.run_due(session_factory, SERVER_MODELS, lambda k, i: sent.append((k, i)))
    return sent


# --- the timetable -----------------------------------------------------------------


@pytest.mark.parametrize(
    "timetable, after, expected",
    [
        # Later today, and tomorrow when today's time has passed.
        (("daily", None, 3, 0), "2026-12-01T02:59:00", "2026-12-01T03:00:00"),
        (("daily", None, 3, 0), "2026-12-01T03:00:00", "2026-12-02T03:00:00"),
        (("daily", None, 23, 30), "2026-12-31T23:45:00", "2027-01-01T23:30:00"),
        # 1 December 2026 is a Tuesday. Monday is 0.
        (("weekly", 0, 3, 0), "2026-12-01T10:00:00", "2026-12-07T03:00:00"),
        (("weekly", 1, 3, 0), "2026-12-01T02:00:00", "2026-12-01T03:00:00"),
        (("weekly", 1, 3, 0), "2026-12-01T03:00:00", "2026-12-08T03:00:00"),
        (("weekly", 6, 1, 0), "2026-12-01T10:00:00", "2026-12-06T01:00:00"),
        # The first day of the month, across a year's end.
        (("monthly", None, 2, 0), "2026-12-01T01:00:00", "2026-12-01T02:00:00"),
        (("monthly", None, 2, 0), "2026-12-01T02:00:00", "2027-01-01T02:00:00"),
        (("monthly", None, 2, 0), "2026-01-31T12:00:00", "2026-02-01T02:00:00"),
    ],
)
def test_a_timetable_gives_the_next_time_strictly_after_now(timetable, after, expected):
    """Daily, weekly and monthly, in UTC; a time that is exactly now is not
    "next".
    """
    at = datetime.fromisoformat(after).replace(tzinfo=UTC)

    assert schedules.next_time(*timetable, at) == datetime.fromisoformat(
        expected
    ).replace(tzinfo=UTC)


def test_a_timetable_is_said_in_words():
    """As the list shows it, with the time zone."""
    assert schedules.in_words("weekly", 0, 3, 0) == "Every Monday, 03:00 UTC"
    assert schedules.in_words("daily", None, 14, 5) == "Every day, 14:05 UTC"
    assert (
        schedules.in_words("monthly", None, 2, 0) == "First day of the month, 02:00 UTC"
    )


# --- making and managing -----------------------------------------------------------


def test_a_schedule_is_made_with_its_next_time_and_says_what_it_does(
    signed_in, owner, db
):
    """SCH-01, SCH-02. One of each kind, each worded from stored facts."""
    set_id, _ = _frozen(signed_in, owner, db)
    repository_id = _repository(signed_in, owner, db)

    evaluation = _evaluation_schedule(signed_in, owner, set_id).json()
    run = _run_schedule(signed_in, owner, repository_id).json()
    recheck = _recheck(signed_in, owner).json()

    assert (evaluation["does"], evaluation["scope"]) == (
        "Evaluate 1 model",
        "on the 2 tasks of version 1 of Storefront benchmark",
    )
    assert (run["does"], run["scope"]) == (
        "Generate 6 tasks",
        "from the newest ready check of itsdangerous",
    )
    assert (recheck["does"], recheck["scope"]) == (
        "Rebuild and re-test",
        "every repository in the workspace",
    )
    assert recheck["when"] == "Every Monday, 03:00 UTC"
    assert recheck["enabled"] is True and recheck["last"] is None
    next_at = datetime.fromisoformat(recheck["next_run_at"])
    assert next_at > datetime.now(UTC)
    assert (next_at.weekday(), next_at.hour, next_at.minute) == (0, 3, 0)
    assert recheck["created_by"]["name"] == "Ada"
    assert [s["name"] for s in signed_in.get(_url(owner)).json()] == [
        "Fresh tasks",
        "Re-check",
        "Weekly benchmark",
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "recheck", "frequency": "hourly"},
        {"kind": "recheck", "frequency": "weekly", "weekday": None},
        {"kind": "recheck", "hour": 24},
        {"kind": "recheck", "minute": 60},
        {"kind": "evaluation"},
        {"kind": "run"},
        {"kind": "recheck", "run": {"repository_id": str(uuid.uuid4())}},
        {"kind": "deploy"},
    ],
)
def test_a_schedule_that_makes_no_sense_is_refused(signed_in, owner, db, body):
    """More often than daily, a weekly one with no day, a time that does not
    exist, a kind with no choices or with another kind's.
    """
    response = _recheck(signed_in, owner, **body)

    assert response.status_code == 422
    assert db.scalars(select(Schedule)).all() == []


def test_a_schedule_names_only_what_is_in_its_own_workspace(signed_in, owner, db):
    """A version, a model and a repository of another workspace each answer
    like one that does not exist.
    """
    set_id, _ = _frozen(signed_in, owner, db)

    version = _evaluation_schedule(
        signed_in,
        owner,
        set_id,
        evaluation={"task_set_id": set_id, "version": 9, "model_ids": [None]},
    )
    model = _evaluation_schedule(
        signed_in,
        owner,
        set_id,
        evaluation={
            "task_set_id": set_id,
            "version": 1,
            "model_ids": [str(uuid.uuid4())],
        },
    )
    repository = _run_schedule(signed_in, owner, str(uuid.uuid4()))

    assert [r.json()["error"]["code"] for r in (version, model, repository)] == [
        "invalid_version",
        "invalid_model",
        "invalid_repository",
    ]


def test_a_schedule_is_switched_off_and_on_renamed_retimed_and_deleted(
    signed_in, owner, db
):
    """SCH-02. Off: nothing next. On again: a next time by its timetable."""
    schedule_id = _recheck(signed_in, owner).json()["id"]
    url = f"{_url(owner)}/{schedule_id}"

    off = signed_in.patch(url, json={"enabled": False}).json()
    on = signed_in.patch(
        url,
        json={"enabled": True, "name": " Nightly ", "frequency": "daily", "hour": 1},
    ).json()
    deleted = signed_in.delete(url)

    assert (off["enabled"], off["next_run_at"]) == (False, None)
    assert (on["name"], on["when"]) == ("Nightly", "Every day, 01:00 UTC")
    assert on["weekday"] is None and on["next_run_at"] is not None
    assert deleted.status_code == 204
    assert signed_in.get(url).status_code == 404


# --- what a due schedule starts ----------------------------------------------------


def test_a_due_recheck_starts_a_check_of_every_repository_once(
    signed_in, owner, session_factory, db
):
    """SCH-01. As its maker, with the jobs sent after the commit. A second
    pass of the scheduler starts nothing: its next time has moved on.
    """
    first = _repository(signed_in, owner, db, "itsdangerous")
    second = _repository(signed_in, owner, db, "click", ready=False)
    schedule = _row(db, _recheck(signed_in, owner))
    _due(db, schedule)

    sent = _run_due(session_factory)
    again = _run_due(session_factory)

    db.expire_all()
    checks = db.scalars(
        select(Environment).where(Environment.status == CheckStatus.QUEUED)
    ).all()
    assert {str(c.repository_id) for c in checks} == {first, second}
    assert all(c.requested_by == owner[0].id for c in checks)
    assert sorted(sent) == sorted(("check", c.id) for c in checks)
    assert again == []
    schedule = db.get(Schedule, schedule.id)
    assert (schedule.last_outcome, schedule.last_detail) == (
        "started",
        "Started a check of 2 repositories.",
    )
    assert schedule.next_run_at > datetime.now(UTC)


def test_a_due_evaluation_schedule_starts_an_evaluation_as_its_maker(
    signed_in, owner, session_factory, db
):
    """Exactly what "New evaluation" would start, named after the schedule
    and marked as the schedule's.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule = _row(db, _evaluation_schedule(signed_in, owner, set_id))
    _due(db, schedule)

    sent = _run_due(session_factory)

    db.expire_all()
    evaluation = db.scalars(select(Evaluation)).one()
    assert sent == [("evaluation", evaluation.id)]
    assert (evaluation.name, evaluation.started_by) == ("Weekly benchmark", owner[0].id)
    assert evaluation.schedule_id == schedule.id
    assert evaluation.status is EvaluationStatus.QUEUED
    assert evaluation.models[0]["model"] == "server-author-model"
    assert db.get(Schedule, schedule.id).last_evaluation_id == evaluation.id


def test_a_due_run_schedule_starts_a_run_with_the_workspaces_defaults(
    signed_in, owner, session_factory, db
):
    """What the form would start: the task count it was given, the
    workspace's defaults for the rest.
    """
    repository_id = _repository(signed_in, owner, db)
    schedule = _row(db, _run_schedule(signed_in, owner, repository_id))
    _due(db, schedule)

    sent = _run_due(session_factory)

    db.expire_all()
    run = db.scalars(select(Run)).one()
    assert sent == [("run", run.id)]
    assert (run.started_by, run.schedule_id) == (owner[0].id, schedule.id)
    assert run.settings["task_count"] == 6
    assert run.settings["max_repairs"] == RECOMMENDED["max_repairs"]


def test_a_schedule_whose_last_work_is_still_going_is_skipped_not_queued(
    signed_in, owner, session_factory, db
):
    """SCH-04. Never a second copy. It says so, and waits for its next
    time.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule = _row(db, _evaluation_schedule(signed_in, owner, set_id))
    _due(db, schedule)
    first = _run_due(session_factory)
    _due(db, db.get(Schedule, schedule.id))

    second = _run_due(session_factory)

    db.expire_all()
    schedule = db.get(Schedule, schedule.id)
    assert len(first) == 1 and second == []
    assert len(db.scalars(select(Evaluation)).all()) == 1
    assert (schedule.last_outcome, schedule.last_detail) == (
        "skipped",
        "The evaluation it started last time is still going.",
    )


def test_a_start_a_person_would_be_refused_is_refused_in_the_same_words(
    signed_in, owner, session_factory, db
):
    """The repository's newest check has failed since. The schedule records
    the refusal a person would have been shown, and starts nothing.
    """
    repository_id = _repository(signed_in, owner, db)
    schedule = _row(db, _run_schedule(signed_in, owner, repository_id))
    db.scalars(select(Environment)).one().status = CheckStatus.FAILED
    _due(db, schedule)
    by_hand = signed_in.post(
        f"/api/v1/workspaces/{owner[1].id}/runs", json={"repository_id": repository_id}
    )

    sent = _run_due(session_factory)

    db.expire_all()
    schedule = db.get(Schedule, schedule.id)
    assert sent == [] and db.scalars(select(Run)).all() == []
    assert schedule.last_outcome == "refused"
    assert schedule.last_detail == by_hand.json()["error"]["message"]
    assert schedule.enabled is True


def test_times_missed_while_the_product_was_down_are_started_once(
    signed_in, owner, session_factory, db
):
    """Three weeks late: one start, and then its next time is in the
    future, not three weeks ago plus one.
    """
    _repository(signed_in, owner, db)
    schedule = _row(db, _recheck(signed_in, owner))
    _due(db, schedule, minutes_ago=60 * 24 * 21)

    first = _run_due(session_factory)
    db.scalars(select(Environment)).all()
    second = _run_due(session_factory)

    assert len(first) == 1 and second == []
    db.expire_all()
    assert db.get(Schedule, schedule.id).next_run_at > datetime.now(UTC)


def test_a_schedule_that_is_off_or_not_yet_due_starts_nothing(
    signed_in, owner, session_factory, db
):
    """Switched off with a time in the past; and on, with a time to come."""
    _repository(signed_in, owner, db)
    off = _row(db, _recheck(signed_in, owner, name="Off"))
    _row(db, _recheck(signed_in, owner, name="Later"))
    off.enabled = False
    _due(db, off)

    assert _run_due(session_factory) == []


# --- whose work it is --------------------------------------------------------------


@pytest.mark.parametrize("how", ["viewer", "removed"])
def test_a_schedule_whose_maker_can_no_longer_start_work_is_paused(
    signed_in, owner, client, session_factory, db, how
):
    """SCH-05. Made by an editor who is now a viewer, or gone. It starts
    nothing and is paused with the reason, so it does not fail every week.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    hers = sign_in_as(_fresh(client), "edith@example.com")
    _repository(signed_in, owner, db)
    schedule = _row(db, _recheck(hers, owner))
    membership = db.scalars(
        select(Membership).where(Membership.user_id == edith.id)
    ).one()
    if how == "viewer":
        membership.role = Role.VIEWER
    else:
        db.delete(membership)
    _due(db, schedule)

    sent = _run_due(session_factory)

    db.expire_all()
    schedule = db.get(Schedule, schedule.id)
    assert sent == []
    assert (schedule.enabled, schedule.next_run_at) == (False, None)
    assert "can no longer start work" in schedule.paused_reason
    assert (
        db.scalars(
            select(Environment).where(Environment.status == CheckStatus.QUEUED)
        ).all()
        == []
    )


def test_removing_a_member_pauses_their_schedules_and_switching_one_on_takes_it_over(
    signed_in, owner, client, db
):
    """At the moment they are removed, not at the next due time. Whoever
    switches it on again becomes its maker: its work is then theirs.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    hers = sign_in_as(_fresh(client), "edith@example.com")
    theirs = _recheck(hers, owner, name="Hers").json()["id"]
    mine = _recheck(signed_in, owner, name="Mine").json()["id"]

    signed_in.delete(f"/api/v1/workspaces/{owner[1].id}/members/{edith.id}")

    listed = {s["name"]: s for s in signed_in.get(_url(owner)).json()}
    assert listed["Hers"]["enabled"] is False
    assert "has left the workspace" in listed["Hers"]["paused_reason"]
    assert listed["Mine"]["enabled"] is True
    taken = signed_in.patch(f"{_url(owner)}/{theirs}", json={"enabled": True}).json()
    assert (taken["enabled"], taken["paused_reason"]) == (True, None)
    assert taken["created_by"]["name"] == "Ada"
    assert mine


# --- run now -----------------------------------------------------------------------


def test_run_now_starts_the_work_as_its_maker_and_keeps_its_next_time(
    signed_in, owner, jobs, db
):
    """By the same rules as when it is due. The job is sent after the
    commit.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    before = signed_in.get(f"{_url(owner)}/{schedule_id}").json()["next_run_at"]

    response = signed_in.post(f"{_url(owner)}/{schedule_id}/run")

    body = response.json()
    evaluation = db.scalars(select(Evaluation)).one()
    assert response.status_code == 200, response.text
    assert jobs.evaluations == [evaluation.id]
    assert body["next_run_at"] == before
    assert (body["last"]["outcome"], body["last"]["status"]) == ("started", "queued")
    assert body["last"]["evaluation_id"] == str(evaluation.id)


def test_run_now_says_why_when_the_work_may_not_start(signed_in, owner, jobs, db):
    """A second "Run now" while the first evaluation is still going. The
    reason is the answer, and it is recorded on the schedule.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    signed_in.post(f"{_url(owner)}/{schedule_id}/run")

    again = signed_in.post(f"{_url(owner)}/{schedule_id}/run")

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "could_not_start"
    assert "still going" in again.json()["error"]["message"]
    assert len(jobs.evaluations) == 1
    last = signed_in.get(f"{_url(owner)}/{schedule_id}").json()["last"]
    assert last["outcome"] == "skipped"
    # Mirrors what the running product showed: the skipped time must not
    # hide the evaluation the schedule started before it.
    assert last["evaluation_id"] == str(jobs.evaluations[0])
    assert last["status"] == "queued"


def test_a_runs_last_time_says_how_it_went(signed_in, owner, db):
    """The run it started, how that stands, and what it accepted."""
    from task_factory.dal.models import TaskStatus
    from task_factory.server.tests.test_tasks import _task

    repository_id = _repository(signed_in, owner, db)
    schedule_id = _run_schedule(signed_in, owner, repository_id).json()["id"]
    signed_in.post(f"{_url(owner)}/{schedule_id}/run")
    run = db.scalars(select(Run)).one()
    run.status = RunStatus.COMPLETED
    for position in (1, 2):
        _task(db, run, position)
    _task(db, run, 3, TaskStatus.REJECTED)
    db.flush()

    last = signed_in.get(f"{_url(owner)}/{schedule_id}").json()["last"]

    assert (last["run_id"], last["status"]) == (str(run.id), "completed")
    assert last["summary"] == "2 of 3 accepted"


# --- when a model gets worse -------------------------------------------------------


def _scheduled(db: DbSession, client, owner, schedule_id: str) -> Evaluation:
    """An evaluation the schedule started, completed. Results are added by
    the test.
    """
    assert client.post(f"{_url(owner)}/{schedule_id}/run").status_code == 200
    evaluation = db.scalars(
        select(Evaluation).order_by(Evaluation.queued_at.desc())
    ).first()
    return evaluation


def _complete(db: DbSession, evaluation: Evaluation, tasks, outcomes) -> None:
    for task, outcome in zip(tasks, outcomes, strict=True):
        _result(db, str(evaluation.id), task, "server", outcome)
    evaluation.status = EvaluationStatus.COMPLETED
    db.flush()
    notifications.evaluation_ended(db, evaluation.id)
    db.flush()


def test_a_model_that_solved_fewer_tasks_than_last_time_tells_the_people_who_listen(
    signed_in, owner, db
):
    """NTF-02. The second scheduled evaluation solved one where the first
    solved two. The maker and the other editor are told how many before and
    now, with the comparison to open; a viewer is not.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    vera = add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    set_id, tasks = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    first = _scheduled(db, signed_in, owner, schedule_id)
    _complete(db, first, tasks, ("solved", "solved"))
    second = _scheduled(db, signed_in, owner, schedule_id)

    _complete(db, second, tasks, ("solved", "tests_failed"))

    told = db.scalars(
        select(Notification).where(Notification.kind == "model_worse")
    ).all()
    assert {n.user_id for n in told} == {owner[0].id, edith.id}
    assert vera.id not in {n.user_id for n in told}
    one = told[0]
    assert one.title == "The server's model solved fewer tasks than last time"
    assert one.body == "Weekly benchmark: solved 1 of 2, down from 2."
    assert one.link == f"/evaluations/compare?a={first.id}&b={second.id}"


@pytest.mark.parametrize("outcomes", [("solved", "solved"), ("solved", "tests_failed")])
def test_a_model_that_did_as_well_or_had_nothing_before_it_tells_nobody(
    signed_in, owner, db, outcomes
):
    """As many solved as last time, and a first evaluation with none to
    compare with.
    """
    set_id, tasks = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    first = _scheduled(db, signed_in, owner, schedule_id)
    _complete(db, first, tasks, ("solved", "tests_failed"))
    second = _scheduled(db, signed_in, owner, schedule_id)

    _complete(db, second, tasks, outcomes)

    assert (
        db.scalars(select(Notification).where(Notification.kind == "model_worse")).all()
        == []
    )


def test_an_evaluation_a_person_started_is_not_compared_with_anything(
    signed_in, owner, db
):
    """Only a schedule's evaluations are watched: a person who starts one
    is looking at it.
    """
    from task_factory.server.tests.test_evaluations import _start

    set_id, tasks = _frozen(signed_in, owner, db)
    for outcomes in (("solved", "solved"), ("tests_failed", "tests_failed")):
        evaluation_id = _start(signed_in, owner, set_id).json()["id"]
        _complete(db, db.get(Evaluation, uuid.UUID(evaluation_id)), tasks, outcomes)

    assert (
        db.scalars(select(Notification).where(Notification.kind == "model_worse")).all()
        == []
    )


# --- who may do what ---------------------------------------------------------------


def test_schedules_need_a_session(client, owner):
    """Every route answers 401 without one."""
    some = uuid.uuid4()

    assert client.get(_url(owner)).status_code == 401
    assert _recheck(client, owner).status_code == 401
    assert client.get(f"{_url(owner)}/{some}").status_code == 401
    assert client.patch(f"{_url(owner)}/{some}", json={}).status_code == 401
    assert client.delete(f"{_url(owner)}/{some}").status_code == 401
    assert client.post(f"{_url(owner)}/{some}/run").status_code == 401


def test_a_viewer_sees_schedules_and_changes_and_starts_nothing(
    signed_in, owner, client, jobs, db
):
    """Starting work is an editor's."""
    schedule_id = _recheck(signed_in, owner).json()["id"]
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")
    url = f"{_url(owner)}/{schedule_id}"

    assert [s["name"] for s in client.get(_url(owner)).json()] == ["Re-check"]
    assert client.get(url).status_code == 200
    assert _recheck(client, owner, name="Mine").status_code == 403
    assert client.patch(url, json={"enabled": False}).status_code == 403
    assert client.delete(url).status_code == 403
    assert client.post(f"{url}/run").status_code == 403
    assert jobs.checks == []


def test_another_workspaces_schedules_do_not_exist(signed_in, owner, client, db):
    """The same 404 as one that is not there, and nothing changes."""
    schedule_id = _recheck(signed_in, owner).json()["id"]
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = f"/api/v1/workspaces/{other[1].id}/schedules"

    assert client.get(f"{_url(owner)}/{schedule_id}").status_code == 404
    assert client.get(f"{mine}/{schedule_id}").status_code == 404
    assert (
        client.patch(f"{mine}/{schedule_id}", json={"enabled": False}).status_code
        == 404
    )
    assert client.delete(f"{mine}/{schedule_id}").status_code == 404
    assert client.post(f"{mine}/{schedule_id}/run").status_code == 404
    assert client.get(mine).json() == []
    assert db.get(Schedule, uuid.UUID(schedule_id)).enabled is True


# --- a schedule that watches a branch (P13) ----------------------------------------


def _watch(client, owner, repository_id: str | None, kind: str = "recheck", **changes):
    body = {"name": "On a push", "kind": kind, "trigger": "branch"}
    if kind == "run":
        body["run"] = {"repository_id": repository_id, "task_count": 2}
    else:
        body["repository_id"] = repository_id
    return client.post(_url(owner), json={**body, **changes})


def test_a_schedule_can_watch_a_branch_instead_of_having_a_timetable(
    signed_in, owner, db
):
    """SCH-01. It has no next time and no timetable; it says what it waits
    for and what it will do, and has seen nothing yet.
    """
    repository_id = _repository(signed_in, owner, db)

    recheck = _watch(signed_in, owner, repository_id)
    then_run = _watch(signed_in, owner, repository_id, "run", name="Then generate")

    body = recheck.json()
    assert recheck.status_code == 201, recheck.text
    assert (body["trigger"], body["when"]) == (
        "branch",
        "When the default branch of itsdangerous changes",
    )
    assert (body["does"], body["scope"]) == (
        "Rebuild and re-test",
        "itsdangerous at its new commit",
    )
    assert (body["frequency"], body["hour"], body["next_run_at"]) == (None, None, None)
    assert body["watching"] == {
        "repository_id": repository_id,
        "repository_name": "itsdangerous",
        "branch": None,
        "seen_commit": None,
        "looked_at": None,
        "problem": None,
        "waiting_for_check": False,
    }
    assert then_run.json()["does"] == "Rebuild and re-test, then generate 2 tasks"
    assert then_run.json()["watching"]["repository_id"] == repository_id
    # A timetable schedule is as before, and watches nothing.
    timed = _recheck(signed_in, owner, name="Timed").json()
    assert (timed["trigger"], timed["watching"]) == ("timetable", None)


def test_a_named_branch_is_said_by_its_name(signed_in, owner, db):
    """The repository follows a branch other than its default."""
    repository_id = _repository(signed_in, owner, db)
    db.get(Repository, uuid.UUID(repository_id)).ref = "release"
    db.flush()

    body = _watch(signed_in, owner, repository_id).json()

    assert body["when"] == "When release of itsdangerous changes"
    assert body["watching"]["branch"] == "release"


def test_a_branch_schedule_that_makes_no_sense_is_refused(signed_in, owner, db):
    """An evaluation, which no branch changes; a timetable as well; no
    repository; another workspace's; a repository pinned to a commit; a
    timetable schedule that names a repository to watch; a run that watches
    a repository other than the one it runs on.
    """
    repository_id = _repository(signed_in, owner, db)
    other_repository = _repository(signed_in, owner, db, "click")
    set_id, _ = _frozen(signed_in, owner, db)
    stranger = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    elsewhere = Repository(
        workspace_id=stranger[1].id, name="theirs", address="https://github.com/x/y"
    )
    db.add(elsewhere)
    db.flush()

    answers = {
        "evaluation": _evaluation_schedule(
            signed_in,
            owner,
            set_id,
            trigger="branch",
            frequency=None,
            weekday=None,
            hour=None,
            minute=None,
        ),
        "timetable too": _watch(signed_in, owner, repository_id, **MONDAY_3),
        "no repository": _watch(signed_in, owner, None),
        "another workspace's": _watch(signed_in, owner, str(elsewhere.id)),
        "watched elsewhere": signed_in.post(
            _url(owner),
            json={
                "name": "x",
                "kind": "run",
                "trigger": "branch",
                "run": {"repository_id": repository_id},
                "repository_id": other_repository,
            },
        ),
        "timed, watching": _recheck(signed_in, owner, repository_id=repository_id),
    }
    db.get(Repository, uuid.UUID(repository_id)).ref = "a" * 40
    db.flush()
    answers["pinned"] = _watch(signed_in, owner, repository_id)

    assert {name: r.status_code for name, r in answers.items()} == dict.fromkeys(
        answers, 422
    )
    codes = {name: r.json()["error"]["code"] for name, r in answers.items()}
    assert codes == {
        "evaluation": "invalid_trigger",
        "timetable too": "invalid_trigger",
        "no repository": "invalid_repository",
        "another workspace's": "invalid_repository",
        "watched elsewhere": "invalid_repository",
        "timed, watching": "invalid_trigger",
        "pinned": "pinned_commit",
    }
    assert "never changes" in answers["pinned"].json()["error"]["message"]
    assert db.scalars(select(Schedule)).all() == []


def test_a_timetable_schedule_still_needs_its_timetable(signed_in, owner):
    """Leaving the trigger out means a timetable, which must then be given."""
    response = signed_in.post(_url(owner), json={"name": "x", "kind": "recheck"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "timetable_required"


def test_switching_a_branch_schedule_on_again_takes_the_branch_as_it_is_then(
    signed_in, owner, db
):
    """What it had seen is forgotten, so changes made while it was off
    start nothing: the next look only records. A timetable cannot be given
    to it.
    """
    repository_id = _repository(signed_in, owner, db)
    schedule = _row(db, _watch(signed_in, owner, repository_id))
    schedule.seen_commit, schedule.looked_at = "1" * 40, datetime.now(UTC)
    schedule.look_error = "The host did not answer."
    db.flush()
    url = f"{_url(owner)}/{schedule.id}"

    off = signed_in.patch(url, json={"enabled": False}).json()
    on = signed_in.patch(url, json={"enabled": True, "name": "Renamed"}).json()
    timed = signed_in.patch(url, json={"frequency": "daily", "hour": 1})

    assert (off["enabled"], on["enabled"], on["name"]) == (False, True, "Renamed")
    assert (on["watching"]["seen_commit"], on["watching"]["looked_at"]) == (None, None)
    assert on["watching"]["problem"] is None and on["next_run_at"] is None
    assert timed.status_code == 422
    assert timed.json()["error"]["code"] == "invalid_trigger"


def test_run_now_on_a_branch_schedule_checks_the_repository_now(
    signed_in, owner, jobs, db
):
    """Without waiting for a change. One that generates says a run follows,
    and the list shows it is waiting for the check.
    """
    repository_id = _repository(signed_in, owner, db)
    schedule_id = _watch(signed_in, owner, repository_id, "run").json()["id"]
    jobs.checks.clear()

    response = signed_in.post(f"{_url(owner)}/{schedule_id}/run")

    body = response.json()
    assert response.status_code == 200, response.text
    assert len(jobs.checks) == 1 and jobs.runs == []
    assert body["last"]["detail"] == (
        "Started a check of itsdangerous; a run follows when it is ready."
    )
    assert body["watching"]["waiting_for_check"] is True


def test_removing_a_repository_removes_the_schedules_that_watch_it(
    signed_in, owner, db
):
    """A schedule that watches nothing would be noise."""
    repository_id = _repository(signed_in, owner, db)
    _watch(signed_in, owner, repository_id)
    _recheck(signed_in, owner, name="Timed")

    removed = signed_in.delete(
        f"/api/v1/workspaces/{owner[1].id}/repositories/{repository_id}"
    )

    assert removed.status_code == 204, removed.text
    assert [s["name"] for s in signed_in.get(_url(owner)).json()] == ["Timed"]


def test_a_viewer_cannot_make_a_branch_schedule_and_another_workspace_sees_none(
    signed_in, owner, client, db
):
    """As for any schedule."""
    repository_id = _repository(signed_in, owner, db)
    schedule_id = _watch(signed_in, owner, repository_id).json()["id"]
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")

    viewer = sign_in_as(_fresh(client), "vera@example.com")
    assert _watch(viewer, owner, repository_id).status_code == 403
    assert viewer.get(f"{_url(owner)}/{schedule_id}").status_code == 200
    bob = sign_in_as(_fresh(client), "bob@example.com")
    assert bob.get(f"{_url(owner)}/{schedule_id}").status_code == 404
    assert _watch(bob, other, repository_id).json()["error"]["code"] == (
        "invalid_repository"
    )
