"""Tests for usage and cost: the monthly limit and what it refuses, who is
told as spending nears it, the usage page's figures, and prices on models.

No model is asked anything. Spend is put in the ledger as a worker would,
through `dal/usage.record`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import usage
from task_factory.dal.models import (
    Evaluation,
    Notification,
    Repository,
    Role,
    Run,
    TaskStatus,
    UsageLine,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_evaluations import _frozen, _result
from task_factory.server.tests.test_evaluations import _start as _start_evaluation
from task_factory.server.tests.test_members import _fresh
from task_factory.server.tests.test_runs import _repository
from task_factory.server.tests.test_runs import _start as _start_run
from task_factory.server.tests.test_schedules import (
    _evaluation_schedule,
    _recheck,
)
from task_factory.server.tests.test_schedules import _url as _schedules
from task_factory.server.tests.test_tasks import _run, _task
from task_factory.utils.pricing import Price

# One for a million tokens, in and out: a million tokens in cost exactly 1.
UNIT = Price(Decimal("1"), Decimal("1"))


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _limit(client, owner, limit, stops: bool = True):
    return client.put(
        f"{_base(owner)}/spending-limit", json={"limit": limit, "stops": stops}
    )


def _spend(db: DbSession, workspace, amount: float, at=None, **values) -> None:
    """Record model work that cost `amount`, as a worker does."""
    usage.record(
        db,
        workspace.id,
        values.pop("kind", usage.RUN),
        values.pop("agent", "author"),
        values.pop("model", "model-a"),
        int(amount * 1_000_000),
        0,
        UNIT,
        at=at,
        **values,
    )
    db.flush()


@pytest.fixture
def priced(settings) -> None:
    """The server's own models have a price, as when whoever runs the
    server has stated one.
    """
    object.__setattr__(settings, "server_author_price", UNIT)
    object.__setattr__(settings, "server_designer_price", UNIT)


def _told(db: DbSession, kind: str) -> list[Notification]:
    return list(db.scalars(select(Notification).where(Notification.kind == kind)))


# --- the limit ---------------------------------------------------------------------


def test_a_workspace_has_no_limit_until_an_owner_sets_one(signed_in, owner, db):
    """STG-06. None at first; then set with whether it stops work, read
    back with the month's spend in the server's currency, and cleared.
    """
    url = f"{_base(owner)}/spending-limit"
    _spend(db, owner[1], 2.5)

    before = signed_in.get(url).json()
    saved = _limit(signed_in, owner, "40.00")
    read_back = signed_in.get(url).json()
    cleared = _limit(signed_in, owner, None, stops=False)

    assert (before["limit"], before["stops"], before["currency"]) == (
        None,
        False,
        "USD",
    )
    assert before["month"] == datetime.now(UTC).strftime("%Y-%m")
    assert Decimal(before["spent"]) == Decimal("2.5")
    assert saved.status_code == 200, saved.text
    assert (Decimal(saved.json()["limit"]), saved.json()["stops"]) == (40, True)
    assert read_back["limit"] == saved.json()["limit"]
    assert (cleared.json()["limit"], cleared.json()["stops"]) == (None, False)


@pytest.mark.parametrize(
    "body",
    [
        {"limit": None, "stops": True},
        {"limit": "0", "stops": False},
        {"limit": "-5", "stops": False},
        {"limit": "10.005", "stops": False},
        {"limit": "ten", "stops": False},
        {"limit": "1000000001", "stops": False},
        {"limit": "10"},
        {"limit": "10", "stops": True, "currency": "EUR"},
    ],
)
def test_a_limit_that_makes_no_sense_is_refused(signed_in, owner, db, body):
    """Stopping with no limit, nought or less, fractions of a cent, not a
    number, beyond the most allowed, something left out, something unknown.
    """
    response = signed_in.put(f"{_base(owner)}/spending-limit", json=body)

    assert response.status_code == 422
    db.refresh(owner[1])
    assert owner[1].spending_limit is None


# --- what the limit refuses --------------------------------------------------------


def test_at_the_limit_a_new_run_and_a_new_evaluation_are_refused(
    signed_in, owner, jobs, db, priced
):
    """STG-06. The month's spend has reached a limit that stops work. Both
    are refused with the same reason, nothing is stored, no job is sent.
    """
    repository_id = _repository(signed_in, owner, db)
    set_id, _ = _frozen(signed_in, owner, db)
    _limit(signed_in, owner, "10")
    _spend(db, owner[1], 10)

    run = _start_run(signed_in, owner, repository_id)
    evaluation = _start_evaluation(signed_in, owner, set_id)

    for response in (run, evaluation):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "spending_limit_reached"
        assert "An owner can change the limit" in response.json()["error"]["message"]
    assert db.scalars(select(Evaluation)).all() == []
    assert db.scalars(select(Run).where(Run.status == "queued")).all() == []
    assert (jobs.runs, jobs.evaluations) == ([], [])


def test_under_the_limit_work_starts(signed_in, owner, jobs, db, priced):
    """A cent short of the limit is not the limit."""
    repository_id = _repository(signed_in, owner, db)
    _limit(signed_in, owner, "10")
    _spend(db, owner[1], 9.99)

    assert _start_run(signed_in, owner, repository_id).status_code == 202
    assert len(jobs.runs) == 1


@pytest.mark.parametrize("limit", [None, ("10", False)])
def test_no_limit_or_one_that_only_tells_refuses_nothing(signed_in, owner, db, limit):
    """Spend far over, with the server's models not priced. Nothing is
    refused: only a limit that stops work stops work.
    """
    repository_id = _repository(signed_in, owner, db)
    if limit:
        _limit(signed_in, owner, *limit)
    _spend(db, owner[1], 500)

    assert _start_run(signed_in, owner, repository_id).status_code == 202


def test_spend_of_another_month_or_another_workspace_does_not_count(
    signed_in, owner, db, priced
):
    """The limit is for this workspace and this calendar month."""
    repository_id = _repository(signed_in, owner, db)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    _limit(signed_in, owner, "10")
    last_month = datetime.now(UTC).replace(day=1) - timedelta(days=1)
    _spend(db, owner[1], 500, at=last_month)
    _spend(db, other[1], 500)

    assert _start_run(signed_in, owner, repository_id).status_code == 202


def test_a_model_with_no_price_is_refused_while_a_limit_stops_work(
    signed_in, owner, db
):
    """Fail closed. The server's models have no price, so what they cost
    could not be counted against the limit. Nothing has been spent, and the
    work is still refused, saying why.
    """
    repository_id = _repository(signed_in, owner, db)
    set_id, _ = _frozen(signed_in, owner, db)
    _limit(signed_in, owner, "10")

    run = _start_run(signed_in, owner, repository_id)
    evaluation = _start_evaluation(signed_in, owner, set_id)

    for response in (run, evaluation):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "model_not_priced"
        assert "has no price" in response.json()["error"]["message"]


def test_a_saved_model_with_a_price_may_work_under_the_limit(signed_in, owner, db):
    """The server's models are not priced, but the models chosen are saved
    ones with prices, so their work can be counted. One saved model without
    a price among them is refused.
    """
    from task_factory.server.tests.test_evaluations import _model

    set_id, _ = _frozen(signed_in, owner, db)
    with_price = _model(db, owner, "Priced", price_input=3, price_output=15)
    without = _model(db, owner, "Not priced")
    _limit(signed_in, owner, "10")

    mixed = _start_evaluation(
        signed_in, owner, set_id, models=(with_price.id, without.id)
    )
    allowed = _start_evaluation(signed_in, owner, set_id, models=(with_price.id,))

    assert mixed.json()["error"]["code"] == "model_not_priced"
    assert allowed.status_code == 202, allowed.text


def test_the_limit_is_the_last_reason_given(signed_in, owner, db, priced):
    """A run that could not have started anyway is refused for that, not
    for the limit: here, a repository that does not exist.
    """
    _limit(signed_in, owner, "10")
    _spend(db, owner[1], 10)

    response = _start_run(signed_in, owner, str(uuid.uuid4()))

    assert response.json()["error"]["code"] == "invalid_repository"


def test_a_schedule_at_the_limit_is_skipped_and_its_maker_told_once(
    signed_in, owner, jobs, db, priced
):
    """SCH-03. Skipped, not failed, in the words a person is refused in.
    Its maker is told once, however often it is skipped this month.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    _limit(signed_in, owner, "10")
    _spend(db, owner[1], 10)
    url = f"{_schedules(owner)}/{schedule_id}"

    first = signed_in.post(f"{url}/run")
    signed_in.post(f"{url}/run")

    last = signed_in.get(url).json()["last"]
    assert first.status_code == 409
    assert "reached the workspace's spending limit" in first.json()["error"]["message"]
    assert (last["outcome"], signed_in.get(url).json()["enabled"]) == ("skipped", True)
    assert jobs.evaluations == []
    (told,) = _told(db, "schedule_skipped")
    assert told.user_id == owner[0].id
    assert told.title == "A schedule was skipped: Weekly benchmark"
    assert told.link == "/schedules"


