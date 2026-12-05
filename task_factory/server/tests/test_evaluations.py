"""Tests for starting, stopping and reading evaluations.

No model is contacted and no test is run here: the API queues a job and
reads what a worker stored. Results are written directly, as a worker does.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    Evaluation,
    EvaluationResult,
    EvaluationStatus,
    ModelCredential,
    Role,
    Task,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_task_sets import _freeze, _made, _tasks


def _ws(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _url(owner) -> str:
    return f"{_ws(owner)}/evaluations"


def _frozen(client, owner, db: DbSession, count: int = 2) -> tuple[str, list[Task]]:
    """A set with version 1 frozen."""
    tasks = _tasks(db, owner, count)
    set_id = _made(client, owner, tasks)
    assert _freeze(client, owner, set_id).status_code == 201
    return set_id, tasks


def _model(db: DbSession, owner, name: str = "Saved", **values) -> ModelCredential:
    model = ModelCredential(
        workspace_id=owner[1].id,
        name=name,
        endpoint="https://api.example.com/v1",
        model="model-a",
        secret=b"x",
        key_version=1,
        **values,
    )
    db.add(model)
    db.flush()
    return model


def _start(client, owner, set_id: str, models=(None,), **body):
    return client.post(
        _url(owner),
        json={
            "name": "Storefront benchmark",
            "task_set_id": set_id,
            "version": 1,
            "model_ids": [str(m) if m else None for m in models],
            **body,
        },
    )


def _result(
    db: DbSession, evaluation_id: str, task: Task, key: str, outcome: str, **values
):
    """A result as a worker stores one."""
    defaults = {
        "revision": 1,
        "attempt": 1,
        "new_tests": 2,
        "new_tests_not_passing": [] if outcome == "solved" else ["t::a"],
        "existing_tests_broken": [],
        "files_changed": ["src/shop/cart.py"],
        "patch": "--- a/src/shop/cart.py\n+++ b/src/shop/cart.py\n+x\n",
        "seconds": 10.0,
        "created_at": datetime.now(UTC),
    }
    row = EvaluationResult(
        evaluation_id=uuid.UUID(evaluation_id),
        task_id=task.id,
        model_key=key,
        outcome=outcome,
        **{**defaults, **values},
    )
    db.add(row)
    db.flush()
    return row


# --- starting ----------------------------------------------------------------------


def test_an_evaluation_is_stored_with_what_it_uses_and_one_job_is_sent(
    signed_in, owner, jobs, db
):
    """EVA-01. The version, the models by name, the settings and how a model
    works. Never where a model is.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    saved = _model(db, owner)

    response = _start(
        signed_in, owner, set_id, [saved.id, None], attempts=2, time_limit_minutes=20
    )

    body = response.json()
    row = db.get(Evaluation, uuid.UUID(body["id"]))
    assert response.status_code == 202, response.text
    assert (body["status"], body["version"], body["task_count"]) == ("queued", 1, 2)
    assert body["task_set"]["name"] == "Storefront benchmark"
    assert body["models"] == [
        {"key": str(saved.id), "name": "Saved", "model": "model-a"},
        {"key": "server", "name": "The server's model", "model": "server-author-model"},
    ]
    assert body["settings"] == {
        "attempts": 2,
        "time_limit_minutes": 20,
        "solver": "single_request",
    }
    assert (body["decided"], body["attempts_at_most"]) == (0, 8)
    assert body["started_by"]["name"] == "Ada"
    assert jobs.evaluations == [row.id]
    assert "api.example.com" not in response.text
    assert all("endpoint" not in entry for entry in row.models)


def test_the_job_is_sent_only_after_the_evaluation_is_committed(
    signed_in, owner, jobs, db, monkeypatch
):
    """A worker that received it sooner would not find it."""
    set_id, _ = _frozen(signed_in, owner, db)
    order: list[str] = []
    commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (order.append("commit"), commit())[1])
    monkeypatch.setattr(jobs, "run_evaluation", lambda _id: order.append("send"))

    _start(signed_in, owner, set_id)

    assert order.index("commit") < order.index("send")


