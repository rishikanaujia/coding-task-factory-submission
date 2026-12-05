"""Tests for the evaluation job.

A task is made by the real engine on the small `shop` repository and frozen
into a version. Models are scripted solvers, so each outcome can be produced
on demand; the tests are really run, with the local runner.
"""

from __future__ import annotations

import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal  # noqa: E402
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    Evaluation,
    EvaluationResult,
    EvaluationStatus,
    Membership,
    ModelCredential,
    Notification,
    Role,
    Task,
    TaskSet,
    TaskSetVersion,
    TaskSetVersionItem,
    UsageLine,  # noqa: E402
    User,
)
from task_factory.dal.revisions import add_revision
from task_factory.engine.errors import ConfigError, LLMError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import FileRequest, Solution
from task_factory.engine.runner import LocalRunner
from task_factory.engine.tests.conftest import DISCOUNT_EDIT
from task_factory.engine.tests.test_soft_checks import CART, WRONG_EDIT
from task_factory.utils.crypto import Keyring, generate_key, model_context
from task_factory.utils.pricing import Price  # noqa: E402
from task_factory.workers import evaluations
from task_factory.workers.evaluations import (
    EvaluationDeps,
    recover_stale,
    run_evaluation,
)
from task_factory.workers.tests.test_edits import accepted  # noqa: F401

WORKER = "worker-1"
KEY = "sk-made-up-key-used-only-in-tests"
KEYRING = Keyring.from_text(f"1:{generate_key()}")
SERVER = {"key": "server", "model_id": None, "name": "The server's model", "model": "m"}


def _answers(edit: dict = DISCOUNT_EDIT) -> list:
    """A solver's two answers: the file it wants, then its change."""
    return [FileRequest(paths=[CART]), Solution.model_validate({"edits": [edit]})]


def _resolve(host: str) -> list[str]:
    return {"api.example.com": ["93.184.215.20"]}.get(host, [])


