"""Tests for the pipeline: one task with the repair loop, and a whole run.

A scripted model stands in for the agents and the local runner for the
container, so these exercise the real stages end to end without a model, a
network or Docker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine import pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import LLMError, RunnerError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import TaskSpecList
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment

TOOTHLESS_TESTS = (
    "from shop.cart import total\n\n\n"
    "def test_total_again():\n    assert total([5]) == 5\n"
)


@pytest.fixture
def build(shop_repo: Path, tmp_path: Path, discount_spec):
    """Build the discount task with a scripted author."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)

    def run(author: FakeLLM, settings: EngineSettings | None = None):
        return pipeline.build_task(
            discount_spec,
            env,
            work / "base",
            author,
            runner,
            settings or EngineSettings(),
            work / "task",
            ["tests/test_cart.py"],
        )

    return run


def test_a_good_first_answer_is_accepted_in_one_attempt(build, make_impl):
    """The plain case: one request to the author, every check passes."""
    author = FakeLLM([make_impl()])

    outcome = build(author)

    assert outcome.accepted is True
    assert outcome.attempts == 1
    assert outcome.attempt_failures == []
    assert outcome.reason == ""
    assert outcome.implementation is not None
    assert outcome.validation.accepted
    assert (outcome.files_changed, outcome.lines_changed) == (1, 7)
    assert author.remaining == 0


def test_a_failed_attempt_is_repaired_with_the_reasons_fed_back(build, make_impl):
    """ENG-26: the first answer's tests pass without the patch. The second
    request tells the author so, and the corrected answer is accepted.
    """
    author = FakeLLM([make_impl(tests=TOOTHLESS_TESTS), make_impl()])

    outcome = build(author)

    assert outcome.accepted is True
    assert outcome.attempts == 2
    assert outcome.attempt_failures == [["new_tests_fail_without_patch"]]
    repair_prompt = author.requests[1][1]
    assert "Your previous attempt was rejected" in repair_prompt
    assert "No new test fails on the original code" in repair_prompt
    assert "End of the test output from that attempt" in repair_prompt


def test_a_structurally_unusable_answer_is_sent_back_without_running_tests(
    build, make_impl
):
    """ENG-13: an edit that does not match costs an attempt and a request, but
    no test run, and the author is told which edit was wrong.
    """
    bad = make_impl(
        edits=[{"path": "src/shop/cart.py", "old_text": "not in file", "new_text": "x"}]
    )
    author = FakeLLM([bad, make_impl()])

    outcome = build(author)

    assert outcome.accepted is True
    assert outcome.attempts == 2
    assert "old_text was not found" in outcome.attempt_failures[0][0]
    assert "edit 1 (src/shop/cart.py): old_text was not found" in author.requests[1][1]


def test_a_task_is_rejected_after_the_repair_limit(build, make_impl):
    """Two repairs by default, so three attempts, then rejected with the last
    failure as the reason. Nothing is packaged for it.
    """
    author = FakeLLM([make_impl(tests=TOOTHLESS_TESTS)] * 3)

    outcome = build(author)

    assert outcome.accepted is False
    assert outcome.attempts == 3
    assert len(outcome.attempt_failures) == 3
    assert "No new test fails on the original code" in outcome.reason
    assert outcome.implementation is None
    assert author.remaining == 0


def test_the_repair_limit_is_a_setting(build, make_impl):
    """With no repairs allowed, one failed attempt ends the task."""
    author = FakeLLM([make_impl(tests=TOOTHLESS_TESTS)])

    outcome = build(author, EngineSettings(max_repairs=0))

    assert outcome.accepted is False
    assert outcome.attempts == 1


def test_a_model_failure_ends_the_task_without_stopping_anything_else(build):
    """REL-03: the client has already retried; the task is rejected with the
    cause, and the caller carries on with the next one.
    """
    author = FakeLLM([LLMError("rate limited after 2 retries")])

    outcome = build(author)

    assert outcome.accepted is False
    assert outcome.attempts == 1
    assert outcome.reason == "model error: rate limited after 2 retries"


def test_the_working_copies_are_removed_afterwards(build, make_impl, tmp_path: Path):
    """Each attempt clones the repository three times; none may be left behind."""
    build(FakeLLM([make_impl()]))

    assert not (tmp_path / "work" / "task").exists()


# --- a whole run -------------------------------------------------------------


def _other_spec(discount_spec):
    return discount_spec.model_copy(
        update={
            "title": "Count the items in a cart",
            "summary": "Report how many prices were given.",
        }
    )