def test_only_a_frozen_version_of_this_workspace_can_be_evaluated(
    signed_in, owner, jobs, db
):
    """EVA-01. A version that does not exist, a set with nothing frozen, and
    another workspace's set are each refused the same way.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    draft = _made(signed_in, owner, name="Draft")
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = uuid.uuid4()
    assert other

    answers = [
        _start(signed_in, owner, set_id, version=2),
        _start(signed_in, owner, draft),
        _start(signed_in, owner, str(theirs)),
    ]

    for response in answers:
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_version"
    assert jobs.evaluations == []


def test_models_must_be_this_workspaces_and_chosen_once(
    signed_in, owner, settings, jobs, db
):
    """Another workspace's model answers like one that does not exist. The
    server's own model can be chosen only if it has one.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    saved = _model(db, owner)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = ModelCredential(
        workspace_id=other[1].id,
        name="Theirs",
        endpoint="https://api.example.com/v1",
        model="m",
        secret=b"x",
        key_version=1,
    )
    db.add(theirs)
    db.flush()

    stolen = _start(signed_in, owner, set_id, [theirs.id])
    unknown = _start(signed_in, owner, set_id, [uuid.uuid4()])
    twice = _start(signed_in, owner, set_id, [saved.id, saved.id])
    nothing = _start(signed_in, owner, set_id, [])
    signed_in.app.state.settings = replace(settings, server_author_model=None)
    no_server = _start(signed_in, owner, set_id, [None])

    assert [r.json()["error"]["code"] for r in (stolen, unknown, no_server)] == [
        "invalid_model"
    ] * 3
    assert twice.json()["error"]["code"] == "model_twice"
    assert nothing.status_code == 422
    assert jobs.evaluations == []


def test_an_evaluation_has_limits_on_models_attempts_and_time(signed_in, owner, db):
    """At most five models, three attempts each, five to sixty minutes, and
    five hundred attempts in all.
    """
    set_id, _ = _frozen(signed_in, owner, db, count=60)
    five = [_model(db, owner, f"M{n}").id for n in range(5)]
    six = [*five, _model(db, owner, "M6").id]

    assert _start(signed_in, owner, set_id, six).status_code == 422
    assert _start(signed_in, owner, set_id, attempts=4).status_code == 422
    assert _start(signed_in, owner, set_id, time_limit_minutes=4).status_code == 422
    assert _start(signed_in, owner, set_id, time_limit_minutes=61).status_code == 422
    too_many = _start(signed_in, owner, set_id, five, attempts=2)
    assert too_many.status_code == 422
    assert too_many.json()["error"]["code"] == "too_many_attempts"
    assert "600 attempts" in too_many.json()["error"]["message"]
    assert _start(signed_in, owner, set_id, five).status_code == 202


def test_a_version_has_one_evaluation_in_progress_at_a_time(signed_in, owner, jobs, db):
    """A second is refused until the first has ended."""
    set_id, _ = _frozen(signed_in, owner, db)
    first = _start(signed_in, owner, set_id).json()["id"]

    refused = _start(signed_in, owner, set_id)
    db.get(Evaluation, uuid.UUID(first)).status = EvaluationStatus.COMPLETED
    db.flush()
    allowed = _start(signed_in, owner, set_id)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "evaluation_in_progress"
    assert allowed.status_code == 202
    assert len(jobs.evaluations) == 2


# --- results -----------------------------------------------------------------------


