"""Tests for the worker's side of saved models: decrypting one for use,
testing that it answers, and a run that uses them.

No model is contacted. A scripted client stands in for one, and the key is
made up; several tests are about where it must not end up.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal  # noqa: E402
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    ModelCredential,
    ModelTest,
    Run,
    RunStatus,
    TaskStatus,
    UsageLine,  # noqa: E402
    Workspace,
)
from task_factory.engine.config import NON_REASONING, REASONING, ModelSettings
from task_factory.engine.errors import LLMError
from task_factory.engine.llm import FakeLLM
from task_factory.utils.crypto import Keyring, generate_key, model_context
from task_factory.utils.pricing import Price  # noqa: E402
from task_factory.workers import models, runs
from task_factory.workers.models import (
    ModelUnusable,
    TestDeps,
    open_model,
    recover_stale_tests,
    run_test,
    stored_model,
)
from task_factory.workers.tests.test_runs import (
    DISCOUNT,
    DISCOUNT_ANSWER,
    WORKER,
    Models,
    _deps,
    _designer,
    _tasks,
)

KEY = "sk-made-up-key-used-only-in-tests"
KEYRING = Keyring.from_text(f"1:{generate_key()}")
HOSTS = {"api.example.com": ["93.184.215.20"], "internal.example.com": ["10.0.0.5"]}


def _resolve(host: str) -> list[str]:
    return HOSTS.get(host, [])


def _reload(db: DbSession, row):
    db.expire_all()
    return db.get(type(row), row.id)


def _model(
    db: DbSession,
    workspace_id: uuid.UUID,
    name: str = "Main model",
    endpoint: str = "https://api.example.com/v1",
    keyring: Keyring = KEYRING,
    **values,
) -> ModelCredential:
    """A saved model, as the API stores it."""
    model_id = uuid.uuid4()
    blob, version = keyring.encrypt(KEY, model_context(workspace_id, model_id))
    model = ModelCredential(
        id=model_id,
        workspace_id=workspace_id,
        name=name,
        endpoint=endpoint,
        model="model-a",
        secret=blob,
        key_version=version,
        **values,
    )
    db.add(model)
    db.commit()
    return model


@pytest.fixture
def workspace(db: DbSession) -> Workspace:
    workspace = Workspace(name="Acme", slug="acme-models")
    db.add(workspace)
    db.commit()
    return workspace


class _Answering:
    """A client that answers whatever it is asked, as a working model does."""

    def __init__(self, settings: ModelSettings) -> None:
        self.settings = settings

    def generate(self, system, prompt, schema):
        # Whatever the check asks for, filled in with values of the right
        # kind: this stands for any model that answers properly.
        fields = {
            name: (True if field.annotation is bool else 7)
            if field.annotation in (bool, int)
            else "ok"
            for name, field in schema.model_fields.items()
        }
        return schema.model_validate(fields)

    def describe(self):
        return {"model": self.settings.model}


class _Refusing(_Answering):
    def generate(self, system, prompt, schema):
        raise LLMError(
            f"Error code: 401 - invalid api key {self.settings.api_key}\nmore detail"
        )


def _test_deps(make_client=_Answering, **changes) -> TestDeps:
    values = {"make_client": make_client, "keyring": KEYRING, "resolve": _resolve}
    return TestDeps(**{**values, **changes})


def _testing(db: DbSession, model: ModelCredential) -> None:
    db.execute(
        update(ModelCredential)
        .where(ModelCredential.id == model.id)
        .values(test_status=ModelTest.TESTING, test_requested_at=datetime.now(UTC))
    )
    db.commit()


# --- decrypting a model for use ------------------------------------------------------


def test_a_saved_model_is_opened_with_its_key_for_the_role_asked(db, workspace):
    """What a client is built from: where, which model, and the key."""
    stored = stored_model(_model(db, workspace.id))

    settings = open_model(stored, KEYRING, NON_REASONING, resolve=_resolve)

    assert (settings.endpoint, settings.model, settings.role) == (
        "https://api.example.com/v1",
        "model-a",
        NON_REASONING,
    )
    assert settings.api_key == KEY
    # Neither the stored form nor the settings show the key when printed.
    assert KEY not in repr(settings) and KEY not in repr(stored)


def test_an_endpoint_that_is_no_longer_allowed_is_refused_before_decrypting(
    db, workspace
):
    """Mirrors a record changed behind the API's back, or a host that has
    started to resolve inside the network. The key must never be decrypted
    for an address it may not be sent to.
    """
    stored = stored_model(
        _model(db, workspace.id, endpoint="https://internal.example.com/v1")
    )

    class Untouchable(Keyring):
        def decrypt(self, *args, **kwargs):
            raise AssertionError("must not decrypt")

    with pytest.raises(ModelUnusable, match="not on the public internet"):
        open_model(stored, Untouchable(KEYRING.keys), resolve=_resolve)


def test_an_operator_allowed_host_is_used_and_no_other(db, workspace):
    """The worker has its own copy of the operator's list."""
    stored = stored_model(
        _model(db, workspace.id, endpoint="http://internal.example.com:8000/v1")
    )

    with pytest.raises(ModelUnusable):
        open_model(stored, KEYRING, resolve=_resolve)
    settings = open_model(
        stored,
        KEYRING,
        operator_allowed={"internal.example.com"},
        resolve=_resolve,
    )
    assert settings.api_key == KEY