@pytest.fixture
def frozen(db: DbSession, accepted: Task) -> TaskSetVersion:  # noqa: F811
    """A version holding the accepted task at revision 1, and someone to
    start an evaluation of it.
    """
    user = User(email="ada@example.com", name="Ada", password_hash="x")
    db.add(user)
    db.flush()
    db.add(
        Membership(user_id=user.id, workspace_id=accepted.workspace_id, role=Role.OWNER)
    )
    task_set = TaskSet(
        workspace_id=accepted.workspace_id, name="Shop", created_at=datetime.now(UTC)
    )
    db.add(task_set)
    db.flush()
    version = TaskSetVersion(
        task_set_id=task_set.id,
        number=1,
        added=1,
        removed=0,
        changed=0,
        frozen_at=datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    db.add(
        TaskSetVersionItem(
            version_id=version.id, task_id=accepted.id, revision=1, position=1
        )
    )
    db.commit()
    return version


def _evaluation(db: DbSession, version: TaskSetVersion, models=None, **settings):
    workspace_id = db.get(TaskSet, version.task_set_id).workspace_id
    evaluation = Evaluation(
        workspace_id=workspace_id,
        version_id=version.id,
        name="Shop benchmark",
        status=EvaluationStatus.QUEUED,
        settings={
            "attempts": 1,
            "time_limit_minutes": 15,
            "solver": "single_request",
            **settings,
        },
        models=models or [SERVER],
        started_by=db.scalars(select(User.id)).first(),
        queued_at=datetime.now(UTC),
    )
    db.add(evaluation)
    db.commit()
    return evaluation


def _deps(tmp_path: Path, shop_repo: Path, solvers, **changes) -> EvaluationDeps:
    """`solvers` is the clients to hand out, in order, one per model; an
    exception in the list is raised in a client's place.
    """
    waiting = list(solvers)
    made: list = []

    def clone(address: str, dest: Path, credential=None) -> None:
        subprocess.run(["git", "clone", "-q", str(shop_repo), str(dest)], check=True)

    def make_solver(saved=None):
        made.append(saved)
        client = waiting.pop(0)
        if isinstance(client, BaseException):
            raise client
        return client

    values = {
        "clone": clone,
        "runner": LocalRunner(),
        "work_dir": tmp_path / "sandbox",
        "make_solver": make_solver,
        "keyring": KEYRING,
        "resolve_host": _resolve,
        # Longer than any test: the shared test connection must not be used
        # from the heartbeat thread.
        "heartbeat_s": 3600,
    }
    deps = EvaluationDeps(**{**values, **changes})
    object.__setattr__(deps, "made", made)
    return deps


def _reload(db: DbSession, row):
    db.expire_all()
    return db.get(type(row), row.id)


def _results(db: DbSession, evaluation: Evaluation) -> list[EvaluationResult]:
    db.expire_all()
    return list(
        db.scalars(
            select(EvaluationResult)
            .where(EvaluationResult.evaluation_id == evaluation.id)
            .order_by(EvaluationResult.model_key, EvaluationResult.attempt)
        )
    )


def _saved(db: DbSession, evaluation_or_version, name: str = "Saved") -> dict:
    """A saved model in the workspace, as an evaluation records one."""
    workspace_id = db.scalars(select(TaskSet.workspace_id)).first()
    model_id = uuid.uuid4()
    blob, version = KEYRING.encrypt(KEY, model_context(workspace_id, model_id))
    db.add(
        ModelCredential(
            id=model_id,
            workspace_id=workspace_id,
            name=name,
            endpoint="https://api.example.com/v1",
            model="model-a",
            secret=blob,
            key_version=version,
        )
    )
    db.commit()
    return {
        "key": str(model_id),
        "model_id": str(model_id),
        "name": name,
        "model": "model-a",
    }


# --- an evaluation that runs to its end --------------------------------------------


def test_a_model_that_solves_the_task_is_recorded_as_solving_it(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """EVA-01, EVA-03. One model, one task: its change passes the task's
    tests, the result says so with the change it wrote, and the evaluation
    is completed and tells whoever started it.
    """
    evaluation = _evaluation(db, frozen)
    solver = FakeLLM(_answers())

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, [solver])
    )

    evaluation = _reload(db, evaluation)
    (result,) = _results(db, evaluation)
    assert evaluation.status is EvaluationStatus.COMPLETED
    assert evaluation.started_at and evaluation.finished_at and evaluation.attempts == 1
    assert (result.model_key, result.attempt, result.revision) == ("server", 1, 1)
    assert result.outcome == "solved"
    assert (result.new_tests, result.new_tests_not_passing) == (2, [])
    assert result.files_changed == [CART]
    assert "+def apply_discount(amount, percent):" in result.patch
    assert solver.remaining == 0
    told = db.scalars(select(Notification)).all()
    assert [(n.kind, n.title) for n in told] == [
        ("evaluation_ended", "Evaluation finished: Shop benchmark")
    ]
    assert not (tmp_path / "sandbox" / f"evaluation-{evaluation.id}").exists()


def test_each_model_is_judged_on_its_own_change(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Two models, one of which gets it wrong. Each gets its own client and
    its own result.
    """
    second = {**SERVER, "key": "second", "name": "Second"}
    evaluation = _evaluation(db, frozen, [SERVER, second])
    solvers = [FakeLLM(_answers()), FakeLLM(_answers(WRONG_EDIT))]

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, solvers)
    )

    outcomes = {r.model_key: r.outcome for r in _results(db, evaluation)}
    assert outcomes == {"server": "solved", "second": "tests_failed"}
    wrong = next(r for r in _results(db, evaluation) if r.model_key == "second")
    assert len(wrong.new_tests_not_passing) >= 1
    assert "return amount - percent" in wrong.patch


def test_the_frozen_revision_is_what_is_attempted_not_the_task_as_it_is_now(
    session_factory,
    db,
    frozen,
    accepted,  # noqa: F811
    shop_repo,
    tmp_path,
):
    """EVA-01. The task is edited after the freeze: its requirement now says
    something else. The model is still given the frozen requirement.
    """
    package = dict(_reload(db, accepted).package)
    package["instruction.md"] = "Do something else entirely, with zebras.\n"
    add_revision(db, accepted.id, accepted.workspace_id, package)
    db.commit()
    evaluation = _evaluation(db, frozen)
    solver = FakeLLM(_answers())

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, [solver])
    )

    (result,) = _results(db, evaluation)
    assert (result.revision, result.outcome) == (1, "solved")
    prompts = " ".join(prompt for _, prompt, _ in solver.requests)
    assert "apply_discount" in prompts and "zebras" not in prompts


def test_another_attempt_is_made_only_until_one_solves_the_task(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Up to three attempts. The first is wrong, the second solves it, and
    a third is not made.
    """
    evaluation = _evaluation(db, frozen, attempts=3)
    solver = FakeLLM([*_answers(WRONG_EDIT), *_answers()])

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, [solver])
    )

    assert [(r.attempt, r.outcome) for r in _results(db, evaluation)] == [
        (1, "tests_failed"),
        (2, "solved"),
    ]
    assert solver.remaining == 0


