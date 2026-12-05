"""Tests for stage 5 and the six hard checks.

Every hard gate has a pair: a valid task passes it, and a task broken in
exactly that way fails it, and only it. The tasks are real changes to a small
repository, run with the local runner.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine import checks
from task_factory.engine.checks import instruction_has_no_solution_code as leak
from task_factory.engine.checks.base import Observed
from task_factory.engine.config import EngineSettings
from task_factory.engine.models import Baseline, TestRun, ValidationResult
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.stages.implement import plan_change
from task_factory.engine.stages.validate import patch_stats, validate_candidate

CART = "src/shop/cart.py"


@pytest.fixture
def validate(shop_repo: Path, tmp_path: Path):
    """Validate an author's answer against the shop repository."""
    settings = EngineSettings()
    runner = LocalRunner()
    work = tmp_path / "work"
    env = prepare_environment(str(shop_repo), None, settings, runner, work)

    def run(impl) -> ValidationResult:
        plan = plan_change(impl, work / "base")
        assert plan.problems == []
        return validate_candidate(
            impl.instruction, plan, env, work / "base", runner, settings, work / "task"
        )

    return run


def _failed(result: ValidationResult) -> list[str]:
    return [c.name for c in result.failures()]


def test_a_valid_task_passes_all_six_checks(validate, make_impl):
    """The reference case every broken variant below is compared with."""
    result = validate(make_impl())

    assert result.accepted
    assert [c.name for c in result.checks] == [
        "patch_applies",
        "new_tests_pass_with_patch",
        "new_tests_fail_without_patch",
        "existing_tests_still_pass",
        "new_tests_stable_across_runs",
        "instruction_has_no_solution_code",
    ]
    assert all(c.passed and c.hard for c in result.checks)
    assert result.fail_to_pass == [
        "tests.test_discount::test_discount_reduces_amount",
        "tests.test_discount::test_discount_rejects_out_of_range_percent",
    ]
    assert result.pass_to_pass == []
    assert "apply_discount" in result.patch


def test_the_packaged_patch_is_a_real_diff_against_the_base(validate, make_impl):
    """ENG-24: the stored patch, not the model's raw files, is what was tested."""
    patch = validate(make_impl()).patch

    assert patch.startswith("diff --git a/src/shop/cart.py b/src/shop/cart.py")
    assert "+def apply_discount(amount, percent):" in patch
    assert "tests/test_discount.py" not in patch
    # Two blank lines and five lines of code are added; nothing is removed.
    assert patch_stats(patch) == (1, 7)


def test_tests_that_pass_without_the_patch_are_rejected(validate, make_impl):
    """ENG-20: the tests only exercise code that already exists, so they cannot
    tell whether the requirement was implemented.
    """
    toothless = (
        "from shop.cart import total\n\n\n"
        "def test_total_again():\n    assert total([5]) == 5\n"
    )

    result = validate(make_impl(tests=toothless))

    assert _failed(result) == ["new_tests_fail_without_patch"]
    assert result.pass_to_pass == ["tests.test_discount::test_total_again"]


def test_a_new_test_that_fails_with_the_patch_is_rejected(validate, make_impl):
    """ENG-19: the reference solution does not satisfy its own tests, so the
    task is not shown to be solvable.
    """
    wrong = (
        "from shop.cart import apply_discount\n\n\n"
        "def test_discount():\n    assert apply_discount(200, 25) == 999\n"
    )

    result = validate(make_impl(tests=wrong))

    assert "new_tests_pass_with_patch" in _failed(result)
    assert "test_discount" in result.log_tail


def test_a_change_that_breaks_an_existing_test_is_rejected(validate, make_impl):
    """ENG-21: the new feature works, but `total` now returns the wrong sum."""
    breaking = [
        {
            "path": CART,
            "old_text": "    return sum(prices)\n",
            "new_text": (
                "    return sum(prices) + 1\n\n\n"
                "def apply_discount(amount, percent):\n"
                "    if not 0 <= percent <= 100:\n"
                '        raise ValueError("bad percent")\n'
                "    return amount * (100 - percent) / 100\n"
            ),
        }
    ]

    result = validate(make_impl(edits=breaking))

    assert _failed(result) == ["existing_tests_still_pass"]
    broken = result.failures()[0].data["broken"]
    assert broken == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]