def test_a_recheck_uses_no_model_and_is_never_refused_for_the_limit(
    signed_in, owner, jobs, db
):
    """At the limit, with unpriced models: the checks still start."""
    _repository(signed_in, owner, db)
    schedule_id = _recheck(signed_in, owner).json()["id"]
    _limit(signed_in, owner, "10")
    _spend(db, owner[1], 10)
    jobs.checks.clear()

    response = signed_in.post(f"{_schedules(owner)}/{schedule_id}/run")

    assert response.status_code == 200, response.text
    assert len(jobs.checks) == 1


# --- who is told -------------------------------------------------------------------


def test_owners_are_told_once_at_80_percent_and_once_at_the_limit(signed_in, owner, db):
    """STG-06. Each threshold tells each owner once a month, however many
    more lines are written; an editor is not told.
    """
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    second = add_member(db, owner[1], "olga@example.com", Role.OWNER)
    _limit(signed_in, owner, "10")

    _spend(db, owner[1], 7.9)
    assert _told(db, "spend_limit") == []
    _spend(db, owner[1], 0.1)
    _spend(db, owner[1], 0.5)
    near = _told(db, "spend_limit")
    _spend(db, owner[1], 1.5)
    _spend(db, owner[1], 3)

    told = _told(db, "spend_limit")
    assert {n.user_id for n in near} == {owner[0].id, second.id}
    assert {n.title for n in near} == {
        "This month's model spend has passed 80% of the limit"
    }
    assert len(told) == 4
    reached = [n for n in told if n not in near]
    assert {n.title for n in reached} == {
        "This month's model spend has reached the limit"
    }
    assert all("are refused" in n.body for n in reached)
    assert {n.link for n in told} == {"/settings/usage"}