# --- models that cannot be used ----------------------------------------------------


def test_a_saved_model_is_opened_with_its_key_and_the_key_is_stored_nowhere(
    session_factory, db, frozen, shop_repo, tmp_path, caplog
):
    """The client is built from the saved model's settings. Its key, which
    the model's refusal repeats, reaches neither the result nor the log.
    """
    saved = _saved(db, frozen)
    evaluation = _evaluation(db, frozen, [saved])
    refusing = FakeLLM([LLMError(f"401 invalid key {KEY}")])
    deps = _deps(tmp_path, shop_repo, [refusing])

    with caplog.at_level("DEBUG"):
        run_evaluation(session_factory, evaluation.id, WORKER, deps)

    (result,) = _results(db, evaluation)
    (settings,) = deps.made
    assert (settings.api_key, settings.model) == (KEY, "model-a")
    assert result.outcome == "model_error"
    assert result.detail == "401 invalid key [removed]"
    assert KEY not in caplog.text
    assert _reload(db, evaluation).status is EvaluationStatus.COMPLETED


def test_a_model_that_cannot_be_opened_fails_its_own_attempts_and_the_others_go_on(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """One saved model was removed after the evaluation was started, and the
    server has no model of its own. Neither is asked anything; each of
    their attempts says why. The third model's result stands.
    """
    removed = _saved(db, frozen, "Removed")
    db.execute(
        ModelCredential.__table__.delete().where(
            ModelCredential.id == uuid.UUID(removed["model_id"])
        )
    )
    db.commit()
    working = _saved(db, frozen, "Working")
    evaluation = _evaluation(db, frozen, [removed, SERVER, working])
    solvers = [ConfigError("REASONING_MODEL is not set"), FakeLLM(_answers())]

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, solvers)
    )

    by_key = {r.model_key: r for r in _results(db, evaluation)}
    assert by_key[removed["key"]].outcome == "model_error"
    assert "has been removed" in by_key[removed["key"]].detail
    assert by_key["server"].outcome == "model_error"
    assert "REASONING_MODEL" in by_key["server"].detail
    assert by_key[working["key"]].outcome == "solved"
    assert _reload(db, evaluation).status is EvaluationStatus.COMPLETED


def test_a_repository_that_cannot_be_cloned_is_not_an_attempt_by_any_model(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Nothing about the model was learnt. Recorded as could not run, with
    the reason, and no model is asked.
    """
    from task_factory.utils.git_address import CloneFailed

    def clone(address, dest, credential=None):
        raise CloneFailed("The repository could not be reached.")

    evaluation = _evaluation(db, frozen)
    solver = FakeLLM(_answers())

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [solver], clone=clone),
    )

    (result,) = _results(db, evaluation)
    assert result.outcome == "could_not_run"
    assert "could not be prepared" in result.detail
    assert solver.remaining == 2


# --- stopping, and carrying on -----------------------------------------------------


def test_a_second_start_carries_on_and_never_asks_again_for_a_result_it_has(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Mirrors a worker killed part-way: one model's result is stored, the
    evaluation is queued again. The second start makes only the missing
    attempt.
    """
    second = {**SERVER, "key": "second", "name": "Second"}
    evaluation = _evaluation(db, frozen, [SERVER, second])
    db.add(
        EvaluationResult(
            evaluation_id=evaluation.id,
            task_id=db.scalars(select(Task.id)).first(),
            revision=1,
            model_key="server",
            attempt=1,
            outcome="tests_failed",
            new_tests_not_passing=["t::a"],
            existing_tests_broken=[],
            files_changed=[],
            created_at=datetime.now(UTC),
        )
    )
    db.commit()
    # Left behind by the killed worker.
    left = tmp_path / "sandbox" / f"evaluation-{evaluation.id}" / "repo-0"
    left.mkdir(parents=True)
    untouched = FakeLLM([])
    solver = FakeLLM(_answers())

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [untouched, solver]),
    )

    assert {r.model_key: r.outcome for r in _results(db, evaluation)} == {
        "server": "tests_failed",
        "second": "solved",
    }
    assert solver.remaining == 0
    assert _reload(db, evaluation).status is EvaluationStatus.COMPLETED


