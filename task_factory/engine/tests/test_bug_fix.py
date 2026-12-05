"""Tests for bug-fix tasks (docs/TDD.md, section 4.13).

A bug-fix task starts from the repository with a planted defect. The author
returns the defect; the engine derives the setup patch (the defect) and the
reference patch (its reverse, which restores the original code). The defect
here is planted in the shop repository's `total`, whose two existing tests
only use non-negative prices.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from task_factory.engine import cli, pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import PackageError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import (
    FileRequest,
    Implementation,
    Solution,
    TaskSize,
    TaskSpec,
    TaskSpecList,
    TaskType,
)
from task_factory.engine.report import new_run_dir
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.stages.implement import build_prompt, plan_change
from task_factory.engine.stages.package import read_package

pytestmark = pytest.mark.usefixtures("isolated_cli")

CART = "src/shop/cart.py"
ORIGINAL_LINE = "    return sum(prices)\n"

# Hidden: the existing tests use only non-negative prices, so they still pass.
HIDDEN_DEFECT = {
    "path": CART,
    "old_text": ORIGINAL_LINE,
    "new_text": "    return sum(price for price in prices if price > 0)\n",
}
# Caught: every existing test of `total` fails with this.
OBVIOUS_DEFECT = {
    "path": CART,
    "old_text": ORIGINAL_LINE,
    "new_text": "    return sum(prices) + 1\n",
}
REFUND_TESTS = (
    "from shop.cart import total\n\n\n"
    "def test_a_refund_reduces_the_total():\n"
    "    assert total([5, -2]) == 3\n\n\n"
    "def test_only_refunds_give_a_negative_total():\n"
    "    assert total([-4]) == -4\n"
)
BUG_REPORT = (
    "`total` gives the wrong answer when a cart contains refunds. A refund is a "
    "negative price and must reduce the total: a cart of 5 and -2 totals 3, and "
    "a cart holding only -4 totals -4."
)


@pytest.fixture
def bug_spec() -> TaskSpec:
    return TaskSpec(
        title="Total ignores refunds",
        type=TaskType.BUG_FIX,
        size=TaskSize.SMALL,
        area=CART,
        summary="The cart total must count negative prices (refunds).",
        target_files=[CART],
        target_definitions=["total"],
    )


def _impl(
    edits: list[dict] | None = None,
    tests: str = REFUND_TESTS,
    instruction: str = BUG_REPORT,
    new_files: list[dict] | None = None,
) -> Implementation:
    return Implementation.model_validate(
        {
            "instruction": instruction,
            "edits": [HIDDEN_DEFECT] if edits is None else edits,
            "new_files": new_files or [],
            "test_files": [{"path": "tests/test_refunds.py", "content": tests}],
        }
    )


@pytest.fixture
def build(shop_repo: Path, tmp_path: Path, bug_spec):
    """Build the bug-fix task with scripted author answers."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)

    def run(*answers, solver: FakeLLM | None = None, **settings):
        author = FakeLLM(list(answers))
        outcome = pipeline.build_task(
            bug_spec,
            env,
            work / "base",
            author,
            runner,
            EngineSettings(**settings),
            work / "task",
            ["tests/test_cart.py"],
            solver,
        )
        return outcome, author

    return run


def _failed(outcome) -> list[str]:
    return [c.name for c in outcome.validation.failures()]


def test_a_hidden_defect_with_tests_that_catch_it_is_accepted(build):
    """The valid case: all six checks pass, and the two patches are each
    other's reverse.
    """
    outcome, _ = build(_impl())

    validation = outcome.validation
    assert outcome.accepted
    assert [c.name for c in validation.checks if c.hard] == [
        "patch_applies",
        "new_tests_pass_with_patch",
        "new_tests_fail_without_patch",
        "existing_tests_still_pass",
        "new_tests_stable_across_runs",
        "instruction_has_no_solution_code",
    ]
    assert validation.fail_to_pass == [
        "tests.test_refunds::test_a_refund_reduces_the_total",
        "tests.test_refunds::test_only_refunds_give_a_negative_total",
    ]
    # The setup patch plants the defect; the reference patch removes it.
    assert (
        "+    return sum(price for price in prices if price > 0)"
        in validation.setup_patch
    )
    assert "-    return sum(prices)" in validation.setup_patch
    assert "-    return sum(price for price in prices if price > 0)" in validation.patch
    assert "+    return sum(prices)" in validation.patch
    assert "tests/test_refunds.py" not in validation.patch + validation.setup_patch


def test_the_checks_describe_the_starting_state_as_having_the_defect(build):
    """Evidence must say what was actually tested: for a bug fix the new tests
    fail on the code with the defect, not on "the original code".
    """
    outcome, _ = build(_impl())

    details = {c.name: c.detail for c in outcome.validation.checks}
    assert details["patch_applies"] == (
        "The reference patch applies cleanly to the base commit with the setup patch."
    )
    assert (
        "2 new tests fail on the code with the planted defect"
        in details["new_tests_fail_without_patch"]
    )
    assert details["existing_tests_still_pass"].endswith(
        "and pass with the planted defect."
    )
    assert outcome.validation.commands[0].startswith(
        "[base commit with the setup patch]"
    )