def test_a_limit_that_only_tells_says_that_nothing_is_stopped(signed_in, owner, db):
    """The words follow what the limit does."""
    _limit(signed_in, owner, "10", stops=False)

    _spend(db, owner[1], 12)

    (told,) = _told(db, "spend_limit")
    assert told.title == "This month's model spend has reached the limit"
    assert told.body.startswith("Nothing is stopped")


def test_work_with_no_known_cost_tells_nobody_and_is_reported_as_uncounted(
    signed_in, owner, db
):
    """A model with no price: its tokens are in the ledger and beside the
    spend, never in it.
    """
    _limit(signed_in, owner, "10", stops=False)

    usage.record(db, owner[1].id, usage.RUN, "author", "m", 9_000_000, 1_000_000, None)
    db.flush()

    limit = signed_in.get(f"{_base(owner)}/spending-limit").json()
    assert _told(db, "spend_limit") == []
    assert (Decimal(limit["spent"]), limit["uncounted_tokens"]) == (0, 10_000_000)


# --- the usage page ----------------------------------------------------------------

MARCH = "2026-03"


def _at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 3, day, hour, tzinfo=UTC)


def _failed(name: str) -> list[dict]:
    return [
        {"name": "patch_applies", "passed": True, "hard": True, "detail": ""},
        {"name": "blind_solve", "passed": False, "hard": False, "detail": ""},
        {"name": name, "passed": False, "hard": True, "detail": ""},
        {"name": "stable", "passed": False, "hard": True, "detail": ""},
    ]