def test_an_evaluation_asked_to_stop_ends_before_the_next_attempt(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """The stop is seen before the second model is asked. What was decided
    is kept, and the starter is told it was stopped.
    """
    second = {**SERVER, "key": "second", "name": "Second"}
    evaluation = _evaluation(db, frozen, [SERVER, second])

    class StopsAfterAnswering(FakeLLM):
        def generate(self, system, prompt, schema):
            answer = super().generate(system, prompt, schema)
            if self.remaining == 0:
                with session_factory() as other:
                    other.execute(
                        update(Evaluation)
                        .where(Evaluation.id == evaluation.id)
                        .values(status=EvaluationStatus.STOPPING)
                    )
                    other.commit()
            return answer

    never = FakeLLM(_answers())

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [StopsAfterAnswering(_answers()), never]),
    )

    assert [(r.model_key, r.outcome) for r in _results(db, evaluation)] == [
        ("server", "solved")
    ]
    assert never.remaining == 2
    assert _reload(db, evaluation).status is EvaluationStatus.STOPPED
    assert db.scalars(select(Notification.title)).all() == [
        "Evaluation was stopped: Shop benchmark"
    ]


def test_an_evaluation_that_is_not_queued_is_left_alone(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """The job arrives twice, or for one already ended."""
    evaluation = _evaluation(db, frozen)
    db.execute(
        update(Evaluation)
        .where(Evaluation.id == evaluation.id)
        .values(status=EvaluationStatus.COMPLETED)
    )
    db.commit()

    run_evaluation(
        session_factory, evaluation.id, WORKER, _deps(tmp_path, shop_repo, [])
    )

    assert _results(db, evaluation) == []


def test_a_worker_that_lost_its_evaluation_writes_nothing_more(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Another worker took it over while this one was asking a model. This
    one's result is dropped and it does not end the evaluation.
    """
    evaluation = _evaluation(db, frozen)

    class TakenOver(FakeLLM):
        def generate(self, system, prompt, schema):
            with session_factory() as other:
                other.execute(
                    update(Evaluation)
                    .where(Evaluation.id == evaluation.id)
                    .values(worker="worker-2")
                )
                other.commit()
            return super().generate(system, prompt, schema)

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [TakenOver(_answers())]),
    )

    assert _results(db, evaluation) == []
    evaluation = _reload(db, evaluation)
    assert (evaluation.status, evaluation.worker) == (
        EvaluationStatus.RUNNING,
        "worker-2",
    )


def test_an_unexpected_failure_ends_the_evaluation_without_its_text(
    session_factory, db, frozen, shop_repo, tmp_path, caplog
):
    """A bug's message can hold internals. It is logged and replaced."""

    class Broken(LocalRunner):
        def run_tests(self, *args, **kwargs):
            raise RuntimeError("an internal detail")

    evaluation = _evaluation(db, frozen)

    with caplog.at_level("ERROR"):
        run_evaluation(
            session_factory,
            evaluation.id,
            WORKER,
            _deps(tmp_path, shop_repo, [FakeLLM(_answers())], runner=Broken()),
        )

    evaluation = _reload(db, evaluation)
    assert evaluation.status is EvaluationStatus.FAILED
    assert "internal detail" not in evaluation.error
    assert "an internal detail" in caplog.text


@pytest.mark.parametrize(
    "status, attempts, expected, sent",
    [
        (EvaluationStatus.RUNNING, 1, EvaluationStatus.QUEUED, 1),
        (EvaluationStatus.RUNNING, 3, EvaluationStatus.FAILED, 0),
        (EvaluationStatus.STOPPING, 1, EvaluationStatus.STOPPED, 0),
    ],
)
def test_an_evaluation_whose_worker_died_is_put_right_by_the_scheduler(
    db, frozen, status, attempts, expected, sent
):
    """Sent again to carry on, until it has been started too often; then
    failed. One that was being stopped is stopped. Each ending tells the
    starter.
    """
    evaluation = _evaluation(db, frozen)
    db.execute(
        update(Evaluation)
        .where(Evaluation.id == evaluation.id)
        .values(
            status=status,
            worker="gone",
            attempts=attempts,
            heartbeat_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    db.commit()
    queued: list = []

    recover_stale(db, 60, 60, 3, queued.append)

    assert _reload(db, evaluation).status is expected
    assert len(queued) == sent
    assert len(db.scalars(select(Notification)).all()) == (0 if sent else 1)


def test_the_job_names_the_servers_model_as_the_api_does():
    """The key under which the server's own model is recorded."""
    assert evaluations.SERVER_MODEL == SERVER["key"]


# --- what an evaluation cost ---------------------------------------------------------


class _Metered(FakeLLM):
    """A scripted solver that reports 1,000 tokens in and 100 out for each
    request it has answered.
    """

    def describe(self):
        made = len(self.requests)
        return {
            "model": "scripted",
            "requests": made,
            "input_tokens": 1000 * made,
            "output_tokens": 100 * made,
        }


def _lines(db: DbSession) -> list[UsageLine]:
    """The ledger's lines for evaluations. The run that made the fixture's
    task has lines of its own.
    """
    db.expire_all()
    return list(db.scalars(select(UsageLine).where(UsageLine.kind == "evaluation")))


def test_an_attempt_is_recorded_with_its_cost_and_a_line_of_the_ledger(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """Two requests at 3 in and 15 out for a million. The result carries
    the cost and the ledger has one line for it, naming the model and the
    repository; a price changed afterwards changes neither.
    """
    evaluation = _evaluation(db, frozen)
    price = Price(Decimal("3"), Decimal("15"))

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [_Metered(_answers())], server_price=price),
    )

    (result,) = _results(db, evaluation)
    (line,) = _lines(db)
    assert (result.input_tokens, result.output_tokens) == (2000, 200)
    assert result.cost == Decimal("0.009")
    assert (line.kind, line.agent, line.model) == ("evaluation", "solver", "m")
    assert (line.evaluation_id, line.run_id) == (evaluation.id, None)
    assert (line.input_tokens, line.output_tokens, line.cost) == (
        2000,
        200,
        Decimal("0.009"),
    )
    assert line.repository_name == "shop" and line.repository_id is not None
    assert line.workspace_id == evaluation.workspace_id


def test_a_saved_model_is_costed_at_its_own_price_and_one_without_has_no_cost(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """The saved model has a price and the server's has none. The first's
    attempt has a cost; the second's has its tokens and no cost, not nought.
    """
    saved = _saved(db, frozen)
    row = db.get(ModelCredential, uuid.UUID(saved["model_id"]))
    row.price_input, row.price_output = Decimal("10"), Decimal("0")
    db.commit()
    evaluation = _evaluation(db, frozen, models=[saved, SERVER])

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [_Metered(_answers()), _Metered(_answers())]),
    )

    costs = {r.model_key: (r.input_tokens, r.cost) for r in _results(db, evaluation)}
    assert costs == {saved["key"]: (2000, Decimal("0.02")), "server": (2000, None)}
    lines = {line.model: line.cost for line in _lines(db)}
    assert lines == {"model-a": Decimal("0.02"), "m": None}


def test_an_attempt_that_asked_no_model_writes_no_line(
    session_factory, db, frozen, shop_repo, tmp_path
):
    """The model could not be opened, so nothing was used and nothing is
    recorded as used.
    """
    evaluation = _evaluation(db, frozen)

    run_evaluation(
        session_factory,
        evaluation.id,
        WORKER,
        _deps(tmp_path, shop_repo, [ConfigError("REASONING_API_KEY is not set")]),
    )

    (result,) = _results(db, evaluation)
    assert result.outcome == "model_error" and result.cost is None
    assert _lines(db) == []