def test_a_run_goes_from_repository_to_task_outcomes(
    shop_repo: Path, tmp_path: Path, discount_spec, make_impl
):
    """Stages 1 to 5 together: baseline, map, proposals, one accepted task and
    one rejected, with duplicates and invalid proposals reported.
    """
    duplicate = discount_spec.model_copy(update={"title": "Add percentage discounts!"})
    invalid = discount_spec.model_copy(
        update={"title": "Wrong file", "target_files": ["src/shop/missing.py"]}
    )
    second = _other_spec(discount_spec)
    designer = FakeLLM(
        [TaskSpecList(tasks=[discount_spec, duplicate, invalid, second])]
    )
    # The first task is accepted at once. The second never produces a test that
    # detects the change, so it is rejected after its repairs.
    author = FakeLLM([make_impl()] + [make_impl(tests=TOOTHLESS_TESTS)] * 3)

    result = pipeline.run(
        str(shop_repo),
        None,
        2,
        EngineSettings(),
        designer,
        author,
        LocalRunner(),
        tmp_path / "work",
    )

    assert result.proposed == 4
    assert result.dropped_as_duplicate == ["Add percentage discounts!"]
    assert result.dropped_as_invalid == [
        "Wrong file (target file does not exist: src/shop/missing.py)"
    ]
    assert [o.spec.title for o in result.outcomes] == [
        "Add percentage discounts",
        "Count the items in a cart",
    ]
    assert [o.accepted for o in result.outcomes] == [True, False]
    assert len(result.env.baseline.stable_passing) == 2
    assert all(0.0 <= o.max_similarity < 0.6 for o in result.outcomes)
    # The designer saw the repository map; the author saw the real file.
    assert "src/shop/cart.py" in designer.requests[0][1]
    assert "def total(prices):" in author.requests[0][1]


def test_a_run_stops_at_stage_one_when_the_repository_has_no_passing_tests(
    make_repo, tmp_path: Path
):
    """ENG-06: no model is asked for anything if nothing could be validated."""
    repo = make_repo({"test_bad.py": "def test_bad():\n    assert False\n"})
    designer, author = FakeLLM([]), FakeLLM([])

    with pytest.raises(RunnerError):
        pipeline.run(
            str(repo),
            None,
            1,
            EngineSettings(),
            designer,
            author,
            LocalRunner(),
            tmp_path / "work",
        )

    assert designer.requests == []
    assert author.requests == []


def test_a_run_with_no_usable_proposals_has_no_outcomes(
    shop_repo: Path, tmp_path: Path, discount_spec
):
    """Everything proposed was invalid: reported, and the author is never asked."""
    invalid = discount_spec.model_copy(update={"target_files": ["tests/test_cart.py"]})
    author = FakeLLM([])

    result = pipeline.run(
        str(shop_repo),
        None,
        2,
        EngineSettings(),
        FakeLLM([TaskSpecList(tasks=[invalid])]),
        author,
        LocalRunner(),
        tmp_path / "work",
    )

    assert result.outcomes == []
    assert len(result.dropped_as_invalid) == 1
    assert author.requests == []


# --- hooks for a caller that shows progress ----------------------------------------


def test_each_attempt_is_reported_with_what_was_wrong_with_it(
    shop_repo: Path, tmp_path: Path, discount_spec, make_impl
):
    """A failed attempt reports the checks that failed; the accepted one
    reports nothing wrong. The hook changes no result.
    """
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)
    seen: list[tuple[int, list[str]]] = []
    toothless = make_impl(tests=TOOTHLESS_TESTS)

    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        FakeLLM([toothless, make_impl()]),
        runner,
        EngineSettings(),
        work / "task",
        ["tests/test_cart.py"],
        on_attempt=lambda number, problems: seen.append((number, problems)),
    )

    assert outcome.accepted
    assert seen == [(1, ["new_tests_fail_without_patch"]), (2, [])]


def test_a_model_failure_is_reported_as_the_attempt(
    shop_repo: Path, tmp_path: Path, discount_spec
):
    """The caller hears about an attempt that ended in a model error too."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)
    seen: list[tuple[int, list[str]]] = []

    pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        FakeLLM([LLMError("gateway timeout")]),
        runner,
        EngineSettings(),
        work / "task",
        ["tests/test_cart.py"],
        on_attempt=lambda number, problems: seen.append((number, problems)),
    )

    assert seen == [(1, ["model error: gateway timeout"])]


def test_building_stops_between_attempts_when_asked(
    shop_repo: Path, tmp_path: Path, discount_spec, make_impl
):
    """Asked before each attempt. A task stopped this way is neither accepted
    nor rejected, and the author is not asked again.
    """
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)
    toothless = make_impl(tests=TOOTHLESS_TESTS)
    author = FakeLLM([toothless, make_impl()])
    asked: list[int] = []

    def should_stop() -> bool:
        asked.append(len(author.requests))
        return len(author.requests) >= 1

    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        author,
        runner,
        EngineSettings(),
        work / "task",
        ["tests/test_cart.py"],
        should_stop=should_stop,
    )

    assert (outcome.stopped, outcome.accepted, outcome.attempts) == (True, False, 1)
    assert asked == [0, 1]
    assert author.remaining == 1


def test_stopping_before_the_first_attempt_asks_no_model(
    shop_repo: Path, tmp_path: Path, discount_spec, make_impl
):
    """No attempt, no request, no cost."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)
    author = FakeLLM([make_impl()])

    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        author,
        runner,
        EngineSettings(),
        work / "task",
        ["tests/test_cart.py"],
        should_stop=lambda: True,
    )

    assert (outcome.stopped, outcome.attempts, author.requests) == (True, 0, [])