def _march(db: DbSession, owner) -> tuple[Run, Run]:
    """Two repositories with a run each in March 2026, eight decided tasks,
    and model work: some with a price, some without.
    """
    shop, click = _run(db, owner[1], "shop"), _run(db, owner[1], "click")
    shop.queued_at, click.queued_at = _at(2), _at(20)
    for position, day in enumerate((1, 2, 3, 9, 31), start=1):
        _task(db, shop, position, finished_at=_at(day))
    rejected = [
        (6, 3, _failed("new_tests_fail_before")),
        (7, 10, _failed("new_tests_fail_before")),
        (8, 10, _failed("existing_tests_pass")),
    ]
    for position, day, checks in rejected:
        _task(
            db,
            click,
            position,
            TaskStatus.REJECTED,
            finished_at=_at(day),
            checks=checks,
        )
    # Rejected before any check could be made.
    _task(db, click, 9, TaskStatus.REJECTED, finished_at=_at(11), checks=None)
    # Decided in another month: not counted.
    _task(db, shop, 10, finished_at=datetime(2026, 4, 1, 0, 0, tzinfo=UTC))

    def spend(run: Run, name: str, amount: float, day: int, model: str, price=UNIT):
        usage.record(
            db,
            owner[1].id,
            usage.RUN,
            "author",
            model,
            int(amount * 1_000_000),
            0,
            price,
            requests=2,
            run_id=run.id,
            repository_id=run.repository_id,
            repository_name=name,
            at=_at(day),
        )

    spend(shop, "shop", 4, 2, "model-a")
    spend(shop, "shop", 1.5, 9, "model-b")
    spend(click, "click", 2, 20, "model-a")
    spend(click, "click", 3, 20, "unpriced", price=None)
    spend(shop, "shop", 100, 1, "model-a")
    db.flush()
    # The hundred was spent in April.
    db.scalars(select(UsageLine).where(UsageLine.cost == 100)).one().at = datetime(
        2026, 4, 1, tzinfo=UTC
    )
    db.flush()
    return shop, click


def _usage(client, owner, month: str | None = MARCH):
    return client.get(f"{_base(owner)}/usage", params={"month": month} if month else {})


def test_the_usage_page_counts_a_month(signed_in, owner, db):
    """STG-05. Runs, tasks accepted and rejected, evaluations, and the spend
    as far as it is known, with what is not counted beside it.
    """
    _march(db, owner)
    _limit(signed_in, owner, "10", stops=False)

    body = _usage(signed_in, owner).json()

    assert (body["month"], body["current"], body["currency"]) == (MARCH, False, "USD")
    assert (body["runs"], body["evaluations"]) == (2, 0)
    assert (body["tasks_accepted"], body["tasks_rejected"]) == (5, 4)
    assert Decimal(body["spend"]) == Decimal("7.5")
    assert body["uncounted_tokens"] == 3_000_000
    assert (Decimal(body["limit"]), body["limit_stops"]) == (10, False)
    assert MARCH in body["months"] and "2026-04" in body["months"]
    assert body["months"] == sorted(body["months"], reverse=True)
    assert body["months"][0] == datetime.now(UTC).strftime("%Y-%m")


def test_tasks_are_counted_by_week_within_the_month(signed_in, owner, db):
    """Monday to Sunday, cut off at the month's ends: 1 March 2026 is a
    Sunday, so the first week is that one day, and the last is two.
    """
    _march(db, owner)

    weeks = _usage(signed_in, owner).json()["weeks"]

    assert [(w["starts"], w["ends"], w["accepted"], w["rejected"]) for w in weeks] == [
        ("2026-03-01", "2026-03-01", 1, 0),
        ("2026-03-02", "2026-03-08", 2, 1),
        ("2026-03-09", "2026-03-15", 1, 3),
        ("2026-03-16", "2026-03-22", 0, 0),
        ("2026-03-23", "2026-03-29", 0, 0),
        ("2026-03-30", "2026-03-31", 1, 0),
    ]


def test_rejected_tasks_are_counted_by_the_first_hard_check_that_failed(
    signed_in, owner, db
):
    """A soft check that failed is not why a task was rejected, and a task
    rejected before any check is counted under none. Most frequent first.
    """
    _march(db, owner)

    rejections = _usage(signed_in, owner).json()["rejections"]

    assert [(r["check"], r["count"]) for r in rejections] == [
        ("new_tests_fail_before", 2),
        (None, 1),
        ("existing_tests_pass", 1),
    ]


def test_each_repository_and_each_model_has_its_own_figures(signed_in, owner, db):
    """STG-05. Per repository: runs, tasks and spend. Per model: tokens and
    spend, with the unpriced one's tokens said to be uncounted.
    """
    shop, click = _march(db, owner)

    body = _usage(signed_in, owner).json()

    repositories = {r["name"]: r for r in body["repositories"]}
    assert [r["name"] for r in body["repositories"]] == ["click", "shop"]
    assert repositories["shop"] == {
        "repository_id": str(shop.repository_id),
        "name": "shop",
        "runs": 1,
        "accepted": 5,
        "rejected": 0,
        "spend": "5.500000",
        "uncounted_tokens": 0,
    }
    assert (repositories["click"]["rejected"], repositories["click"]["spend"]) == (
        4,
        "2.000000",
    )
    assert repositories["click"]["uncounted_tokens"] == 3_000_000
    models = {m["model"]: m for m in body["models"]}
    assert sorted(models) == ["model-a", "model-b", "unpriced"]
    assert (models["model-a"]["spend"], models["model-a"]["requests"]) == (
        "6.000000",
        4,
    )
    assert models["model-a"]["input_tokens"] == 6_000_000
    assert (models["unpriced"]["spend"], models["unpriced"]["uncounted_tokens"]) == (
        None,
        3_000_000,
    )