@pytest.mark.parametrize(
    "keyring",
    [Keyring(), Keyring.from_text(f"1:{generate_key()}")],
    ids=["no key configured", "a different key"],
)
def test_a_key_that_cannot_be_decrypted_stops_the_work(db, workspace, keyring):
    """Fail closed. The user is told to save the key again."""
    stored = stored_model(_model(db, workspace.id))

    with pytest.raises(ModelUnusable, match="can no longer be read"):
        open_model(stored, keyring, resolve=_resolve)


# --- testing a model -----------------------------------------------------------------


def test_a_model_that_answers_is_recorded_as_working(session_factory, db, workspace):
    """One small request, and how long it took."""
    model = _model(db, workspace.id)
    _testing(db, model)
    seen: list[ModelSettings] = []

    def make(settings: ModelSettings):
        seen.append(settings)
        return _Answering(settings)

    run_test(session_factory, model.id, _test_deps(make))

    model = _reload(db, model)
    assert (model.test_status, model.test_message) == (ModelTest.OK, None)
    assert model.tested_at is not None and model.test_seconds is not None
    assert seen[0].api_key == KEY and seen[0].role == REASONING


def test_a_model_that_refuses_the_key_is_recorded_without_the_key(
    session_factory, db, workspace, caplog
):
    """The reason is the first line of what the model's API said, with the
    key taken out, in the database and in the log.
    """
    model = _model(db, workspace.id)
    _testing(db, model)

    with caplog.at_level("DEBUG"):
        run_test(session_factory, model.id, _test_deps(_Refusing))

    model = _reload(db, model)
    assert model.test_status is ModelTest.FAILED
    assert model.test_message == "Error code: 401 - invalid api key [removed]"
    assert KEY not in model.test_message
    assert KEY not in caplog.text


def test_a_failed_test_does_not_name_the_engines_role(session_factory, db, workspace):
    """Mirrors the first real test: the reason read "the model endpoint for
    REASONING rejected the API key", which names something no user chose.
    """

    class Rejecting(_Answering):
        def generate(self, system, prompt, schema):
            raise LLMError("the model endpoint for REASONING rejected the API key")

    model = _model(db, workspace.id)
    _testing(db, model)

    run_test(session_factory, model.id, _test_deps(Rejecting))

    assert "REASONING" not in _reload(db, model).test_message


def test_a_model_that_cannot_be_opened_fails_its_test_saying_why(
    session_factory, db, workspace
):
    """No client is made and no request sent."""
    model = _model(db, workspace.id, endpoint="https://internal.example.com/v1")
    _testing(db, model)

    def must_not_make(settings):
        raise AssertionError("must not contact a model")

    run_test(session_factory, model.id, _test_deps(must_not_make))

    model = _reload(db, model)
    assert model.test_status is ModelTest.FAILED
    assert "not on the public internet" in model.test_message


def test_an_unexpected_failure_is_recorded_without_its_text(
    session_factory, db, workspace, caplog
):
    """A bug's message can hold internals, and here it holds the key."""

    def broken(settings: ModelSettings):
        raise RuntimeError(f"unexpected, holding {settings.api_key}")

    model = _model(db, workspace.id)
    _testing(db, model)

    with caplog.at_level("DEBUG"):
        run_test(session_factory, model.id, _test_deps(broken))

    model = _reload(db, model)
    assert (model.test_status, model.test_message) == (
        ModelTest.FAILED,
        "The test failed unexpectedly.",
    )
    assert "RuntimeError" in caplog.text
    assert KEY not in caplog.text


