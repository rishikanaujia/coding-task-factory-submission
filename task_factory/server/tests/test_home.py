"""Tests for the home page: what needs attention, what is running, and the
month's figures.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    ModelCredential,
    ModelTest,
    ReviewDecision,
    ReviewStatus,
    Role,
    Run,
    RunStatus,
    TaskReview,
    TaskStatus,
    Workspace,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import _run, _task


def _home(client, owner) -> dict:
    response = client.get(f"/api/v1/workspaces/{owner[1].id}/home")
    assert response.status_code == 200, response.text
    return response.json()


def _kinds(body: dict) -> list[str]:
    return [item["kind"] for item in body["attention"]]


def _item(body: dict, kind: str) -> dict:
    return next(item for item in body["attention"] if item["kind"] == kind)


def _recent(db: DbSession, run: Run, status: RunStatus, error: str | None = None):
    now = datetime.now(UTC)
    run.status, run.error = status, error
    run.queued_at, run.finished_at = now - timedelta(hours=1), now
    db.flush()


def _model(db: DbSession, owner, **values) -> ModelCredential:
    model = ModelCredential(
        workspace_id=owner[1].id,
        name=values.pop("name", "Main model"),
        endpoint="https://api.example.com/v1",
        model="m",
        secret=b"x",
        key_version=1,
        **values,
    )
    db.add(model)
    db.flush()
    return model


# --- needs attention ---------------------------------------------------------------


def test_an_empty_workspace_asks_for_a_repository_and_nothing_else(signed_in, owner):
    """The first thing to do. Nothing running, and a month of nothing, with
    the tokens unknown rather than nought.
    """
    body = _home(signed_in, owner)

    assert body["attention"] == [
        {
            "kind": "no_repository",
            "count": 1,
            "name": None,
            "detail": None,
            "link": "/repositories/new",
        }
    ]
    assert body["running"] == []
    month = body["month"]
    assert month["since"].endswith("-01T00:00:00Z")
    assert {k: v for k, v in month.items() if k != "since"} == {
        "runs_started": 0,
        "tasks_accepted": 0,
        "tasks_rejected": 0,
        "tasks_approved": 0,
        "model_tokens": None,
        # Nothing has a known cost yet: unknown, not nought.
        "model_spend": None,
        "currency": "USD",
    }


def test_tasks_awaiting_review_are_counted_and_lead_to_review(signed_in, owner, db):
    """Only accepted tasks nobody has decided on."""
    run = _run(db, owner[1])
    _task(db, run, 1, review=ReviewStatus.AWAITING)
    _task(db, run, 2, review=ReviewStatus.AWAITING)
    _task(db, run, 3, review=ReviewStatus.APPROVED)
    _task(db, run, 4, TaskStatus.REJECTED)

    body = _home(signed_in, owner)

    assert _kinds(body) == ["review_waiting"]
    assert _item(body, "review_waiting") == {
        "kind": "review_waiting",
        "count": 2,
        "name": None,
        "detail": None,
        "link": "/review",
    }


def test_a_repository_whose_newest_check_failed_is_named_with_why(signed_in, owner, db):
    """Its newest check, not an older one: a repository checked again and
    found ready needs nothing.
    """
    broken = _run(db, owner[1], "broken")
    mended = _run(db, owner[1], "mended")
    now = datetime.now(UTC)
    for run, statuses in (
        (broken, [CheckStatus.READY, CheckStatus.FAILED]),
        (mended, [CheckStatus.FAILED, CheckStatus.READY]),
    ):
        db.execute(
            Environment.__table__.delete().where(
                Environment.repository_id == run.repository_id,
                Environment.id != run.environment_id,
            )
        )
        first = db.get(Environment, run.environment_id)
        first.status, first.queued_at = statuses[0], now - timedelta(hours=2)
        db.add(
            Environment(
                workspace_id=owner[1].id,
                repository_id=run.repository_id,
                status=statuses[1],
                error="Installing dependencies failed.",
                queued_at=now - timedelta(hours=1),
            )
        )
    db.flush()

    item = _item(_home(signed_in, owner), "check_failed")

    assert (item["count"], item["name"]) == (1, "broken")
    assert item["detail"] == "Installing dependencies failed."
    assert item["link"] == f"/repositories/{broken.repository_id}"


def test_several_failed_checks_are_counted_and_lead_to_the_list(signed_in, owner, db):
    """With more than one, none is named."""
    for name in ("one", "two"):
        run = _run(db, owner[1], name)
        db.get(Environment, run.environment_id).status = CheckStatus.FAILED
    db.flush()

    item = _item(_home(signed_in, owner), "check_failed")

    assert (item["count"], item["name"], item["link"]) == (2, None, "/repositories")


def test_a_recent_failed_run_is_shown_until_the_repository_is_run_again(
    signed_in, owner, db
):
    """An old failure, or one followed by another run, is history."""
    failed = _run(db, owner[1], "failed")
    _recent(db, failed, RunStatus.FAILED, "The model refused the key.")
    old = _run(db, owner[1], "old")
    _recent(db, old, RunStatus.FAILED, "x")
    old.finished_at = datetime.now(UTC) - timedelta(days=8)
    db.flush()

    before = _item(_home(signed_in, owner), "run_failed")
    later = Run(
        workspace_id=owner[1].id,
        repository_id=failed.repository_id,
        environment_id=failed.environment_id,
        status=RunStatus.COMPLETED,
        settings={"task_count": 1},
        queued_at=datetime.now(UTC),
    )
    db.add(later)
    db.flush()

    assert (before["count"], before["name"]) == (1, "failed")
    assert before["detail"] == "The model refused the key."
    assert before["link"] == f"/runs/{failed.id}"
    assert "run_failed" not in _kinds(_home(signed_in, owner))


def test_what_is_wrong_with_settings_is_shown_to_owners_only(
    signed_in, owner, client, db
):
    """A default model whose test failed, and defaults that cannot be read.
    A model that is not a default, or was never tested, is nobody's problem
    yet. The provider's refusal is not repeated on the home page.
    """
    _run(db, owner[1])
    _model(
        db,
        owner,
        default_for_author=True,
        test_status=ModelTest.FAILED,
        test_message="Error code: 401 - a provider's words",
    )
    _model(db, owner, name="Spare", test_status=ModelTest.FAILED)
    db.get(Workspace, owner[1].id).generation_defaults = {"task_count": 3}
    db.flush()
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    mine = _home(signed_in, owner)
    # The two fixtures are one browser: signing in as someone else replaces
    # the owner's session.
    sign_in_as(client, "edith@example.com")
    theirs = _home(client, owner)

    assert _kinds(mine) == ["model_failing", "defaults_unreadable"]
    assert _item(mine, "model_failing") == {
        "kind": "model_failing",
        "count": 1,
        "name": "Main model",
        "detail": None,
        "link": "/settings/models",
    }
    assert _item(mine, "defaults_unreadable")["link"] == "/settings/defaults"
    assert _kinds(theirs) == []


def test_a_viewer_is_not_asked_to_add_a_repository(signed_in, owner, client, db):
    """They cannot. Editors and owners are asked."""
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert _kinds(_home(client, owner)) == []


# --- running now, and this month ---------------------------------------------------


def test_runs_in_progress_are_listed_with_how_far_they_are(signed_in, owner, db):
    """Queued, running and stopping; newest first; not the ones that ended."""
    done = _run(db, owner[1], "done")
    running = _run(db, owner[1], "running", minutes_ago=5)
    running.status, running.stage, running.started_by = (
        RunStatus.RUNNING,
        "build",
        owner[0].id,
    )
    queued = _run(db, owner[1], "queued")
    queued.status = RunStatus.QUEUED
    _task(db, running, 1)
    _task(db, running, 2, TaskStatus.REJECTED)
    _task(db, running, 3, TaskStatus.PENDING)
    db.flush()

    listed = _home(signed_in, owner)["running"]

    assert [r["repository"]["name"] for r in listed] == ["queued", "running"]
    assert done.status is RunStatus.COMPLETED
    row = listed[1]
    assert (row["status"], row["stage"], row["requested"]) == ("running", "build", 3)
    assert (row["counts"]["accepted"], row["counts"]["rejected"]) == (1, 1)
    assert row["counts"]["remaining"] == 1
    assert row["started_by"]["name"] == "Ada"


def test_the_months_figures_count_this_month_and_this_workspace(signed_in, owner, db):
    """Runs started, tasks the checks decided, tasks approved and still
    approved, and the tokens the runs reported. Last month's and another
    workspace's are not counted.
    """
    now = datetime.now(UTC)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    run = _run(db, owner[1])
    run.queued_at = now
    run.models = {
        "author": {"model": "a", "input_tokens": 1000, "output_tokens": 200},
        "designer": {"model": "d", "input_tokens": 50, "output_tokens": None},
    }
    approved = _task(db, run, 1, finished_at=now)
    undone = _task(db, run, 2, review=ReviewStatus.AWAITING, finished_at=now)
    _task(db, run, 3, TaskStatus.REJECTED, finished_at=now)
    for task in (approved, undone):
        db.add(
            TaskReview(
                workspace_id=owner[1].id,
                task_id=task.id,
                revision=1,
                decision=ReviewDecision.APPROVED,
                user_id=owner[0].id,
                created_at=now,
            )
        )
    earlier = _run(db, owner[1], "earlier")
    earlier.queued_at = start - timedelta(days=3)
    earlier.models = {"author": {"input_tokens": 999999, "output_tokens": 1}}
    _task(db, earlier, 1, finished_at=start - timedelta(days=3))
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = _run(db, other[1], "theirs")
    theirs.queued_at = now
    _task(db, theirs, 1, finished_at=now)
    db.flush()

    month = _home(signed_in, owner)["month"]

    assert {k: v for k, v in month.items() if k != "since"} == {
        "runs_started": 1,
        "tasks_accepted": 2,
        "tasks_rejected": 1,
        "tasks_approved": 1,
        "model_tokens": 1250,
        "model_spend": None,
        "currency": "USD",
    }


def test_runs_that_reported_no_tokens_leave_the_figure_unknown(signed_in, owner, db):
    """Unknown is not nought."""
    run = _run(db, owner[1])
    run.queued_at = datetime.now(UTC)
    run.models = {"author": {"model": "a", "input_tokens": None, "output_tokens": None}}
    db.flush()

    assert _home(signed_in, owner)["month"]["model_tokens"] is None


# --- access ------------------------------------------------------------------------


def test_home_needs_a_session(client, owner):
    """401 without one."""
    assert client.get(f"/api/v1/workspaces/{owner[1].id}/home").status_code == 401


def test_another_workspaces_home_does_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there."""
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    assert client.get(f"/api/v1/workspaces/{owner[1].id}/home").status_code == 404
    assert db.scalars(select(Workspace)).all()