def test_a_new_test_that_changes_result_between_runs_is_rejected(validate, make_impl):
    """ENG-22: the test passes the first time and fails the second, by leaving
    a marker file behind. A flaky test would score correct solutions at random.
    """
    flaky = (
        "from pathlib import Path\n\n"
        "from shop.cart import apply_discount\n\n\n"
        "def test_discount():\n    assert apply_discount(200, 25) == 150\n\n\n"
        "def test_only_passes_once():\n"
        "    marker = Path('ran-before')\n"
        "    seen = marker.exists()\n"
        "    marker.write_text('x')\n"
        "    assert not seen\n"
    )

    result = validate(make_impl(tests=flaky))

    assert "new_tests_stable_across_runs" in _failed(result)
    unstable = next(
        c for c in result.checks if c.name == "new_tests_stable_across_runs"
    ).data["unstable"]
    assert unstable == ["tests.test_discount::test_only_passes_once"]


def test_a_requirement_that_repeats_the_solution_is_rejected(validate, make_impl):
    """ENG-23: the instruction contains the body of the reference change. The
    change has only two countable body lines, so this is the short-solution
    rule: repeating at least half of the body fails.
    """
    giveaway = (
        "Add apply_discount. Implement it like this:\n\n"
        "    if not 0 <= percent <= 100:\n"
        '        raise ValueError("percent must be between 0 and 100")\n'
        "    return amount * (100 - percent) / 100\n"
        '    """Return ``amount`` reduced by ``percent`` percent."""\n'
    )

    result = validate(make_impl(instruction=giveaway))

    assert _failed(result) == ["instruction_has_no_solution_code"]


def test_new_tests_the_test_command_does_not_collect_are_rejected(validate, make_impl):
    """A test file pytest never runs proves nothing. Here it is named like a
    test but does not match pytest's `test_*.py` pattern.
    """
    result = validate(make_impl(test_path="tests/discount_test_cases.py"))

    assert "new_tests_pass_with_patch" in _failed(result)
    detail = next(
        c for c in result.checks if c.name == "new_tests_pass_with_patch"
    ).detail
    assert "No test from the new test files ran" in detail


def test_a_change_that_stops_an_existing_test_module_importing_is_rejected(
    validate, make_impl
):
    """ENG-21, fail closed: the patch renames `total`, so the existing test
    module can no longer be imported. Its tests are not in the report at all,
    only one error for the module, and the rest of the suite runs on. Tests
    that are missing are tests that did not pass, never tests to pass over.
    """
    renaming = [
        {
            "path": CART,
            "old_text": "def total(prices):\n",
            "new_text": (
                "def apply_discount(amount, percent):\n"
                "    if not 0 <= percent <= 100:\n"
                '        raise ValueError("bad percent")\n'
                "    return amount * (100 - percent) / 100\n\n\n"
                "def sum_of(prices):\n"
            ),
        }
    ]

    result = validate(make_impl(edits=renaming))

    assert _failed(result) == ["existing_tests_still_pass"]
    assert result.failures()[0].data["broken"] == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]


def test_a_second_new_test_file_that_cannot_import_is_rejected(validate, make_impl):
    """ENG-19, fail closed: of two new test files, one passes and the other
    imports something the reference patch never adds. The file that imported
    must not carry the task.
    """
    impl = make_impl()
    impl = impl.model_copy(
        update={
            "test_files": [
                *impl.test_files,
                type(impl.test_files[0])(
                    path="tests/test_refund.py",
                    content=(
                        "from shop.cart import refund\n\n\n"
                        "def test_refund():\n    assert refund(5) == -5\n"
                    ),
                ),
            ]
        }
    )

    result = validate(impl)

    assert _failed(result) == ["new_tests_pass_with_patch"]
    assert result.failures()[0].data["not_passing"] == ["::tests.test_refund"]


def _observed(after: TestRun, test_paths: list[str]) -> Observed:
    before = TestRun(command="pytest", exit_code=1, duration_s=0.1)
    return Observed(
        baseline=Baseline(
            runs=2, command="pytest", stable_passing=[], failing=[], flaky=[]
        ),
        test_paths=test_paths,
        before=before,
        after=[after, after],
        patch="",
        instruction="",
    )


