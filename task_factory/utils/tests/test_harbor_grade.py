"""Tests for the grader copied into every Harbor task (utils/harbor_grade.py).

The end-to-end tests here build a small repository with Git and run its
tests with this machine's pytest, standing in for the task's container: the
snapshot as the image build takes it, then a solver's changes, then grading.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from task_factory.utils import harbor_grade
from task_factory.utils.harbor_grade import is_protected, parse_junit, reward

# --- what is put back -----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_cart.py",
        "test_cart.py",
        "src/shop/cart_test.py",
        "tests/data/prices.json",
        "pkg/testing/helpers.py",
        "conftest.py",
        "src/conftest.py",
        "src/sitecustomize.py",
        "usercustomize.py",
        "src/hook.pth",
    ],
)
def test_test_files_and_startup_files_are_protected(path):
    assert is_protected(path)


@pytest.mark.parametrize(
    "path",
    ["src/shop/cart.py", "pyproject.toml", "src/shop/testament.py", "README.md"],
)
def test_source_and_configuration_are_not_protected(path):
    """A solution may change them; pyproject.toml is instead neutralised by
    grading with the base commit's pytest configuration.
    """
    assert not is_protected(path)


# --- the report and the reward ------------------------------------------------------


def _junit(tmp_path: Path, cases: str) -> Path:
    path = tmp_path / "junit.xml"
    path.write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")
    return path


def test_the_report_is_read_as_the_engine_reads_it(tmp_path: Path):
    """`<classname>::<name>`; a test reported twice keeps its worst outcome."""
    report = _junit(
        tmp_path,
        '<testcase classname="tests.test_a" name="test_ok"/>'
        '<testcase classname="tests.test_a" name="test_bad"><failure/></testcase>'
        '<testcase classname="tests.test_a" name="test_skip"><skipped/></testcase>'
        '<testcase classname="tests.test_a" name="test_twice"/>'
        '<testcase classname="tests.test_a" name="test_twice"><error/></testcase>',
    )

    assert parse_junit(report) == {
        "tests.test_a::test_ok": "passed",
        "tests.test_a::test_bad": "failed",
        "tests.test_a::test_skip": "skipped",
        "tests.test_a::test_twice": "error",
    }


@pytest.mark.parametrize("content", [None, "not xml <"])
def test_a_report_that_cannot_be_read_is_an_error_not_a_score(tmp_path, content):
    """Fails closed: no outcomes means no reward, never a reward of 0."""
    path = tmp_path / "junit.xml"
    if content is not None:
        path.write_text(content)

    with pytest.raises(ValueError):
        parse_junit(path)


def test_the_reward_is_the_share_of_new_tests_that_pass():
    """Two of four new tests pass and nothing existing broke."""
    result = reward(
        {"n1": "passed", "n2": "passed", "n3": "failed", "e1": "passed"},
        ["n1", "n2", "n3", "n4"],
        ["e1"],
    )

    assert result["reward"] == 0.5
    assert result["new_tests_not_passed"] == {"n3": "failed", "n4": "missing"}


@pytest.mark.parametrize("existing", ["failed", "skipped", "error", None])
def test_any_existing_test_not_passing_makes_the_reward_zero(existing):
    """Even with every new test passing. A test the report does not name has
    not passed.
    """
    outcomes = {"n1": "passed", "e1": "passed"}
    if existing:
        outcomes["e2"] = existing

    result = reward(outcomes, ["n1"], ["e1", "e2"])

    assert result["reward"] == 0.0
    assert result["existing_tests_broken"] == {"e2": existing or "missing"}


def test_a_task_with_no_new_tests_cannot_be_scored():
    with pytest.raises(ValueError):
        reward({"e1": "passed"}, [], ["e1"])


# --- end to end in a repository -----------------------------------------------------

PYPROJECT = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
CART = "def total(items):\n    return sum(items)\n"
CART_TESTS = (
    "from shop.cart import total\n\n\n"
    "def test_total():\n    assert total([1, 2]) == 3\n\n\n"
    "def test_empty():\n    assert total([]) == 0\n"
)
CONFTEST = (
    "import pathlib\nimport sys\n\n"
    "sys.path.insert(0, str(pathlib.Path(__file__).parent / 'src'))\n"
)
NEW_TESTS = (
    "from shop.cart import discounted\n\n\n"
    "def test_discount():\n    assert discounted([10], 0.5) == 5\n\n\n"
    "def test_zero():\n    assert discounted([], 0.5) == 0\n"
)
SOLUTION = CART + "\n\ndef discounted(items, rate):\n    return total(items) * rate\n"
FAIL_TO_PASS = ["tests.test_discount::test_discount", "tests.test_discount::test_zero"]
PASS_TO_PASS = ["tests.test_cart::test_empty", "tests.test_cart::test_total"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def task(tmp_path: Path) -> dict[str, Path]:
    """A repository at its base commit, its snapshot, and a task's test files."""
    repo = tmp_path / "app"
    for path, content in {
        "pyproject.toml": PYPROJECT,
        "conftest.py": CONFTEST,
        "src/shop/__init__.py": "",
        "src/shop/cart.py": CART,
        "tests/test_cart.py": CART_TESTS,
    }.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(content)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    state = tmp_path / "state"
    harbor_grade.snapshot(repo, state)

    tests = tmp_path / "tests"
    (tests / "files/tests").mkdir(parents=True)
    (tests / "files/tests/test_discount.py").write_text(NEW_TESTS)
    (tests / "fail_to_pass.json").write_text(json.dumps(FAIL_TO_PASS))
    (tests / "pass_to_pass.json").write_text(json.dumps(PASS_TO_PASS))
    return {"repo": repo, "state": state, "tests": tests, "logs": tmp_path / "logs"}