def test_results_are_shown_by_model_and_by_task_with_the_three_groups(
    signed_in, owner, db
):
    """EVA-04, EVA-05. Three tasks, two models: one task both solve, one
    only the first solves, one neither does.
    """
    set_id, (one, two, three) = _frozen(signed_in, owner, db, 3)
    second = _model(db, owner)
    evaluation_id = _start(signed_in, owner, set_id, [None, second.id]).json()["id"]
    key = str(second.id)
    _result(
        db, evaluation_id, one, "server", "solved", input_tokens=100, output_tokens=20
    )
    _result(db, evaluation_id, one, key, "solved", seconds=30.0)
    _result(
        db, evaluation_id, two, "server", "solved", input_tokens=50, output_tokens=5
    )
    _result(
        db, evaluation_id, two, key, "tests_failed", new_tests_not_passing=["a", "b"]
    )
    _result(
        db,
        evaluation_id,
        three,
        "server",
        "broke_existing",
        existing_tests_broken=["x"],
    )
    _result(db, evaluation_id, three, key, "timed_out")
    db.get(Evaluation, uuid.UUID(evaluation_id)).status = EvaluationStatus.COMPLETED
    db.flush()

    body = signed_in.get(f"{_url(owner)}/{evaluation_id}").json()

    server, saved = body["totals"]
    assert (server["solved"], server["tasks_decided"]) == (2, 3)
    assert (saved["solved"], saved["tasks_decided"]) == (1, 3)
    assert server["average_seconds"] == 10.0
    # Tokens are what was reported. None reported is unknown, not nought.
    assert (server["input_tokens"], server["output_tokens"]) == (150, 25)
    assert (saved["input_tokens"], saved["output_tokens"]) == (None, None)
    assert body["groups"] == {
        "solved_by_all": 1,
        "solved_by_some": 1,
        "solved_by_none": 1,
    }
    cells = {t["title"]: t["results"] for t in body["tasks"]}
    assert cells["Task 2"][key]["outcome"] == "tests_failed"
    assert (cells["Task 2"][key]["not_passing"], cells["Task 2"][key]["new_tests"]) == (
        2,
        2,
    )
    assert cells["Task 3"]["server"]["broken"] == 1
    assert cells["Task 3"][key]["outcome"] == "timed_out"
    assert (body["decided"], body["attempts_at_most"]) == (6, 6)


def test_a_task_is_solved_if_any_attempt_solved_it_and_the_page_says_which(
    signed_in, owner, db
):
    """Three attempts were allowed. The first failed and the second solved
    it: the task counts as solved, by attempt 2.
    """
    set_id, (one, two) = _frozen(signed_in, owner, db)
    evaluation_id = _start(signed_in, owner, set_id, attempts=3).json()["id"]
    _result(db, evaluation_id, one, "server", "tests_failed", attempt=1)
    solving = _result(db, evaluation_id, one, "server", "solved", attempt=2)
    _result(db, evaluation_id, two, "server", "tests_failed", attempt=1)
    last = _result(db, evaluation_id, two, "server", "unusable_answer", attempt=2)

    body = signed_in.get(f"{_url(owner)}/{evaluation_id}").json()

    cells = {t["title"]: t["results"]["server"] for t in body["tasks"]}
    assert (cells["Task 1"]["outcome"], cells["Task 1"]["attempt"]) == ("solved", 2)
    assert cells["Task 1"]["result_id"] == str(solving.id)
    # Never solved: the last attempt made is the one shown.
    assert (cells["Task 2"]["outcome"], cells["Task 2"]["result_id"]) == (
        "unusable_answer",
        str(last.id),
    )
    assert body["totals"][0]["solved"] == 1


def test_a_task_a_model_has_no_result_for_yet_is_in_no_group(signed_in, owner, db):
    """While an evaluation runs: a task is grouped only once every model has
    a result for it. Nothing is called "solved by none" for want of a
    result.
    """
    set_id, (one, two) = _frozen(signed_in, owner, db)
    second = _model(db, owner)
    evaluation_id = _start(signed_in, owner, set_id, [None, second.id]).json()["id"]
    _result(db, evaluation_id, one, "server", "solved")

    body = signed_in.get(f"{_url(owner)}/{evaluation_id}").json()

    assert body["groups"] == {
        "solved_by_all": 0,
        "solved_by_some": 0,
        "solved_by_none": 0,
    }
    assert list(body["tasks"][0]["results"]) == ["server"]
    assert body["tasks"][1]["results"] == {}