def test_a_defect_the_existing_tests_catch_is_rejected(build):
    """ENG-50, the bug-fix rule. The defect breaks both existing tests of
    `total`, so it is not a hidden bug: the task-taker would be handed failing
    tests that point straight at it.
    """
    outcome, _ = build(_impl(edits=[OBVIOUS_DEFECT]), max_repairs=0)

    check = next(
        c for c in outcome.validation.checks if c.name == "existing_tests_still_pass"
    )
    assert outcome.accepted is False
    assert _failed(outcome) == ["existing_tests_still_pass"]
    assert check.data["broken_in_starting_state"] == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]
    assert check.data["broken"] == []
    assert "The planted defect is caught by 2 existing tests" in check.detail


def test_a_caught_defect_is_sent_back_with_the_tests_that_caught_it(build):
    """The repair loop: the author is told which existing tests caught the
    defect, sees their output, and the hidden defect it returns next is
    accepted.
    """
    outcome, author = build(_impl(edits=[OBVIOUS_DEFECT]), _impl())

    assert outcome.accepted is True
    assert outcome.attempts == 2
    assert outcome.attempt_failures == [["existing_tests_still_pass"]]
    repair_prompt = author.requests[1][1]
    assert "The planted defect is caught by 2 existing tests" in repair_prompt
    assert "tests.test_cart::test_total" in repair_prompt
    # The output shown is from the run with the defect, where the tests failed.
    assert "test_cart.py" in repair_prompt.split("End of the test output")[1]


def test_tests_that_do_not_notice_the_defect_are_rejected(build):
    """The tests pass with the defect in place, so they would score "did
    nothing" as a correct fix.
    """
    blind = (
        "from shop.cart import total\n\n\n"
        "def test_sum():\n    assert total([2, 3]) == 5\n"
    )

    outcome, _ = build(_impl(tests=blind), max_repairs=0)

    assert _failed(outcome) == ["new_tests_fail_without_patch"]
    assert "the code with the planted defect" in outcome.reason


def test_tests_that_fail_on_the_original_code_are_rejected(build):
    """The fix is the original code. Tests it does not pass are wrong tests."""
    wrong = (
        "from shop.cart import total\n\n\n"
        "def test_refund():\n    assert total([5, -2]) == 99\n"
    )

    outcome, _ = build(_impl(tests=wrong), max_repairs=0)

    assert "new_tests_pass_with_patch" in _failed(outcome)


def test_a_bug_fix_answer_with_new_source_files_is_refused_before_running(
    shop_repo: Path,
):
    """A defect lives in existing code. A new file cannot be a planted bug."""
    impl = _impl(new_files=[{"path": "src/shop/extra.py", "content": "X = 1\n"}])

    plan = plan_change(impl, shop_repo, bug_fix=True)

    assert plan.bug_fix is True
    assert any("new_files must be empty for a bug-fix task" in p for p in plan.problems)
    # The same answer is acceptable in shape for a feature.
    assert plan_change(impl, shop_repo).problems == []


def test_the_author_is_asked_to_plant_a_defect_not_to_write_a_fix(
    shop_repo: Path, bug_spec, discount_spec
):
    """The bug-fix prompt asks for a hidden defect and a bug report; the
    feature prompt is unchanged.
    """
    prompt = build_prompt(shop_repo, bug_spec, ["tests/test_cart.py"], 60_000)
    feature = build_prompt(shop_repo, discount_spec, ["tests/test_cart.py"], 60_000)

    assert "You will plant one defect" in prompt
    assert "every existing test of the project must still pass with it" in prompt
    assert "Do not say which file, function or line" in " ".join(prompt.split())
    assert "def total(prices):" in prompt
    assert "plant one defect" not in feature
    assert "a reference implementation" not in prompt


def test_the_solver_starts_from_the_code_with_the_defect(build):
    """Blind solve for a bug fix: the solver is shown the defective code, never
    the tests, and its fix is tested from the starting state.
    """
    fix = {
        "path": CART,
        "old_text": "    return sum(price for price in prices if price > 0)\n",
        "new_text": "    return sum(prices)\n",
    }
    solver = FakeLLM(
        [FileRequest(paths=[CART]), Solution.model_validate({"edits": [fix]})]
    )

    outcome, _ = build(_impl(), solver=solver)

    check = next(c for c in outcome.validation.checks if c.name == "blind_solve")
    shown = solver.requests[1][1]
    assert check.passed is True
    assert "if price > 0" in shown
    assert "test_refunds" not in shown and "total([5, -2])" not in shown
    assert BUG_REPORT in shown


# --- the package ----------------------------------------------------------------


