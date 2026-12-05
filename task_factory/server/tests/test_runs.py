"""Tests for starting, reading and stopping runs.

The worker is not involved: where a test needs a run that has progressed, it
writes what a worker would have written.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import events
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Repository,
    Role,
    Run,
    RunEvent,
    RunStatus,
    Task,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as

ADDRESS = "https://github.com/pallets/itsdangerous"


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/runs"


def _repositories(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/repositories"


def _repository(
    client, owner, db: DbSession, status=CheckStatus.READY, name="itsdangerous"
) -> str:
    """A repository whose newest check has the given status. Returns its id."""
    added = client.post(_repositories(owner), json={"address": ADDRESS, "name": name})
    assert added.status_code == 201, added.text
    check = db.scalars(
        select(Environment)
        .where(Environment.repository_id == uuid.UUID(added.json()["id"]))
        .order_by(Environment.queued_at.desc())
    ).first()
    check.status = status
    check.commit = "672971d66a2ef9f85151e53283113f33d642dabd"
    db.flush()
    return added.json()["id"]


def _start(client, owner, repository_id: str, **body):
    return client.post(_base(owner), json={"repository_id": repository_id, **body})


def _row(db: DbSession, run_id: str) -> Run:
    db.expire_all()
    return db.get(Run, uuid.UUID(run_id))


def _task(db: DbSession, run: Run, position: int, status: TaskStatus, **values) -> Task:
    task = Task(
        workspace_id=run.workspace_id,
        run_id=run.id,
        repository_id=run.repository_id,
        position=position,
        slug=f"{position:03d}-task",
        title=f"Task {position}",
        type="feature",
        size="small",
        area="src/a.py",
        spec={},
        status=status,
        **values,
    )
    db.add(task)
    db.flush()
    return task


# --- starting ----------------------------------------------------------------------


def test_starting_a_run_stores_it_and_sends_one_job(
    signed_in, owner, jobs, db: DbSession
):
    """The plain case: 202, queued, tied to the ready check and its commit,
    with the engine's defaults for whatever was not given.
    """
    repository_id = _repository(signed_in, owner, db)

    response = _start(signed_in, owner, repository_id)

    body = response.json()
    run = _row(db, body["id"])
    assert response.status_code == 202, response.text
    assert body["status"] == "queued"
    assert body["repository"] == {"id": repository_id, "name": "itsdangerous"}
    assert body["commit"] == "672971d66a2ef9f85151e53283113f33d642dabd"
    assert body["requested"] == 3
    assert body["settings"] == {
        "task_count": 3,
        "types": ["feature", "behaviour_change", "bug_fix"],
        "sizes": ["small", "medium", "large"],
        "max_repairs": 2,
        "validation_runs": 2,
        "blind_solve": True,
        "partial_patch": True,
        # The workspace's, which here is the recommended one.
        "duplicate_percent": 60,
        # No saved model was chosen and the workspace has no default, so the
        # run uses the server's own.
        "author_model_id": None,
        "designer_model_id": None,
    }
    assert body["started_by"] == {"id": str(owner[0].id), "name": "Ada"}
    assert body["tasks"] == [] and body["models"] == []
    assert body["counts"] == {
        "proposed": None,
        "dropped_as_duplicate": None,
        "dropped_as_invalid": None,
        "accepted": 0,
        "rejected": 0,
        "remaining": 0,
        "skipped": 0,
    }
    assert jobs.runs == [run.id]
    assert run.workspace_id == owner[1].id
    assert run.environment.status is CheckStatus.READY


def test_what_was_asked_for_is_stored_as_given(signed_in, owner, db: DbSession):
    """RUN-01: count, types, sizes, repair attempts, test runs and the two
    advisory checks.
    """
    repository_id = _repository(signed_in, owner, db)

    response = _start(
        signed_in,
        owner,
        repository_id,
        task_count=7,
        types=["bug_fix"],
        sizes=["small", "medium"],
        max_repairs=0,
        validation_runs=3,
        blind_solve=False,
        partial_patch=False,
    )

    assert response.status_code == 202
    assert _row(db, response.json()["id"]).settings == {
        "task_count": 7,
        "types": ["bug_fix"],
        "sizes": ["small", "medium"],
        "max_repairs": 0,
        "validation_runs": 3,
        "blind_solve": False,
        "partial_patch": False,
        "duplicate_percent": 60,
        "author_model_id": None,
        "designer_model_id": None,
        # The limits it will run under, as the workspace has them now.
        "sandbox": {
            "time_limit_minutes": 15,
            "memory_gb": 4,
            "cpus": 2,
            "python_versions": ["3.9", "3.10", "3.11", "3.12", "3.13"],
        },
    }


def test_the_job_is_sent_only_after_the_run_is_committed(
    signed_in, owner, jobs, db: DbSession, monkeypatch
):
    """A worker that received the job before the row was committed would not
    find it.
    """
    repository_id = _repository(signed_in, owner, db)
    order: list[str] = []
    commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (order.append("commit"), commit())[1])
    monkeypatch.setattr(jobs, "generate_run", lambda run_id: order.append("send"))

    _start(signed_in, owner, repository_id)

    assert order.index("commit") < order.index("send")
    assert "commit" not in order[order.index("send") :][:1]


@pytest.mark.parametrize(
    "status", [CheckStatus.QUEUED, CheckStatus.RUNNING, CheckStatus.FAILED]
)
def test_a_repository_without_a_ready_check_cannot_be_run(
    signed_in, owner, jobs, db: DbSession, status
):
    """Tasks are judged against a check's baseline, so there must be one."""
    repository_id = _repository(signed_in, owner, db, status)

    response = _start(signed_in, owner, repository_id)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "environment_not_ready"
    assert jobs.runs == []
    assert db.scalars(select(Run)).all() == []