def test_a_model_that_is_not_waiting_for_a_test_is_left_alone(
    session_factory, db, workspace
):
    """The job arrives for a model nobody asked to test, or one deleted since."""

    def must_not_make(settings):
        raise AssertionError("must not contact a model")

    model = _model(db, workspace.id)

    run_test(session_factory, model.id, _test_deps(must_not_make))
    run_test(session_factory, uuid.uuid4(), _test_deps(must_not_make))

    assert _reload(db, model).test_status is ModelTest.UNTESTED


def test_a_result_is_dropped_if_the_model_was_tested_again_meanwhile(
    session_factory, db, workspace
):
    """A slow test finishes after a newer one was asked for. Its result is
    about an earlier request, and must not be shown as the answer to the
    later one.
    """
    model = _model(db, workspace.id)
    _testing(db, model)

    class AskedAgainMeanwhile(_Answering):
        def generate(self, system, prompt, schema):
            with session_factory() as other:
                other.execute(
                    update(ModelCredential)
                    .where(ModelCredential.id == model.id)
                    .values(test_requested_at=datetime.now(UTC) + timedelta(seconds=1))
                )
                other.commit()
            return super().generate(system, prompt, schema)

    run_test(session_factory, model.id, _test_deps(AskedAgainMeanwhile))

    model = _reload(db, model)
    assert model.test_status is ModelTest.TESTING
    assert model.tested_at is None


def test_a_test_that_never_finished_is_ended_so_the_page_does_not_wait(
    session_factory, db, workspace
):
    """The worker died, or the job was never picked up. A recent one is left
    alone.
    """
    model = _model(db, workspace.id)
    _testing(db, model)

    assert recover_stale_tests(db, 300) == 0
    later = datetime.now(UTC) + timedelta(minutes=10)
    assert recover_stale_tests(db, 300, now=later) == 1

    model = _reload(db, model)
    assert model.test_status is ModelTest.FAILED
    assert model.test_message == "The test did not finish. Try again."


def test_keys_are_removed_from_text():
    """Every key given, and nothing else."""
    assert models.scrub_keys(f"a {KEY} b other", [KEY, "", "other"]) == (
        "a [removed] b [removed]"
    )


# --- a run that uses saved models ----------------------------------------------------


def _choose(db: DbSession, run: Run, **ids) -> None:
    db.execute(
        update(Run)
        .where(Run.id == run.id)
        .values(settings={**run.settings, **{k: str(v) for k, v in ids.items()}})
    )
    db.commit()


def _run_deps(tmp_path: Path, shop_repo: Path, make_models, **changes):
    values = {
        "make_models": make_models,
        "keyring": KEYRING,
        "resolve_host": _resolve,
        **changes,
    }
    return _deps(tmp_path, shop_repo, None, **values)


def test_a_run_builds_its_clients_from_the_models_it_chose(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """Each agent's client is built from the saved model chosen for it, with
    its key and the right role, and the run completes.
    """
    writes = _model(db, ready_run.workspace_id, "Writes")
    designs = _model(db, ready_run.workspace_id, "Designs")
    _choose(db, ready_run, author_model_id=writes.id, designer_model_id=designs.id)
    given: dict = {}

    def make_models(with_solver, author=None, designer=None):
        given.update(author=author, designer=designer)
        return Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(tmp_path, shop_repo, make_models),
    )

    assert _reload(db, ready_run).status is RunStatus.COMPLETED
    assert (given["author"].role, given["designer"].role) == (REASONING, NON_REASONING)
    assert given["author"].api_key == KEY and given["designer"].api_key == KEY
    assert given["author"].endpoint == "https://api.example.com/v1"


def test_a_run_with_only_one_model_chosen_uses_the_servers_for_the_other(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """None for the one not chosen, which the worker fills from its own
    environment.
    """
    writes = _model(db, ready_run.workspace_id)
    _choose(db, ready_run, author_model_id=writes.id)
    given: dict = {}

    def make_models(with_solver, author=None, designer=None):
        given.update(author=author, designer=designer)
        return Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(tmp_path, shop_repo, make_models),
    )

    assert given["author"].api_key == KEY
    assert given["designer"] is None


def _never(*args, **kwargs):
    raise AssertionError("must not build clients or clone")