def test_a_removed_repositorys_spend_stays_under_its_name(signed_in, owner, db):
    """Its runs and tasks went with it; what it spent stays spent, in the
    total and in the table, under the name it had.
    """
    shop, click = _march(db, owner)
    removed_id = click.repository_id
    db.delete(db.get(Repository, removed_id))
    db.flush()
    db.expire_all()

    body = _usage(signed_in, owner).json()

    assert Decimal(body["spend"]) == Decimal("7.5")
    assert (body["runs"], body["tasks_rejected"]) == (1, 0)
    gone = body["repositories"][-1]
    assert (gone["repository_id"], gone["name"]) == (None, "click")
    assert (gone["runs"], gone["spend"]) == (0, "2.000000")
    assert gone["uncounted_tokens"] == 3_000_000


def test_without_a_month_the_page_is_of_the_present_one(signed_in, owner, db):
    """Evaluations started this month are counted, with what they cost."""
    set_id, _ = _frozen(signed_in, owner, db)
    _start_evaluation(signed_in, owner, set_id)
    _spend(db, owner[1], 0.25, kind=usage.EVALUATION, agent="solver")

    body = _usage(signed_in, owner, None).json()

    assert body["current"] is True
    assert (body["evaluations"], Decimal(body["spend"])) == (1, Decimal("0.25"))
    assert body["limit"] is None


@pytest.mark.parametrize("month", ["2026-13", "2026-00", "march", "2026-3", "26-03"])
def test_a_month_that_is_not_one_is_refused(signed_in, owner, month):
    """Not a calendar month, or not written as one."""
    assert _usage(signed_in, owner, month).status_code == 422


# --- prices on models --------------------------------------------------------------


def _model_body(**changes) -> dict:
    return {
        "name": "Main model",
        "endpoint": "https://api.example.com/v1",
        "model": "model-a",
        "key": "sk-made-up-for-this-test",
        **changes,
    }


def test_a_saved_model_is_given_a_price_and_can_lose_it(signed_in, owner, db):
    """Both halves together, kept exactly, changed without touching the
    key, and cleared with none.
    """
    url = f"{_base(owner)}/models"

    made = signed_in.post(url, json=_model_body(price_input="3", price_output="15.5"))
    model_id = made.json()["id"]
    changed = signed_in.patch(
        f"{url}/{model_id}", json={"price_input": "2.25", "price_output": "9"}
    )
    renamed = signed_in.patch(f"{url}/{model_id}", json={"name": "Renamed"})
    cleared = signed_in.patch(
        f"{url}/{model_id}", json={"price_input": None, "price_output": None}
    )

    assert made.status_code == 201, made.text
    assert (made.json()["priced"], Decimal(made.json()["price_output"])) == (
        True,
        Decimal("15.5"),
    )
    assert Decimal(changed.json()["price_input"]) == Decimal("2.25")
    # Leaving the prices out leaves them as they are.
    assert Decimal(renamed.json()["price_input"]) == Decimal("2.25")
    assert (cleared.json()["priced"], cleared.json()["price_input"]) == (False, None)
    # The key was never asked for again, and the last test was not forgotten
    # for a change of price.
    assert changed.json()["key_changed_at"] == made.json()["key_changed_at"]


@pytest.mark.parametrize(
    "prices",
    [
        {"price_input": "3"},
        {"price_output": "15"},
        {"price_input": "3", "price_output": None},
        {"price_input": "-1", "price_output": "1"},
        {"price_input": "100001", "price_output": "1"},
        {"price_input": "three", "price_output": "1"},
    ],
)
def test_half_a_price_or_one_that_is_not_an_amount_is_refused(
    signed_in, owner, db, prices
):
    """A cost worked out from one half would look whole and be wrong."""
    response = signed_in.post(f"{_base(owner)}/models", json=_model_body(**prices))

    assert response.status_code == 422
    assert signed_in.get(f"{_base(owner)}/models").json()["models"] == []