def test_the_newest_check_is_the_one_that_counts(signed_in, owner, db: DbSession):
    """An older check was ready, but the repository has been checked again
    and that check failed: its commands no longer work.
    """
    repository_id = _repository(signed_in, owner, db)
    db.add(
        Environment(
            workspace_id=owner[1].id,
            repository_id=uuid.UUID(repository_id),
            status=CheckStatus.FAILED,
            queued_at=datetime.now(UTC) + timedelta(seconds=5),
        )
    )
    db.flush()

    assert _start(signed_in, owner, repository_id).status_code == 409


def test_a_repository_has_one_run_in_progress_at_a_time(
    signed_in, owner, jobs, db: DbSession
):
    """A second is refused while the first is queued, running or stopping,
    and allowed once it has ended.
    """
    repository_id = _repository(signed_in, owner, db)
    first = _start(signed_in, owner, repository_id).json()["id"]

    for status in (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.STOPPING):
        _row(db, first).status = status
        db.flush()
        refused = _start(signed_in, owner, repository_id)
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "run_in_progress"

    _row(db, first).status = RunStatus.COMPLETED
    db.flush()
    assert _start(signed_in, owner, repository_id).status_code == 202
    assert len(jobs.runs) == 2


def test_a_repository_that_is_not_in_the_workspace_cannot_be_run(
    signed_in, owner, client, db: DbSession
):
    """Another workspace's repository answers like one that does not exist."""
    repository_id = _repository(signed_in, owner, db)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    url = f"/api/v1/workspaces/{other[1].id}/runs"

    theirs = client.post(url, json={"repository_id": repository_id})
    unknown = client.post(url, json={"repository_id": str(uuid.uuid4())})

    assert theirs.status_code == unknown.status_code == 422
    assert theirs.json()["error"]["code"] == "invalid_repository"
    assert theirs.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert db.scalars(select(Run)).all() == []


@pytest.mark.parametrize(
    "body",
    [
        {"task_count": 0},
        {"task_count": 21},
        {"types": []},
        {"types": ["refactor"]},
        {"sizes": ["huge"]},
        {"max_repairs": 6},
        {"validation_runs": 0},
    ],
)
def test_values_outside_the_limits_are_refused(signed_in, owner, db: DbSession, body):
    """Each limit, and the names of the types and sizes."""
    repository_id = _repository(signed_in, owner, db)

    assert _start(signed_in, owner, repository_id, **body).status_code == 422