def test_an_attempt_is_read_in_full_with_the_change_the_model_wrote(
    signed_in, owner, db
):
    """Which tests did not pass, and the change, as text."""
    set_id, (one, _) = _frozen(signed_in, owner, db)
    evaluation_id = _start(signed_in, owner, set_id).json()["id"]
    result = _result(
        db,
        evaluation_id,
        one,
        "server",
        "tests_failed",
        detail="1 of 2 new tests did not pass.",
        patch="+<script>alert(1)</script>\n",
    )

    body = signed_in.get(f"{_url(owner)}/{evaluation_id}/results/{result.id}").json()

    assert (body["outcome"], body["attempt"], body["revision"]) == (
        "tests_failed",
        1,
        1,
    )
    assert body["title"] == "Task 1"
    assert body["model"] == {
        "key": "server",
        "name": "The server's model",
        "model": "server-author-model",
    }
    assert body["new_tests_not_passing"] == ["t::a"]
    assert body["patch"] == "+<script>alert(1)</script>\n"
    assert body["detail"] == "1 of 2 new tests did not pass."


def test_evaluations_are_listed_newest_first(signed_in, owner, db):
    """With how far each is."""
    set_id, (one, _) = _frozen(signed_in, owner, db)
    first = _start(signed_in, owner, set_id).json()["id"]
    _result(db, first, one, "server", "solved")
    db.get(Evaluation, uuid.UUID(first)).status = EvaluationStatus.COMPLETED
    db.flush()
    second = _start(signed_in, owner, set_id).json()["id"]

    listed = signed_in.get(_url(owner)).json()

    assert [e["id"] for e in listed] == [second, first]
    assert [(e["status"], e["decided"], e["attempts_at_most"]) for e in listed] == [
        ("queued", 0, 2),
        ("completed", 1, 2),
    ]


# --- stopping ----------------------------------------------------------------------


def test_stopping_a_queued_evaluation_ends_it_and_a_running_one_is_asked_to_stop(
    signed_in, owner, db
):
    """A queued one has no worker to tell. A running one is marked, and its
    worker ends it. Stopping again, or after the end, changes nothing.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    evaluation_id = _start(signed_in, owner, set_id).json()["id"]
    url = f"{_url(owner)}/{evaluation_id}/stop"
    row = db.get(Evaluation, uuid.UUID(evaluation_id))

    queued = signed_in.post(url)
    row.status, row.finished_at = EvaluationStatus.RUNNING, None
    db.flush()
    running = signed_in.post(url)
    again = signed_in.post(url)
    row.status = EvaluationStatus.COMPLETED
    db.flush()
    ended = signed_in.post(url)

    assert (queued.json()["status"], queued.json()["finished_at"] is not None) == (
        "stopped",
        True,
    )
    assert running.json()["status"] == "stopping"
    assert again.json()["status"] == "stopping"
    assert ended.json()["status"] == "completed"


# --- who may do what ---------------------------------------------------------------


def test_evaluations_need_a_session(client, owner):
    """Every route answers 401 without one."""
    some = uuid.uuid4()

    assert client.get(_url(owner)).status_code == 401
    assert _start(client, owner, str(some)).status_code == 401
    assert client.get(f"{_url(owner)}/{some}").status_code == 401
    assert client.get(f"{_url(owner)}/{some}/results/{some}").status_code == 401
    assert client.post(f"{_url(owner)}/{some}/stop").status_code == 401


def test_a_viewer_reads_evaluations_and_cannot_start_or_stop_one(
    signed_in, owner, client, db
):
    """Reading is a viewer's; spending model usage is not."""
    set_id, (one, _) = _frozen(signed_in, owner, db)
    evaluation_id = _start(signed_in, owner, set_id).json()["id"]
    result = _result(db, evaluation_id, one, "server", "solved")
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")
    base = f"{_url(owner)}/{evaluation_id}"

    assert len(client.get(_url(owner)).json()) == 1
    assert client.get(base).status_code == 200
    assert client.get(f"{base}/results/{result.id}").status_code == 200
    assert _start(client, owner, set_id).status_code == 403
    assert client.post(f"{base}/stop").status_code == 403