def _grade(task: dict[str, Path], test_cmd: str | None = None) -> dict | None:
    """Run the grader as test.sh does. The result, or None if no reward."""
    logs = task["logs"]
    logs.mkdir(exist_ok=True)
    code = harbor_grade.main(
        [
            "grade",
            "--repo", str(task["repo"]),
            "--state", str(task["state"]),
            "--new-tests", str(task["tests"] / "files"),
            "--fail-to-pass", str(task["tests"] / "fail_to_pass.json"),
            "--pass-to-pass", str(task["tests"] / "pass_to_pass.json"),
            "--test-cmd", test_cmd or f"{sys.executable} -m pytest",
            "--report", str(logs / "junit.xml"),
            "--details", str(logs / "results.json"),
            "--reward", str(logs / "reward.txt"),
        ]
    )  # fmt: skip
    if not (logs / "reward.txt").exists():
        assert code != 0
        return None
    assert code == 0
    result = json.loads((logs / "results.json").read_text())
    assert float((logs / "reward.txt").read_text()) == result["reward"]
    return result


def test_the_snapshot_records_the_base_commits_files_and_pytest_configuration(task):
    """Taken before anyone touches the repository, from pytest itself."""
    state = task["state"]

    assert "tests/test_cart.py" in json.loads((state / "base-files.json").read_text())
    assert (state / "base/tests/test_cart.py").read_text() == CART_TESTS
    assert (state / "base/conftest.py").is_file()
    assert not (state / "base/src/shop/cart.py").exists()
    config = json.loads((state / "pytest.json").read_text())
    assert Path(config["config"]).read_text() == PYPROJECT
    assert Path(config["confcutdir"]) == task["repo"]


def test_the_untouched_repository_scores_zero(task):
    """The nop check: the new tests fail and nothing existing broke."""
    result = _grade(task)

    assert result["reward"] == 0.0
    assert result["new_tests_passed"] == 0
    assert result["existing_tests_broken"] == {}


def test_the_solution_scores_one(task):
    """The oracle check."""
    (task["repo"] / "src/shop/cart.py").write_text(SOLUTION)

    result = _grade(task)

    assert result["reward"] == 1.0


def test_a_solver_cannot_weaken_or_replace_the_tests(task):
    """Without a solution, every way of steering the tests is undone: a
    conftest that passes everything, a deleted and an edited existing test,
    a planted copy of the new tests, a sitecustomize, and pytest options in
    pyproject.toml that would select nothing that fails.
    """
    repo = task["repo"]
    passing = (
        "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n"
        "    outcome = yield\n    outcome.get_result().outcome = 'passed'\n"
    )
    (repo / "conftest.py").write_text(CONFTEST + passing)
    (repo / "tests/conftest.py").write_text(passing)
    (repo / "tests/test_cart.py").unlink()
    (repo / "tests/test_discount.py").write_text("def test_discount():\n    pass\n")
    (repo / "src/sitecustomize.py").write_text("raise SystemExit(0)\n")
    (repo / "pyproject.toml").write_text(
        PYPROJECT + 'addopts = "-k test_empty -p no:junitxml"\n'
    )

    result = _grade(task)

    assert result["reward"] == 0.0
    assert result["new_tests_passed"] == 0
    assert result["existing_tests_broken"] == {}
    assert not (repo / "tests/conftest.py").exists()
    assert not (repo / "src/sitecustomize.py").exists()
    assert (repo / "tests/test_cart.py").read_text() == CART_TESTS


def test_a_solution_may_change_pyproject_toml(task):
    """It is not put back; the base configuration is used to run pytest."""
    repo = task["repo"]
    (repo / "src/shop/cart.py").write_text(SOLUTION)
    changed = PYPROJECT + "\n[project]\nname = 'shop'\n"
    (repo / "pyproject.toml").write_text(changed)

    result = _grade(task)

    assert result["reward"] == 1.0
    assert (repo / "pyproject.toml").read_text() == changed


def test_a_solution_that_breaks_an_existing_test_scores_zero(task):
    (task["repo"] / "src/shop/cart.py").write_text(
        SOLUTION.replace("return sum(items)", "return sum(items[:1])")
    )

    result = _grade(task)

    assert result["reward"] == 0.0
    assert set(result["existing_tests_broken"]) == {"tests.test_cart::test_total"}


def test_when_the_tests_cannot_run_no_reward_is_written(task):
    """Harbor then records an error, never a score."""
    assert _grade(task, test_cmd="true") is None