@pytest.mark.parametrize(
    "name",
    [
        "patch_applies",
        "new_tests_pass_with_patch",
        "new_tests_fail_without_patch",
        "existing_tests_still_pass",
        "new_tests_stable_across_runs",
        "instruction_has_no_solution_code",
    ],
)
def test_no_request_can_switch_off_a_hard_check(signed_in, owner, db: DbSession, name):
    """The six hard checks are not settings. Naming one is refused outright,
    not ignored, so nobody can believe they turned it off.
    """
    repository_id = _repository(signed_in, owner, db)

    response = _start(signed_in, owner, repository_id, **{name: False})

    assert response.status_code == 422
    assert db.scalars(select(Run)).all() == []


# --- who may do what -----------------------------------------------------------------


def test_runs_need_a_session(client, owner):
    """Every route answers 401 without one."""
    some_id = uuid.uuid4()

    assert client.get(_base(owner)).status_code == 401
    assert _start(client, owner, str(some_id)).status_code == 401
    assert client.get(f"{_base(owner)}/{some_id}").status_code == 401
    assert client.post(f"{_base(owner)}/{some_id}/stop").status_code == 401
    assert client.get(f"{_base(owner)}/{some_id}/events").status_code == 401


def test_a_viewer_reads_runs_and_starts_or_stops_none(
    signed_in, owner, client, jobs, db: DbSession
):
    """A viewer sees everything and changes nothing."""
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert client.get(_base(owner)).status_code == 200
    assert client.get(f"{_base(owner)}/{run_id}").status_code == 200
    assert client.get(f"{_base(owner)}/{run_id}/events").status_code == 200
    assert _start(client, owner, repository_id).status_code == 403
    assert client.post(f"{_base(owner)}/{run_id}/stop").status_code == 403
    assert _row(db, run_id).status is RunStatus.QUEUED
    assert len(jobs.runs) == 1


def test_an_editor_starts_and_stops_runs(signed_in, owner, client, db: DbSession):
    """Editors do the work; they need not be owners."""
    repository_id = _repository(signed_in, owner, db)
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")

    started = _start(client, owner, repository_id)
    stopped = client.post(f"{_base(owner)}/{started.json()['id']}/stop")

    assert (started.status_code, stopped.status_code) == (202, 200)
    assert stopped.json()["status"] == "stopped"


def test_another_workspaces_runs_do_not_exist(signed_in, owner, client, db: DbSession):
    """The same 404 as a run that is not there, and the run is untouched."""
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = f"/api/v1/workspaces/{other[1].id}/runs"

    assert client.get(_base(owner)).status_code == 404
    assert client.get(f"{_base(owner)}/{run_id}").status_code == 404
    # Bob's own workspace, Ada's run.
    assert client.get(f"{mine}/{run_id}").status_code == 404
    assert client.post(f"{mine}/{run_id}/stop").status_code == 404
    assert client.get(f"{mine}/{run_id}/events").status_code == 404
    assert client.get(mine).json() == {"runs": []}
    assert _row(db, run_id).status is RunStatus.QUEUED


# --- reading --------------------------------------------------------------------------