@pytest.fixture
def package(
    shop_repo: Path, tmp_path: Path, bug_spec, discount_spec, make_impl
) -> Path:
    """A run with one bug fix and one feature; returns the run folder."""
    out = new_run_dir(tmp_path / "runs")
    pipeline.run(
        str(shop_repo),
        None,
        2,
        EngineSettings(),
        FakeLLM([TaskSpecList(tasks=[bug_spec, discount_spec])]),
        FakeLLM([_impl(), make_impl()]),
        LocalRunner(),
        tmp_path / "work",
        out,
    )
    return out


def test_a_bug_fix_package_carries_its_setup_patch(package: Path):
    """ENG-51: one more file than other packages, recorded in task.toml. The
    feature package from the same run has neither.
    """
    bug = package / "tasks" / "001-total-ignores-refunds"
    feature = package / "tasks" / "002-add-percentage-discounts"

    task = tomllib.loads((bug / "task.toml").read_text())
    assert task["task"]["type"] == "bug_fix"
    assert task["repository"]["setup_patch"] == "setup/bug.diff"
    assert "if price > 0" in (bug / "setup" / "bug.diff").read_text()
    assert not (feature / "setup").exists()
    assert (
        "setup_patch"
        not in tomllib.loads((feature / "task.toml").read_text())["repository"]
    )
    report = json.loads((package / "report.json").read_text())
    assert report["spread"]["accepted"]["type"] == {"bug_fix": 1, "feature": 1}


def test_a_bug_fix_package_reproduces_by_hand(
    package: Path, shop_repo: Path, tmp_path: Path
):
    """Base commit, setup patch, tests, then the solution patch. With the
    defect the new tests fail and the existing ones pass; with the fix
    everything passes and the file is the original again.
    """
    bug = package / "tasks" / "001-total-ignores-refunds"
    task = tomllib.loads((bug / "task.toml").read_text())
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(shop_repo), str(clone)], check=True)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=clone, check=True)

    def pytest_on(*paths: str) -> int:
        env = {
            "PYTHONPATH": str(clone / "src"),
            "PATH": __import__("os").environ["PATH"],
        }
        command = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *paths]
        return subprocess.run(
            command, cwd=clone, env=env, capture_output=True
        ).returncode

    git("checkout", "-q", task["repository"]["base_commit"])
    original = (clone / CART).read_text()
    git("apply", str(bug / task["repository"]["setup_patch"]))
    for rel in task["tests"]["files"]:
        (clone / rel).write_text((bug / "tests" / rel).read_text())

    assert pytest_on("tests/test_refunds.py") != 0
    assert pytest_on("tests/test_cart.py") == 0
    git("apply", str(bug / "solution" / "patch.diff"))
    assert pytest_on() == 0
    assert (clone / CART).read_text() == original


def test_a_bug_fix_package_validates_and_reads_back(
    package: Path, shop_repo: Path, capsys
):
    """`task-factory validate` applies the setup patch first."""
    bug = package / "tasks" / "001-total-ignores-refunds"

    assert "if price > 0" in read_package(bug).setup_patch
    code = cli.main(
        ["validate", str(bug), "--repo", str(shop_repo), "--runner", "local"]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert out.count("[pass]") == 6
    assert "pass with the planted defect" in out


def test_a_bug_fix_package_whose_defect_is_no_longer_hidden_is_not_valid(
    package: Path, shop_repo: Path, capsys
):
    """The setup patch was changed to a defect the existing tests catch (and
    the solution patch to match, so both still apply).
    """
    bug = package / "tasks" / "001-total-ignores-refunds"
    for name in ("setup/bug.diff", "solution/patch.diff"):
        path = bug / name
        path.write_text(
            path.read_text().replace(
                "sum(price for price in prices if price > 0)", "sum(prices) + 1"
            )
        )

    code = cli.main(
        ["validate", str(bug), "--repo", str(shop_repo), "--runner", "local"]
    )

    assert code == 1
    assert "[FAIL] existing_tests_still_pass: The planted defect is caught" in (
        capsys.readouterr().out
    )


def test_a_bug_fix_package_with_a_bad_setup_patch_is_refused_or_not_valid(
    package: Path, shop_repo: Path, capsys
):
    """Missing, empty or elsewhere: refused when read. Present but not
    applying: not valid, by the patch check.
    """
    bug = package / "tasks" / "001-total-ignores-refunds"
    setup = bug / "setup" / "bug.diff"
    good = setup.read_text()
    toml = (bug / "task.toml").read_text()

    setup.write_text(good.replace(" def total(prices):", " def sum_all(p):"))
    code = cli.main(
        ["validate", str(bug), "--repo", str(shop_repo), "--runner", "local"]
    )
    assert code == 1
    assert "The setup patch does not apply" in capsys.readouterr().out

    setup.write_text("\n")
    with pytest.raises(PackageError, match="is empty"):
        read_package(bug)

    setup.unlink()
    with pytest.raises(PackageError, match="cannot be read"):
        read_package(bug)

    (bug / "task.toml").write_text(toml.replace("setup/bug.diff", "../../../x.diff"))
    with pytest.raises(PackageError, match="setup_patch must be"):
        read_package(bug)
