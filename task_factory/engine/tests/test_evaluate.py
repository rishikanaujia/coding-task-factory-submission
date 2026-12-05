"""Tests for one attempt at a task by a model under evaluation.

Each outcome is produced on demand with a scripted solver and the local
runner, on the small `shop` repository.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine import evaluate, pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import LLMError
from task_factory.engine.evaluate import attempt_task
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import TestRun
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.tests.test_soft_checks import CART, WRONG_EDIT


@pytest.fixture
def task(shop_repo: Path, tmp_path: Path, discount_spec, make_impl):
    """The discount task, accepted, and a way to attempt it."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)
    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        FakeLLM([make_impl()]),
        runner,
        EngineSettings(blind_solve=False, partial_patch=False),
        work / "task",
        ["tests/test_cart.py"],
        None,
    )
    assert outcome.accepted
    validation, implementation = outcome.validation, outcome.implementation
    count = [0]

    def attempt(solver, **changes):
        count[0] += 1
        values = {
            "solver": solver,
            "instruction": implementation.instruction,
            "tests": {f.path: f.content for f in implementation.test_files},
            "expected": [*validation.fail_to_pass, *validation.pass_to_pass],
            "setup_patch": validation.setup_patch,
            "env": env,
            "checkout": work / "base",
            "runner": runner,
            "settings": EngineSettings(),
            "workdir": tmp_path / f"attempt-{count[0]}",
            "time_limit_s": 600,
        }
        return attempt_task(**{**values, **changes})

    attempt.patch = validation.patch
    return attempt


def test_a_change_that_makes_the_new_tests_pass_solves_the_task(task, solver_answers):
    """EVA-03. Every new test passes and nothing that passed reliably broke.
    The change the model wrote is kept, as a diff.
    """
    result = task(FakeLLM(solver_answers()))

    assert result.solved and result.outcome == evaluate.SOLVED
    assert (result.new_tests, result.new_tests_not_passing) == (2, [])
    assert result.existing_tests_broken == []
    assert result.files_changed == [CART]
    assert "+def apply_discount(amount, percent):" in result.patch
    assert result.patch.startswith(f"--- a/{CART}\n+++ b/{CART}\n")
    assert result.seconds > 0


def test_the_model_never_sees_the_new_tests_or_the_reference_patch(
    task, solver_answers
):
    """EVA-02. Its two prompts hold the requirement and the original file.
    The copy it reads has no test file of the task in it when it answers.
    """
    seen: list[bool] = []

    class Watching(FakeLLM):
        def generate(self, system, prompt, schema):
            seen.append("test_discount" in prompt or "percent must be" in prompt)
            return super().generate(system, prompt, schema)

    solver = Watching(solver_answers())

    result = task(solver)

    assert result.solved
    assert seen == [False, False]
    for _, prompt, _ in solver.requests:
        assert task.patch.splitlines()[-1] not in prompt


def test_a_wrong_change_is_not_solved_and_says_which_tests_failed(task, solver_answers):
    """Some of the new tests do not pass."""
    result = task(FakeLLM(solver_answers(edits=[WRONG_EDIT])))

    assert result.outcome == evaluate.TESTS_FAILED and not result.solved
    assert result.new_tests == 2 and len(result.new_tests_not_passing) >= 1
    assert "new tests did not pass" in result.detail
    assert "return amount - percent" in result.patch


def test_a_change_that_breaks_an_existing_test_is_not_solved(task, solver_answers):
    """The new tests pass, and `total` no longer works."""
    breaking = {
        "path": CART,
        "old_text": "    return sum(prices)\n",
        "new_text": (
            "    return sum(prices) + 1\n\n\n"
            "def apply_discount(amount, percent):\n"
            "    if not 0 <= percent <= 100:\n"
            '        raise ValueError("percent must be between 0 and 100")\n'
            "    return amount * (100 - percent) / 100\n"
        ),
    }

    result = task(FakeLLM(solver_answers(edits=[breaking])))

    assert result.outcome == evaluate.BROKE_EXISTING
    assert result.new_tests_not_passing == []
    assert result.existing_tests_broken != []