def test_a_run_shows_its_counts_and_each_task_with_its_result(
    signed_in, owner, db: DbSession
):
    """RUN-03: proposed, dropped, accepted, rejected and remaining; each task
    with its status and the reason for a rejection.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id, task_count=4).json()["id"]
    run = _row(db, run_id)
    run.status, run.stage, run.proposed = RunStatus.RUNNING, "build", 6
    run.dropped_as_duplicate = ["Same again"]
    run.dropped_as_invalid = ["Nowhere (target file does not exist: x.py)"]
    _task(db, run, 1, TaskStatus.ACCEPTED, attempts=1, files_changed=2)
    _task(
        db,
        run,
        2,
        TaskStatus.REJECTED,
        attempts=3,
        reason="No new test fails on the original code.",
        attempt_failures=[["new_tests_fail_without_patch"]] * 3,
    )
    _task(db, run, 3, TaskStatus.BUILDING, attempts=1)
    _task(db, run, 4, TaskStatus.PENDING)

    body = signed_in.get(f"{_base(owner)}/{run_id}").json()

    assert (body["status"], body["stage"]) == ("running", "build")
    assert body["counts"] == {
        "proposed": 6,
        "dropped_as_duplicate": 1,
        "dropped_as_invalid": 1,
        "accepted": 1,
        "rejected": 1,
        "remaining": 2,
        "skipped": 0,
    }
    assert body["dropped_as_duplicate"] == ["Same again"]
    assert [t["position"] for t in body["tasks"]] == [1, 2, 3, 4]
    assert [t["status"] for t in body["tasks"]] == [
        "accepted",
        "rejected",
        "building",
        "pending",
    ]
    rejected = body["tasks"][1]
    assert rejected["reason"] == "No new test fails on the original code."
    assert rejected["attempts"] == 3
    assert rejected["attempt_failures"][0] == ["new_tests_fail_without_patch"]
    assert body["tasks"][0]["files_changed"] == 2


def test_a_run_names_its_models_and_never_where_they_are(
    signed_in, owner, db: DbSession
):
    """Model name and usage per agent. Even if a worker had stored an
    endpoint, the response has no place for it. Unreported counts stay
    unknown.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    _row(db, run_id).models = {
        "author": {
            "model": "some-model",
            "endpoint": "https://gateway.invalid/v1",
            "requests": 4,
            "input_tokens": 1000,
            "output_tokens": 200,
        },
        "designer": {"model": "small-model", "requests": 1, "input_tokens": None},
    }
    db.flush()

    response = signed_in.get(f"{_base(owner)}/{run_id}")

    assert "gateway.invalid" not in response.text
    assert response.json()["models"] == [
        {
            "agent": "author",
            "model": "some-model",
            "requests": 4,
            "input_tokens": 1000,
            "output_tokens": 200,
        },
        {
            "agent": "designer",
            "model": "small-model",
            "requests": 1,
            "input_tokens": None,
            "output_tokens": None,
        },
    ]


def test_a_task_package_is_not_part_of_a_run(signed_in, owner, db: DbSession):
    """The run page lists tasks; the package (with the reference patch) is
    for the task's own page.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    task = _task(db, _row(db, run_id), 1, TaskStatus.ACCEPTED)
    add_revision(
        db, task.id, task.workspace_id, {"solution/patch.diff": "PATCH-CONTENT"}
    )

    response = signed_in.get(f"{_base(owner)}/{run_id}")

    assert "PATCH-CONTENT" not in response.text


def test_runs_are_listed_newest_first_with_their_counts(
    signed_in, owner, db: DbSession
):
    """RUN-05: repository, who started it, status and accepted count."""
    first_repo = _repository(signed_in, owner, db)
    second_repo = _repository(signed_in, owner, db, name="click")
    older = _start(signed_in, owner, first_repo).json()["id"]
    newer = _start(signed_in, owner, second_repo, task_count=5).json()["id"]
    run = _row(db, older)
    run.status = RunStatus.COMPLETED
    _task(db, run, 1, TaskStatus.ACCEPTED)
    _task(db, run, 2, TaskStatus.REJECTED)

    listed = signed_in.get(_base(owner)).json()["runs"]

    assert [r["id"] for r in listed] == [newer, older]
    assert listed[0]["repository"]["name"] == "click"
    assert (listed[0]["requested"], listed[0]["status"]) == (5, "queued")
    assert listed[1]["counts"]["accepted"] == 1
    assert listed[1]["counts"]["rejected"] == 1
    assert listed[1]["started_by"]["name"] == "Ada"
    assert "tasks" not in listed[0]


def test_runs_can_be_filtered_by_repository_and_status(signed_in, owner, db: DbSession):
    """RUN-05. An unknown status is refused, not treated as "all"."""
    first_repo = _repository(signed_in, owner, db)
    second_repo = _repository(signed_in, owner, db, name="click")
    done = _start(signed_in, owner, first_repo).json()["id"]
    waiting = _start(signed_in, owner, second_repo).json()["id"]
    _row(db, done).status = RunStatus.COMPLETED
    db.flush()

    def ids(query: str) -> list[str]:
        return [
            r["id"] for r in signed_in.get(f"{_base(owner)}?{query}").json()["runs"]
        ]

    assert ids(f"repository_id={first_repo}") == [done]
    assert ids("status=queued") == [waiting]
    assert ids(f"repository_id={second_repo}&status=completed") == []
    assert signed_in.get(f"{_base(owner)}?status=nonsense").status_code == 422


# --- stopping -------------------------------------------------------------------------


def test_stopping_a_queued_run_ends_it_at_once(signed_in, owner, db: DbSession):
    """No worker has it, so there is nobody to wait for. It is recorded who
    asked, and the log says what happened.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]

    response = signed_in.post(f"{_base(owner)}/{run_id}/stop")

    run = _row(db, run_id)
    assert response.status_code == 200
    assert response.json()["status"] == "stopped"
    assert run.finished_at and run.stop_requested_by == owner[0].id
    event = db.scalars(select(RunEvent)).one()
    assert (event.seq, event.kind) == (1, events.RUN_STOPPED)


