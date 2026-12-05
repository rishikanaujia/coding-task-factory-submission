"""Tests for the local runner, against small projects written to a temp folder.

These run a real pytest in a subprocess: the point is to prove that outcomes
read back from the report match what the tests actually did.
"""

from __future__ import annotations

from pathlib import Path

from task_factory.engine.runner import LocalRunner, TestRunner

_TEST_CMD = "python -m pytest"


def _project(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def test_outcomes_match_what_the_tests_did(tmp_path: Path):
    """One passing, one failing and one skipped test are each reported as such."""
    project = _project(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": (
                "import pytest\n"
                "from calc import add\n\n"
                "def test_adds():\n    assert add(1, 2) == 3\n\n"
                "def test_wrong():\n    assert add(1, 2) == 4\n\n"
                "@pytest.mark.skip(reason='not here')\n"
                "def test_skipped():\n    assert False\n"
            ),
        },
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD)

    assert run.outcomes == {
        "test_calc::test_adds": "passed",
        "test_calc::test_wrong": "failed",
        "test_calc::test_skipped": "skipped",
    }
    assert run.passed == {"test_calc::test_adds"}
    assert run.exit_code == 1
    assert run.timed_out is False
    assert run.files["test_calc::test_adds"] == "test_calc.py"
    assert "test_wrong" in run.output_tail


def test_a_test_file_that_cannot_import_is_an_error_not_a_pass(tmp_path: Path):
    """This is the "before" state of a task: new tests importing a function that
    does not exist yet. Nothing in that file may count as passed.
    """
    project = _project(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_new.py": (
                "from calc import subtract\n\n"
                "def test_subtracts():\n    assert subtract(3, 1) == 2\n"
            ),
        },
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD)

    assert run.passed == set()
    assert "error" in run.outcomes.values()
    assert run.exit_code != 0


def test_one_module_that_cannot_import_does_not_stop_the_rest(tmp_path: Path):
    """Mirrors pygments, pyyaml and tomlkit (29 November 2026): one test module
    wanted something the environment did not have, pytest stopped with
    "Interrupted: 1 error during collection", nothing ran, and the repository
    was left with no baseline. The module is an error; the others still run.
    """
    project = _project(
        tmp_path,
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": (
                "from calc import add\n\ndef test_adds():\n    assert add(1, 2) == 3\n"
            ),
            "test_optional.py": (
                "import a_package_that_is_not_installed\n\n"
                "def test_never_collected():\n    assert True\n"
            ),
        },
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD)

    assert run.outcomes == {
        "test_calc::test_adds": "passed",
        "::test_optional": "error",
    }
    assert run.passed == {"test_calc::test_adds"}
    assert run.exit_code != 0


def test_paths_limit_the_run_to_those_files(tmp_path: Path):
    """Validation runs only a task's new test files in the before state."""
    project = _project(
        tmp_path,
        {
            "test_a.py": "def test_a():\n    assert True\n",
            "test_b.py": "def test_b():\n    assert True\n",
        },
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD, paths=["test_b.py"])

    assert set(run.outcomes) == {"test_b::test_b"}
    assert run.command == "python -m pytest test_b.py"


def test_a_src_layout_project_is_importable(tmp_path: Path):
    """Many projects keep code under src/ (both development repositories do).
    The local runner stands in for an editable install by adding it to the path.
    """
    project = _project(
        tmp_path,
        {
            "src/shop/__init__.py": "",
            "src/shop/cart.py": "def total(prices):\n    return sum(prices)\n",
            "tests/test_cart.py": (
                "from shop.cart import total\n\n"
                "def test_total():\n    assert total([1, 2]) == 3\n"
            ),
        },
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD)

    assert run.outcomes == {"tests.test_cart::test_total": "passed"}
    assert run.files["tests.test_cart::test_total"] == "tests/test_cart.py"


def test_a_run_over_the_time_limit_is_killed_and_reports_nothing(tmp_path: Path):
    """A hanging test must not hang the engine, and must not count as passing."""
    project = _project(
        tmp_path,
        {"test_slow.py": "import time\n\ndef test_slow():\n    time.sleep(30)\n"},
    )

    run = LocalRunner().run_tests(project, "local", _TEST_CMD, timeout_s=1)

    assert run.timed_out is True
    assert run.exit_code is None
    assert run.outcomes == {}
    assert run.passed == set()
    assert run.duration_s < 20


def test_the_run_leaves_no_report_or_cache_in_the_working_copy(tmp_path: Path):
    """The working copy is later diffed to produce a patch, so a run must not
    add files to it.
    """
    project = _project(tmp_path, {"test_a.py": "def test_a():\n    assert True\n"})

    LocalRunner().run_tests(project, "local", _TEST_CMD)

    assert sorted(p.name for p in project.iterdir()) == ["test_a.py"]


def test_local_runner_satisfies_the_runner_interface(tmp_path: Path):
    """Stages are typed against TestRunner; `prepare` has nothing to build."""
    runner: TestRunner = LocalRunner()

    assert runner.name == "local"
    assert runner.prepare(tmp_path, "pip install -e .", "3.12", "tag") == "local"