def test_another_workspaces_evaluations_do_not_exist(signed_in, owner, client, db):
    """The same 404 as one that is not there. A result is found only through
    its own evaluation.
    """
    set_id, (one, _) = _frozen(signed_in, owner, db)
    evaluation_id = _start(signed_in, owner, set_id).json()["id"]
    result = _result(db, evaluation_id, one, "server", "solved")
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = f"/api/v1/workspaces/{other[1].id}/evaluations"

    assert client.get(f"{_url(owner)}/{evaluation_id}").status_code == 404
    assert client.get(f"{mine}/{evaluation_id}").status_code == 404
    assert client.get(f"{mine}/{evaluation_id}/results/{result.id}").status_code == 404
    assert client.post(f"{mine}/{evaluation_id}/stop").status_code == 404
    assert client.get(mine).json() == []
    assert db.scalars(select(Evaluation)).one().status is EvaluationStatus.QUEUED


@pytest.mark.parametrize("name", ["endpoint", "secret", "api_key", "key_version"])
def test_no_evaluation_response_has_a_field_for_where_a_model_is_or_its_key(name):
    """A response describing a model is built field by field."""
    from task_factory.server import schemas

    for schema in (schemas.EvaluationModel, schemas.ModelTotals, schemas.AttemptOut):
        assert name not in schema.model_fields


# --- comparing two evaluations -------------------------------------------------------


def _finished(client, owner, db: DbSession, set_id: str, models=(None,), **body) -> str:
    """An evaluation, completed. Results are added by the test."""
    response = _start(client, owner, set_id, models, **body)
    assert response.status_code == 202, response.text
    evaluation = db.get(Evaluation, uuid.UUID(response.json()["id"]))
    evaluation.status = EvaluationStatus.COMPLETED
    db.flush()
    return response.json()["id"]


def _compare(client, owner, a: str, b: str):
    return client.get(f"{_url(owner)}/compare", params={"a": a, "b": b})


def test_two_evaluations_of_one_version_are_compared_by_model_and_by_result(
    signed_in, owner, db
):
    """EVA-06. Three tasks, run twice. The model solved the first both
    times, lost the second and gained the third: two results changed, one
    did not, and the totals say 2 then 2.
    """
    set_id, (one, two, three) = _frozen(signed_in, owner, db, 3)
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id)
    for evaluation_id, outcomes in (
        (earlier, ("solved", "solved", "timed_out")),
        (later, ("solved", "tests_failed", "solved")),
    ):
        for task, outcome in zip((one, two, three), outcomes, strict=True):
            _result(db, evaluation_id, task, "server", outcome)

    response = _compare(signed_in, owner, earlier, later)

    body = response.json()
    assert response.status_code == 200, response.text
    assert (body["version"], body["task_count"]) == (1, 3)
    assert (body["earlier"]["id"], body["later"]["id"]) == (earlier, later)
    assert body["settings_differ"] is False
    (model,) = body["models"]
    assert (model["solved_earlier"], model["solved_later"]) == (2, 2)
    assert (model["model_earlier"], model["model_later"]) == (
        "server-author-model",
        "server-author-model",
    )
    assert [(c["title"], c["change"]) for c in body["changes"]] == [
        ("Task 2", "worse"),
        ("Task 3", "improved"),
    ]
    worse = body["changes"][0]
    assert (worse["earlier"]["outcome"], worse["later"]["outcome"]) == (
        "solved",
        "tests_failed",
    )
    assert (body["changed"], body["same"]) == (2, 1)


def test_the_earlier_is_the_one_started_first_whichever_is_named_first(
    signed_in, owner, db
):
    """Asked for the other way round, the answer is the same."""
    set_id, (one, two) = _frozen(signed_in, owner, db)
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id)
    for evaluation_id, outcome in ((earlier, "tests_failed"), (later, "solved")):
        for task in (one, two):
            _result(db, evaluation_id, task, "server", outcome)

    forward = _compare(signed_in, owner, earlier, later).json()
    backward = _compare(signed_in, owner, later, earlier).json()

    assert forward == backward
    assert forward["earlier"]["id"] == earlier
    assert {c["change"] for c in forward["changes"]} == {"improved"}