def test_stopping_a_running_run_asks_its_worker_to_stop(
    signed_in, owner, db: DbSession
):
    """RUN-04. The run is not ended here: its worker does that when it
    reaches a point where it can, so the status is `stopping`.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    _row(db, run_id).status = RunStatus.RUNNING
    db.flush()

    response = signed_in.post(f"{_base(owner)}/{run_id}/stop")

    run = _row(db, run_id)
    assert response.json()["status"] == "stopping"
    assert response.json()["stop_requested_at"] is not None
    assert run.finished_at is None
    assert db.scalars(select(RunEvent)).one().kind == events.STOP_REQUESTED


@pytest.mark.parametrize(
    "status",
    [RunStatus.STOPPING, RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.STOPPED],
)
def test_stopping_again_or_after_the_end_changes_nothing(
    signed_in, owner, db: DbSession, status
):
    """Asking twice, or too late, is not an error and records nothing."""
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    _row(db, run_id).status = status
    db.flush()

    response = signed_in.post(f"{_base(owner)}/{run_id}/stop")

    assert response.status_code == 200
    assert response.json()["status"] == status.value
    assert _row(db, run_id).stop_requested_at is None
    assert db.scalars(select(RunEvent)).all() == []


# --- events ---------------------------------------------------------------------------


def test_events_are_read_in_order_from_after_a_number(signed_in, owner, db: DbSession):
    """A page asks for what it does not have yet."""
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    run = _row(db, run_id)
    events.add_event(db, run, events.RUN_STARTED, "Run started.", {"attempt": 1})
    events.add_event(db, run, events.STAGE_STARTED, "Mapping.", {"stage": "map"})
    events.add_event(db, run, events.TASK_STARTED, "Task 1: x", None)
    url = f"{_base(owner)}/{run_id}/events"

    everything = signed_in.get(url).json()["events"]
    later = signed_in.get(f"{url}?after=2").json()["events"]

    assert [e["seq"] for e in everything] == [1, 2, 3]
    assert everything[0] == {
        "seq": 1,
        "kind": "run_started",
        "message": "Run started.",
        "data": {"attempt": 1},
        "created_at": everything[0]["created_at"],
    }
    assert [e["seq"] for e in later] == [3]
    assert signed_in.get(f"{url}?after=3").json() == {"events": []}
    assert signed_in.get(f"{url}?after=-1").status_code == 422


# --- removing a repository ------------------------------------------------------------


def test_a_repository_with_a_run_in_progress_cannot_be_removed(
    signed_in, owner, db: DbSession
):
    """The run is spending model usage and its tasks would vanish as they
    were made. Once it has ended, the repository goes, and its runs and tasks
    with it.
    """
    repository_id = _repository(signed_in, owner, db)
    run_id = _start(signed_in, owner, repository_id).json()["id"]
    _task(db, _row(db, run_id), 1, TaskStatus.ACCEPTED)
    url = f"{_repositories(owner)}/{repository_id}"

    refused = signed_in.delete(url)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "run_in_progress"
    assert db.get(Repository, uuid.UUID(repository_id)) is not None

    _row(db, run_id).status = RunStatus.COMPLETED
    db.flush()
    assert signed_in.delete(url).status_code == 204
    db.expire_all()
    assert db.scalars(select(Run)).all() == []
    assert db.scalars(select(Task)).all() == []