def test_the_list_says_what_is_priced_and_in_which_currency(
    signed_in, owner, client, db, priced
):
    """An owner sees the prices. An editor, who only chooses a model, sees
    whether it has one. Both see whether the server's models have.
    """
    signed_in.post(
        f"{_base(owner)}/models", json=_model_body(price_input="3", price_output="15")
    )
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)

    as_owner = signed_in.get(f"{_base(owner)}/models").json()
    as_editor = (
        sign_in_as(_fresh(client), "edith@example.com")
        .get(f"{_base(owner)}/models")
        .json()
    )

    assert as_owner["currency"] == "USD"
    assert (as_owner["server_author_priced"], as_owner["server_designer_priced"]) == (
        True,
        True,
    )
    assert Decimal(as_owner["models"][0]["price_input"]) == 3
    assert as_editor["models"][0]["priced"] is True
    assert as_editor["models"][0]["price_input"] is None
    assert as_editor["models"][0]["price_output"] is None


# --- cost where the work is shown --------------------------------------------------


def test_an_evaluation_shows_what_each_model_cost(signed_in, owner, db):
    """The sum of its attempts' known costs; none when no attempt had one,
    not nought. An attempt shows its own.
    """
    from task_factory.server.tests.test_evaluations import _model

    saved = _model(db, owner)
    set_id, tasks = _frozen(signed_in, owner, db)
    evaluation_id = _start_evaluation(
        signed_in, owner, set_id, models=(saved.id, None)
    ).json()["id"]
    key = str(saved.id)
    _result(db, evaluation_id, tasks[0], key, "solved", cost=Decimal("0.012"))
    first = _result(
        db, evaluation_id, tasks[1], key, "tests_failed", cost=Decimal("0.03")
    )
    _result(db, evaluation_id, tasks[0], "server", "solved", input_tokens=900)
    db.flush()
    url = f"{_base(owner)}/evaluations/{evaluation_id}"

    body = signed_in.get(url).json()
    attempt = signed_in.get(f"{url}/results/{first.id}").json()

    costs = {t["key"]: t["cost"] for t in body["totals"]}
    assert Decimal(costs[key]) == Decimal("0.042")
    assert costs["server"] is None
    assert body["currency"] == "USD"
    assert (Decimal(attempt["cost"]), attempt["currency"]) == (Decimal("0.03"), "USD")


def test_the_home_page_shows_the_months_spend(signed_in, owner, db):
    """What is in the ledger for this month; last month's is not."""
    _spend(db, owner[1], 1.25)
    _spend(db, owner[1], 0.5)
    _spend(db, owner[1], 40, at=datetime.now(UTC).replace(day=1) - timedelta(days=1))

    month = signed_in.get(f"{_base(owner)}/home").json()["month"]

    assert (Decimal(month["model_spend"]), month["currency"]) == (
        Decimal("1.75"),
        "USD",
    )


# --- who may do what ---------------------------------------------------------------


def test_usage_and_the_limit_need_a_session(client, owner):
    """Every route answers 401 without one."""
    assert client.get(f"{_base(owner)}/usage").status_code == 401
    assert client.get(f"{_base(owner)}/spending-limit").status_code == 401
    assert _limit(client, owner, "10").status_code == 401


@pytest.mark.parametrize("role", [Role.EDITOR, Role.VIEWER])
def test_usage_and_the_limit_are_the_owners(signed_in, owner, client, db, role):
    """What the workspace spends, and how much it may, is an owner's to see
    and to set.
    """
    add_member(db, owner[1], "member@example.com", role)
    member = sign_in_as(_fresh(client), "member@example.com")

    assert member.get(f"{_base(owner)}/usage").status_code == 403
    assert member.get(f"{_base(owner)}/spending-limit").status_code == 403
    assert _limit(member, owner, "10").status_code == 403
    db.refresh(owner[1])
    assert owner[1].spending_limit is None


def test_another_workspaces_usage_does_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there, and nothing of it is
    counted in one's own.
    """
    _spend(db, owner[1], 5)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    bob = sign_in_as(_fresh(client), "bob@example.com")

    assert bob.get(f"{_base(owner)}/usage").status_code == 404
    assert bob.get(f"{_base(owner)}/spending-limit").status_code == 404
    assert _limit(bob, owner, "10").status_code == 404
    mine = bob.get(f"/api/v1/workspaces/{other[1].id}/usage").json()
    assert (Decimal(mine["spend"]), mine["models"], mine["repositories"]) == (0, [], [])