def test_failing_for_a_different_reason_is_not_a_change_in_what_was_solved(
    signed_in, owner, db
):
    """Not solved both times: failed tests, then timed out. Counted with
    "the same". Any attempt that solved the task counts, on both sides.
    """
    set_id, (one, two) = _frozen(signed_in, owner, db)
    earlier = _finished(signed_in, owner, db, set_id, attempts=2)
    later = _finished(signed_in, owner, db, set_id, attempts=2)
    _result(db, earlier, one, "server", "tests_failed")
    _result(db, later, one, "server", "timed_out")
    # Solved on the second attempt, then on the first.
    _result(db, earlier, two, "server", "tests_failed", attempt=1)
    _result(db, earlier, two, "server", "solved", attempt=2)
    _result(db, later, two, "server", "solved", attempt=1)

    body = _compare(signed_in, owner, earlier, later).json()

    assert body["changes"] == []
    assert (body["changed"], body["same"]) == (0, 2)
    assert body["models"][0]["solved_earlier"] == body["models"][0]["solved_later"] == 1


def test_a_model_in_only_one_is_listed_and_not_compared_and_a_changed_name_is_shown(
    signed_in, owner, db
):
    """A saved model is the same model by what it is in the workspace. Its
    model name was changed between the two; both are shown. A model that
    took part once is named, and none of its results is compared.
    """
    set_id, (one, _) = _frozen(signed_in, owner, db, 2)
    kept = _model(db, owner, "Kept")
    gone = _model(db, owner, "Earlier only")
    new = _model(db, owner, "Later only")
    earlier = _finished(signed_in, owner, db, set_id, [kept.id, gone.id])
    kept.model = "model-b"
    db.flush()
    later = _finished(signed_in, owner, db, set_id, [kept.id, new.id])
    for evaluation_id, keys in ((earlier, (kept, gone)), (later, (kept, new))):
        for model in keys:
            _result(db, evaluation_id, one, str(model.id), "solved")

    body = _compare(signed_in, owner, earlier, later).json()

    (model,) = body["models"]
    assert (model["name"], model["model_earlier"], model["model_later"]) == (
        "Kept",
        "model-a",
        "model-b",
    )
    assert [m["name"] for m in body["only_earlier"]] == ["Earlier only"]
    assert [m["name"] for m in body["only_later"]] == ["Later only"]
    assert (body["changed"], body["same"]) == (0, 1)


def test_settings_that_differ_are_reported(signed_in, owner, db):
    """More attempts alone solves more tasks, so the page must say."""
    set_id, _ = _frozen(signed_in, owner, db)
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id, attempts=3)

    body = _compare(signed_in, owner, earlier, later).json()

    assert body["settings_differ"] is True
    assert (
        body["earlier"]["settings"]["attempts"],
        body["later"]["settings"]["attempts"],
    ) == (1, 3)


def test_only_completed_evaluations_of_the_same_version_can_be_compared(
    signed_in, owner, db
):
    """EVA-07. A different version, an evaluation with itself, one that did
    not run to the end, and one that does not exist are each refused, with
    the reason.
    """
    set_id, tasks = _frozen(signed_in, owner, db)
    first = _finished(signed_in, owner, db, set_id)
    # A second version of the same set, with one task fewer.
    signed_in.delete(f"{_ws(owner)}/task-sets/{set_id}/tasks/{tasks[0].id}")
    assert _freeze(signed_in, owner, set_id).status_code == 201
    other_version = _finished(signed_in, owner, db, set_id, version=2)
    unfinished = _start(signed_in, owner, set_id).json()["id"]

    refusals = {
        "different task set versions": _compare(signed_in, owner, first, other_version),
        "with itself": _compare(signed_in, owner, first, first),
        "did not run to the end": _compare(signed_in, owner, first, unfinished),
        "does not exist": _compare(signed_in, owner, first, str(uuid.uuid4())),
    }

    for words, response in refusals.items():
        assert response.status_code == 422, words
        assert response.json()["error"]["code"] == "not_comparable"
        assert words in response.json()["error"]["message"]