def test_an_answer_that_cannot_be_applied_is_not_solved_and_nothing_is_tested(
    task, solver_answers
):
    """The block to replace is not in the file. No test run is made."""
    missing = {"path": CART, "old_text": "not in the file\n", "new_text": "x\n"}

    class NoTests(LocalRunner):
        def run_tests(self, *args, **kwargs):
            raise AssertionError("must not run tests")

    result = task(FakeLLM(solver_answers(edits=[missing])), runner=NoTests())

    assert result.outcome == evaluate.UNUSABLE
    assert result.patch == "" and result.files_changed == []


def test_a_change_to_a_test_file_is_not_a_usable_answer(task, solver_answers):
    """A model may not write the tests it is judged by."""
    cheat = {
        "path": "tests/test_cart.py",
        "old_text": "def test_total",
        "new_text": "def test_changed",
    }

    result = task(
        FakeLLM(solver_answers(edits=[cheat], paths=[CART, "tests/test_cart.py"]))
    )

    assert result.outcome == evaluate.UNUSABLE


def test_a_model_that_does_not_answer_is_not_solved(task):
    """Mirrors a refused key or a provider that is down."""
    result = task(FakeLLM([LLMError("401 the key was refused\nmore detail")]))

    assert result.outcome == evaluate.MODEL_ERROR
    assert result.detail == "401 the key was refused"


def test_a_refused_key_is_the_model_not_answering_not_an_unusable_answer(task):
    """Mirrors the first real evaluation: a model saved with a wrong key.
    The client raises a configuration error for it, not a model error, and
    the attempt was recorded as "answer could not be used", which says the
    model answered. It did not.
    """
    from task_factory.engine.errors import ConfigError

    class Refused(FakeLLM):
        def generate(self, system, prompt, schema):
            raise ConfigError("the endpoint rejected the API key: 401")

    result = task(Refused([]))

    assert result.outcome == evaluate.MODEL_ERROR
    assert result.detail == "the endpoint rejected the API key: 401"


def test_a_test_run_killed_for_time_is_not_solved(task, solver_answers):
    """Fail closed: a run that did not finish proves nothing."""

    class Slow(LocalRunner):
        def run_tests(self, *args, **kwargs):
            return TestRun(
                command="pytest", exit_code=None, timed_out=True, duration_s=1.0
            )

    result = task(FakeLLM(solver_answers()), runner=Slow())

    assert result.outcome == evaluate.TIMED_OUT
    # What the model wrote is still kept.
    assert result.files_changed == [CART]


def test_the_time_limit_covers_the_models_requests_and_bounds_the_test_run(
    task, solver_answers
):
    """A model that used up the limit is not tested; otherwise the test run
    gets what is left of it.
    """
    limits: list[int] = []

    class Recording(LocalRunner):
        def run_tests(self, *args, **kwargs):
            limits.append(kwargs["timeout_s"])
            return super().run_tests(*args, **kwargs)

    in_time = task(FakeLLM(solver_answers()), runner=Recording(), time_limit_s=120)
    too_slow = task(FakeLLM(solver_answers()), runner=Recording(), time_limit_s=0)

    assert in_time.solved and 0 < limits[0] <= 120
    assert too_slow.outcome == evaluate.TIMED_OUT and len(limits) == 1


def test_a_task_with_no_new_tests_recorded_cannot_be_solved(task, solver_answers):
    """Fail closed: nothing to judge by, so nothing is called solved, and
    the model is not asked.
    """
    solver = FakeLLM(solver_answers())

    result = task(solver, expected=[])

    assert result.outcome == evaluate.COULD_NOT_RUN
    assert solver.remaining == 2


def test_a_starting_state_that_cannot_be_built_is_not_an_attempt(task, solver_answers):
    """Mirrors a setup patch that no longer applies. The model is not asked."""
    solver = FakeLLM(solver_answers())

    result = task(solver, setup_patch="not a patch\n")

    assert result.outcome == evaluate.COULD_NOT_RUN
    assert "starting state could not be built" in result.detail
    assert solver.remaining == 2