@pytest.mark.parametrize(
    "prepare, message",
    [
        ("removed", "has been removed"),
        ("wrong_key", "can no longer be read"),
        ("internal", "not on the public internet"),
        ("other_workspace", "has been removed"),
    ],
)
def test_a_run_whose_model_cannot_be_used_fails_before_it_does_anything(
    session_factory, db, ready_run, shop_repo, tmp_path, prepare, message
):
    """RUN-06. The model was removed, its key cannot be decrypted, its
    endpoint is no longer allowed, or the id names another workspace's
    model. No client, no clone, no request; and never a fall back to some
    other model.
    """
    keyring = KEYRING
    if prepare == "internal":
        model = _model(
            db, ready_run.workspace_id, endpoint="https://internal.example.com/v1"
        )
    elif prepare == "other_workspace":
        other = Workspace(name="Other", slug="other-models")
        db.add(other)
        db.commit()
        model = _model(db, other.id)
    else:
        model = _model(db, ready_run.workspace_id)
    _choose(db, ready_run, author_model_id=model.id)
    if prepare == "removed":
        db.delete(db.get(ModelCredential, model.id))
        db.commit()
    if prepare == "wrong_key":
        keyring = Keyring.from_text(f"1:{generate_key()}")

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(tmp_path, shop_repo, _never, clone=_never, keyring=keyring),
    )

    run = _reload(db, ready_run)
    assert (run.status, run.failed_stage) == (RunStatus.FAILED, "prepare")
    assert message in run.error
    assert run.proposed is None and run.models is None


def test_a_models_key_is_removed_from_a_runs_failure(
    session_factory, db, ready_run, shop_repo, tmp_path, caplog
):
    """Whatever a failing step says, the key reaches neither the database
    nor the log.
    """
    model = _model(db, ready_run.workspace_id)
    _choose(db, ready_run, designer_model_id=model.id)

    def make_models(with_solver, author=None, designer=None):
        refusing = FakeLLM([LLMError(f"401 invalid key {designer.api_key}")])
        return Models(refusing, FakeLLM([]))

    with caplog.at_level("DEBUG"):
        runs.run_generation(
            session_factory,
            ready_run.id,
            WORKER,
            _run_deps(tmp_path, shop_repo, make_models),
        )

    run = _reload(db, ready_run)
    assert run.status is RunStatus.FAILED
    assert run.error == "401 invalid key [removed]"
    assert KEY not in caplog.text


def test_a_run_that_chose_no_model_is_built_as_before(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The server's own models: the builder is asked for nothing more."""
    calls: list = []

    def make_models(*args, **kwargs):
        calls.append((args, kwargs))
        return Models(_designer(DISCOUNT), FakeLLM([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(tmp_path, shop_repo, make_models),
    )

    assert calls == [((False,), {})]
    assert _tasks(db, ready_run)[0].status is TaskStatus.ACCEPTED


def test_a_saved_models_own_price_is_what_its_work_costs(
    session_factory, db, ready_run, shop_repo, tmp_path
):
    """The author is a saved model with a price; the designer is the
    server's, which has another. Each agent's work is costed at its own.
    """
    writes = _model(db, ready_run.workspace_id, "Writes")
    writes.price_input, writes.price_output = Decimal("10"), Decimal("20")
    db.commit()
    _choose(db, ready_run, author_model_id=writes.id)

    class Metered(FakeLLM):
        def describe(self):
            return {
                "model": "m",
                "requests": len(self.requests),
                "input_tokens": 1000 * len(self.requests),
                "output_tokens": 1000 * len(self.requests),
            }

    def make_models(with_solver, author=None, designer=None):
        return Models(Metered(_designer(DISCOUNT)._answers), Metered([DISCOUNT_ANSWER]))

    runs.run_generation(
        session_factory,
        ready_run.id,
        WORKER,
        _run_deps(
            tmp_path,
            shop_repo,
            make_models,
            server_prices={
                "author": Price(Decimal("1"), Decimal("1")),
                "designer": Price(Decimal("2"), Decimal("2")),
            },
        ),
    )

    db.expire_all()
    costs = dict(
        db.execute(
            select(UsageLine.agent, func.sum(UsageLine.cost))
            .where(UsageLine.run_id == ready_run.id)
            .group_by(UsageLine.agent)
        ).all()
    )
    assert costs == {"author": Decimal("0.03"), "designer": Decimal("0.004")}