def test_the_evaluations_an_evaluation_can_be_compared_with_are_listed(
    signed_in, owner, db
):
    """Those of the same version, itself among them. Not another version's."""
    set_id, tasks = _frozen(signed_in, owner, db)
    first = _finished(signed_in, owner, db, set_id)
    second = _finished(signed_in, owner, db, set_id)
    signed_in.delete(f"{_ws(owner)}/task-sets/{set_id}/tasks/{tasks[0].id}")
    _freeze(signed_in, owner, set_id)
    other_version = _finished(signed_in, owner, db, set_id, version=2)

    same = signed_in.get(_url(owner), params={"version_of": first}).json()
    nothing = signed_in.get(_url(owner), params={"version_of": str(uuid.uuid4())})

    assert [e["id"] for e in same] == [second, first]
    assert other_version not in [e["id"] for e in same]
    assert nothing.json() == []


def test_the_comparison_downloads_as_a_csv_that_a_spreadsheet_will_not_run(
    signed_in, owner, db
):
    """A row for every task and model compared. A task's title is
    model-written: one that begins like a formula is written as text.
    """
    import csv
    import io

    from task_factory.server.routers.evaluations import csv_cell

    set_id, (one, two) = _frozen(signed_in, owner, db)
    one.title = '=HYPERLINK("https://example.com","click")'
    db.flush()
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id)
    for evaluation_id, outcome in ((earlier, "solved"), (later, "tests_failed")):
        _result(db, evaluation_id, one, "server", outcome)
        _result(db, evaluation_id, two, "server", "solved")

    response = signed_in.get(
        f"{_url(owner)}/compare/download", params={"a": earlier, "b": later}
    )

    rows = list(csv.reader(io.StringIO(response.text)))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in response.headers["content-disposition"]
    assert rows[0][:3] == ["Task", "Revision", "Model"] and rows[0][5] == "Change"
    assert rows[1] == [
        '\'=HYPERLINK("https://example.com","click")',
        "1",
        "The server's model",
        "solved",
        "tests_failed",
        "worse",
    ]
    assert rows[2][0] == "Task 2" and rows[2][5] == "same"
    assert [csv_cell(v) for v in ("+1", "-1", "@a", "\tx", "plain", None, 3)] == [
        "'+1",
        "'-1",
        "'@a",
        "'\tx",
        "plain",
        "",
        "3",
    ]


def test_comparing_needs_a_session_and_a_viewer_compares_but_cannot_download(
    signed_in, owner, client, db
):
    """Reading is a viewer's; downloading is not, as with tasks."""
    set_id, _ = _frozen(signed_in, owner, db)
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id)
    pair = {"a": earlier, "b": later}
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    from task_factory.server.tests.test_members import _fresh

    nobody = _fresh(client)
    sign_in_as(client, "vera@example.com")

    assert nobody.get(f"{_url(owner)}/compare", params=pair).status_code == 401
    assert nobody.get(f"{_url(owner)}/compare/download", params=pair).status_code == 401
    assert client.get(f"{_url(owner)}/compare", params=pair).status_code == 200
    assert client.get(f"{_url(owner)}/compare/download", params=pair).status_code == 403


def test_another_workspaces_evaluations_cannot_be_compared(
    signed_in, owner, client, db
):
    """Neither through their workspace nor by naming them in one's own."""
    set_id, _ = _frozen(signed_in, owner, db)
    earlier = _finished(signed_in, owner, db, set_id)
    later = _finished(signed_in, owner, db, set_id)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    pair = {"a": earlier, "b": later}
    mine = f"/api/v1/workspaces/{other[1].id}/evaluations"

    assert client.get(f"{_url(owner)}/compare", params=pair).status_code == 404
    refused = client.get(f"{mine}/compare", params=pair)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "not_comparable"
    assert client.get(mine, params={"version_of": earlier}).json() == []