@pytest.mark.parametrize("recorded", [True, False])
def test_a_new_file_that_cannot_import_is_a_new_test_with_or_without_its_file(
    recorded: bool,
):
    """Not every pytest records the file of a module it could not import, and
    a repository's image holds the repository's own pytest. Either way the
    module is one of the task's new tests, and it did not pass.
    """
    after = TestRun(
        command="pytest",
        exit_code=1,
        duration_s=0.1,
        outcomes={
            "tests.test_discount::test_discount": "passed",
            "::tests.test_refund": "error",
            "::tests.test_unrelated": "error",
        },
        files={
            "tests.test_discount::test_discount": "tests/test_discount.py",
            **({"::tests.test_refund": "tests/test_refund.py"} if recorded else {}),
        },
    )
    seen = _observed(after, ["tests/test_discount.py", "tests/test_refund.py"])

    assert seen.new_tests == {
        "tests.test_discount::test_discount",
        "::tests.test_refund",
    }
    result = checks.new_tests_pass_with_patch.check(seen)
    assert not result.passed
    assert result.data["not_passing"] == ["::tests.test_refund"]


# --- checks that need no repository ------------------------------------------


def test_an_empty_patch_fails_patch_applies():
    """ENG-18: a "change" that alters nothing is not a task."""
    result = checks.patch_applies.check("", applied=False, error="", commit="abc")

    assert result.passed is False
    assert "empty" in result.detail


def test_a_patch_that_does_not_apply_fails_with_gits_message():
    """The reason git gave is kept as evidence."""
    result = checks.patch_applies.check(
        "diff --git a/x b/x\n",
        applied=False,
        error="patch does not apply",
        commit="abc",
    )

    assert result.passed is False
    assert "patch does not apply" in result.detail
    assert result.data["base_commit"] == "abc"


def test_signatures_and_short_lines_do_not_count_as_leaked_solution():
    """A requirement legitimately states a signature, and short lines match by
    coincidence. Only body lines of some length count.
    """
    patch = (
        "+++ b/src/shop/cart.py\n"
        "+def apply_discount(amount, percent, *, rounding=None):\n"
        "+    return None\n"
        "+    result = amount * (100 - percent) / 100\n"
    )
    instruction = (
        "Add `def apply_discount(amount, percent, *, rounding=None):` which may "
        "`return None`."
    )

    assert leak.repeated_solution_lines(instruction, patch) == []
    assert leak.repeated_solution_lines(
        instruction + " result = amount * (100 - percent) / 100", patch
    ) == ["result = amount * (100 - percent) / 100"]


def test_a_result_with_no_checks_is_not_accepted():
    """Fail closed: "no check failed" must never be read as "accepted"."""
    assert ValidationResult(checks=[]).accepted is False


def test_one_repeated_line_of_a_longer_solution_is_tolerated():
    """A single shared line can be an unavoidable error message or coincidence."""
    patch = "\n".join(
        f"+    value_{n} = compute_something_long_enough({n})" for n in range(6)
    )

    assert len(leak.solution_body_lines(patch)) == 6
    assert leak.repeated_solution_lines(
        "It must set value_0 = compute_something_long_enough(0) first.", patch
    ) == ["value_0 = compute_something_long_enough(0)"]


def test_three_repeated_lines_fail_however_long_the_solution_is(validate, make_impl):
    """The absolute limit: three body lines quoted is a giveaway even when they
    are a small share of a long change.
    """
    lines = [f"    value_{n} = amount * (100 - percent) / {n + 1}" for n in range(8)]
    edit = {
        "path": CART,
        "old_text": "    return sum(prices)\n",
        "new_text": (
            "    return sum(prices)\n\n\n"
            "def apply_discount(amount, percent):\n"
            "    if not 0 <= percent <= 100:\n"
            '        raise ValueError("bad percent")\n'
            + "\n".join(lines)
            + "\n    return amount * (100 - percent) / 100\n"
        ),
    }
    quoted = "Do this: " + " then ".join(line.strip() for line in lines[:3])

    result = validate(make_impl(edits=[edit], instruction=quoted))

    assert _failed(result) == ["instruction_has_no_solution_code"]
