"""Tests for stage 1: install detection, the baseline, and the whole stage run
against a small repository with the local runner.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine import gitutil
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import GitError, RunnerError
from task_factory.engine.models import TestRun
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import (
    build_baseline,
    checkout_repo,
    detect_install_cmd,
    image_tag,
    prepare_environment,
    repo_name,
    restore_environment,
)

_PIP = "python -m pip install --quiet"


def _run(outcomes: dict[str, str]) -> TestRun:
    return TestRun(
        command="python -m pytest", exit_code=0, duration_s=0.1, outcomes=outcomes
    )


# --- install detection -------------------------------------------------------


def test_a_tests_dependency_group_is_installed_and_dev_is_not(make_repo):
    """Mirrors pallets/itsdangerous and pallets/click: test dependencies are in a
    dependency group named `tests`, beside a `dev` group of linters and release
    tools that would only slow the build.
    """
    repo = make_repo(
        {
            "pyproject.toml": (
                '[project]\nname = "demo"\nversion = "1"\n\n'
                "[dependency-groups]\n"
                'dev = ["ruff", "tox"]\n'
                'docs = ["sphinx"]\n'
                'tests = ["pytest", "freezegun"]\n'
            )
        }
    )

    assert detect_install_cmd(repo) == " && ".join(
        [
            f"{_PIP} --upgrade pip",
            f"{_PIP} -e .",
            f"{_PIP} --group tests",
            f"{_PIP} pytest",
        ]
    )


def test_a_dev_group_is_used_when_there_is_no_test_group(make_repo):
    """Some projects keep test dependencies in `dev`; better that than nothing."""
    repo = make_repo(
        {
            "pyproject.toml": (
                '[project]\nname = "demo"\nversion = "1"\n\n'
                '[dependency-groups]\ndev = ["pytest", "ruff"]\ndocs = ["sphinx"]\n'
            )
        }
    )

    assert f"{_PIP} --group dev" in detect_install_cmd(repo)
    assert "--group docs" not in detect_install_cmd(repo)


def test_test_extras_are_installed_with_the_project(make_repo):
    """The older convention: optional dependencies named for testing."""
    repo = make_repo(
        {
            "pyproject.toml": (
                '[project]\nname = "demo"\nversion = "1"\n\n'
                "[project.optional-dependencies]\n"
                'test = ["pytest"]\ndocs = ["sphinx"]\n'
            )
        }
    )

    assert f'{_PIP} -e ".[test]"' in detect_install_cmd(repo)


def test_test_and_dev_requirements_files_are_installed_but_docs_are_not(make_repo):
    """Requirements files for docs or typing can fail for reasons unrelated to
    running tests, so only the plain, test and dev ones are used.
    """
    repo = make_repo(
        {
            "requirements.txt": "requests\n",
            "requirements-dev.txt": "pytest\n",
            "requirements/tests.txt": "pytest\n",
            "requirements/docs.txt": "sphinx\n",
            "setup.py": "from setuptools import setup\nsetup(name='demo')\n",
        }
    )

    command = detect_install_cmd(repo)

    assert f"{_PIP} -r requirements.txt" in command
    assert f"{_PIP} -r requirements-dev.txt" in command
    assert f"{_PIP} -r requirements/tests.txt" in command
    assert "docs.txt" not in command
    assert f"{_PIP} -e ." in command


def test_a_repository_with_no_packaging_gets_only_pip_and_pytest(make_repo):
    """A bare folder of modules and tests is not installable; do not try."""
    repo = make_repo({"calc.py": "x = 1\n", "test_calc.py": "def test(): pass\n"})

    assert detect_install_cmd(repo) == f"{_PIP} --upgrade pip && {_PIP} pytest"


def test_an_unparseable_pyproject_does_not_stop_detection(make_repo):
    """Detection is best effort: a broken file should lead to pip's own error at
    build time, or to a working install, not to a crash here.
    """
    repo = make_repo({"pyproject.toml": "[project\nname = ", "requirements.txt": "x\n"})

    command = detect_install_cmd(repo)

    assert f"{_PIP} -r requirements.txt" in command
    assert "-e ." not in command


# --- naming ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("https://github.com/pallets/click.git", "click"),
        ("https://github.com/pallets/click/", "click"),
        ("/home/me/My Project", "my-project"),
        ("../itsdangerous", "itsdangerous"),
    ],
)
def test_repo_name_is_short_and_safe_for_an_image_tag(source: str, expected: str):
    """The name goes into an image tag, which allows few characters."""
    assert repo_name(source) == expected


def test_image_tag_changes_with_anything_baked_into_the_image():
    """Reusing an image built with a different install command or Python would
    silently test against the wrong dependencies.
    """
    commit = "a" * 40
    base = image_tag("demo", commit, "pip install -e .", "3.12")

    assert base == image_tag("demo", commit, "pip install -e .", "3.12")
    assert base != image_tag("demo", commit, 'pip install -e ".[test]"', "3.12")
    assert base != image_tag("demo", commit, "pip install -e .", "3.13")
    assert base != image_tag("demo", "b" * 40, "pip install -e .", "3.12")
    assert base.startswith("task-factory/demo:aaaaaaaaaaaa-")


def test_image_tag_changes_with_the_dockerfile(monkeypatch: pytest.MonkeyPatch):
    """An image built from an older recipe (say, without a system package the
    tests need) must not be reused when the recipe changes.
    """
    from task_factory.engine.stages import environment

    commit = "a" * 40
    base = image_tag("demo", commit, "pip install -e .", "3.12")
    monkeypatch.setattr(
        environment,
        "dockerfile_text",
        lambda version, install: f"FROM python:{version}-slim\nRUN {install}\n",
    )

    assert image_tag("demo", commit, "pip install -e .", "3.12") != base


def test_the_image_has_the_less_pager():
    """click's own tests page output through less; without it 24 of them fail
    at the base commit, and the rules need the suite to pass there.
    """
    from task_factory.engine.runner.docker import dockerfile_text

    assert " less " in dockerfile_text("3.12", "pip install -e .").replace("\\", " ")


# --- baseline ----------------------------------------------------------------


def test_baseline_sorts_tests_into_reliable_failing_and_flaky():
    """The three groups, plus a skipped test that belongs to none of them."""
    runs = [
        _run({"t::ok": "passed", "t::bad": "failed", "t::wobbly": "passed",
              "t::skip": "skipped", "t::broken": "error"}),
        _run({"t::ok": "passed", "t::bad": "failed", "t::wobbly": "failed",
              "t::skip": "skipped", "t::broken": "error"}),
    ]  # fmt: skip

    baseline = build_baseline(runs)

    assert baseline.stable_passing == ["t::ok"]
    assert baseline.failing == ["t::bad", "t::broken"]
    assert baseline.flaky == ["t::wobbly"]
    assert baseline.runs == 2


def test_a_test_missing_from_one_run_is_flaky_not_reliable():
    """A test that only sometimes gets collected cannot be relied on."""
    runs = [_run({"t::a": "passed", "t::b": "passed"}), _run({"t::a": "passed"})]

    baseline = build_baseline(runs)

    assert baseline.stable_passing == ["t::a"]
    assert baseline.flaky == ["t::b"]


def test_a_run_with_no_outcomes_leaves_nothing_reliable():
    """Fail closed: one timed-out or unreadable run means no test passed in
    every run.
    """
    runs = [_run({"t::a": "passed"}), _run({})]

    assert build_baseline(runs).stable_passing == []


# --- the whole stage ---------------------------------------------------------


def test_prepare_environment_pins_the_commit_and_records_the_baseline(
    shop_repo: Path, tmp_path: Path
):
    """End to end with the local runner: clone, detect, run twice, classify."""
    env = prepare_environment(
        str(shop_repo), None, EngineSettings(), LocalRunner(), tmp_path / "work"
    )

    assert env.commit == gitutil.head_commit(shop_repo)
    assert env.runner == "local"
    assert env.test_cmd == "python -m pytest"
    assert env.install_cmd.endswith("python -m pip install --quiet pytest")
    assert env.baseline.runs == 2
    assert env.baseline.stable_passing == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]
    assert env.baseline.failing == []
    assert env.baseline.flaky == []


def test_a_test_that_already_fails_is_recorded_and_does_not_stop_the_stage(
    make_repo, tmp_path: Path
):
    """Real repositories often have a few failing tests (click's Windows console
    tests in a Linux container, for example). They are set aside, not fatal.
    """
    repo = make_repo(
        {
            "test_mixed.py": (
                "def test_ok():\n    assert True\n\n"
                "def test_broken():\n    assert False\n"
            )
        }
    )

    env = prepare_environment(
        str(repo), None, EngineSettings(), LocalRunner(), tmp_path / "work"
    )

    assert env.baseline.stable_passing == ["test_mixed::test_ok"]
    assert env.baseline.failing == ["test_mixed::test_broken"]


def test_the_stage_uses_the_requested_commit_not_the_head(
    shop_repo: Path, commit_files, tmp_path: Path
):
    """The head has a failing test; the older commit asked for does not."""
    first = gitutil.head_commit(shop_repo)
    commit_files(
        shop_repo,
        {"tests/test_new.py": "def test_added_later():\n    assert False\n"},
    )

    env = prepare_environment(
        str(shop_repo), first[:10], EngineSettings(), LocalRunner(), tmp_path / "work"
    )

    assert env.commit == first
    assert env.baseline.failing == []


def test_an_override_replaces_the_detected_install_command(
    shop_repo: Path, tmp_path: Path
):
    """ENG-03: detection can be wrong, so the user's command wins."""
    settings = EngineSettings(install_cmd="pip install -e . && pip install pytest")

    env = prepare_environment(
        str(shop_repo), None, settings, LocalRunner(), tmp_path / "work"
    )

    assert env.install_cmd == "pip install -e . && pip install pytest"


def test_the_stage_stops_when_no_test_passes_reliably(make_repo, tmp_path: Path):
    """ENG-06: nothing could be validated against such a repository. The error
    carries what a person needs to fix it.
    """
    repo = make_repo({"test_bad.py": "def test_bad():\n    assert 1 == 2\n"})

    with pytest.raises(RunnerError) as excinfo:
        prepare_environment(
            str(repo), None, EngineSettings(), LocalRunner(), tmp_path / "work"
        )

    message = str(excinfo.value)
    assert "no reliably passing test" in message
    assert "python -m pytest" in message
    assert "assert 1 == 2" in message


def test_the_stage_stops_for_a_repository_with_no_tests(make_repo, tmp_path: Path):
    """No tests at all is the same situation: nothing to protect or compare."""
    repo = make_repo({"calc.py": "x = 1\n"})

    with pytest.raises(RunnerError, match="no reliably passing test"):
        prepare_environment(
            str(repo), None, EngineSettings(), LocalRunner(), tmp_path / "work"
        )


def test_checkout_of_an_unknown_ref_raises_git_error(shop_repo: Path, tmp_path: Path):
    """A mistyped commit stops the run before anything is built."""
    with pytest.raises(GitError):
        checkout_repo(str(shop_repo), "does-not-exist", tmp_path / "base")


def test_each_step_is_reported_in_order_as_it_starts(shop_repo: Path, tmp_path: Path):
    """A caller showing progress sees clone, detect, build, baseline, in that
    order, and nothing else.
    """
    seen: list[str] = []

    prepare_environment(
        str(shop_repo), None, EngineSettings(), LocalRunner(), tmp_path, seen.append
    )

    assert seen == ["clone", "detect", "build", "baseline"]


def test_the_last_step_reported_is_the_one_that_failed(make_repo, tmp_path: Path):
    """The repository's only test fails, so the check stops in the baseline
    step. A caller that remembers the last step reported knows where.
    """
    repo = make_repo({"test_bad.py": "def test_bad():\n    assert False\n"})
    seen: list[str] = []

    with pytest.raises(RunnerError):
        prepare_environment(
            str(repo), None, EngineSettings(), LocalRunner(), tmp_path, seen.append
        )

    assert seen[-1] == "baseline"


def test_a_repository_that_cannot_be_cloned_fails_in_the_clone_step(tmp_path: Path):
    """Nothing after clone is reported when there is nothing to clone."""
    seen: list[str] = []

    with pytest.raises(GitError):
        prepare_environment(
            str(tmp_path / "nowhere"),
            None,
            EngineSettings(),
            LocalRunner(),
            tmp_path / "work",
            seen.append,
        )

    assert seen == ["clone"]


# --- restoring a recorded environment ------------------------------------------


def test_a_recorded_environment_is_restored_without_running_any_test(
    shop_repo: Path, tmp_path: Path
):
    """The checkout is at the recorded commit and the environment is asked
    for, but the baseline is not measured again: tasks must be judged against
    the list of passing tests that was recorded.
    """
    runner = LocalRunner()
    env = prepare_environment(
        str(shop_repo), None, EngineSettings(), runner, tmp_path / "first"
    )

    class NoTests(LocalRunner):
        def run_tests(self, *args, **kwargs):
            raise AssertionError("the baseline must not be measured again")

    checkout = restore_environment(str(shop_repo), env, NoTests(), tmp_path / "second")

    assert checkout == tmp_path / "second" / "base"
    assert gitutil.head_commit(checkout) == env.commit
    assert (checkout / "src" / "shop" / "cart.py").is_file()


def test_restoring_checks_out_the_recorded_commit_not_the_newest(
    shop_repo: Path, tmp_path: Path, commit_files
):
    """The repository has moved on since the check; the run uses the commit
    the check recorded.
    """
    runner = LocalRunner()
    env = prepare_environment(
        str(shop_repo), None, EngineSettings(), runner, tmp_path / "first"
    )
    commit_files(shop_repo, {"src/shop/later.py": "LATER = 1\n"})

    checkout = restore_environment(str(shop_repo), env, runner, tmp_path / "second")

    assert gitutil.head_commit(checkout) == env.commit
    assert not (checkout / "src" / "shop" / "later.py").exists()


def test_restoring_fails_if_the_environment_built_is_not_the_recorded_one(
    shop_repo: Path, tmp_path: Path
):
    """Fail closed: tests must never run in an environment other than the one
    the baseline was measured in.
    """
    runner = LocalRunner()
    env = prepare_environment(
        str(shop_repo), None, EngineSettings(), runner, tmp_path / "first"
    )
    recorded = env.model_copy(update={"image": "task-factory/shop:other"})

    with pytest.raises(RunnerError, match="not the recorded"):
        restore_environment(str(shop_repo), recorded, runner, tmp_path / "second")


def test_a_module_that_cannot_import_is_listed_as_failing_not_dropped(
    make_repo, tmp_path: Path
):
    """Mirrors pygments, pyyaml and tomlkit: one test module that cannot be
    imported used to leave the repository with no reliably passing test, and
    the stage refused it. Now the rest of the suite is the baseline, and the
    module is among the failing, where it is ignored when a task is judged.
    """
    from task_factory.engine.tests.conftest import SHOP_FILES

    repo = make_repo(
        {
            **SHOP_FILES,
            "tests/test_optional.py": (
                "import a_package_that_is_not_installed\n\n\n"
                "def test_never_collected():\n    assert True\n"
            ),
        }
    )

    env = prepare_environment(
        str(repo), None, EngineSettings(), LocalRunner(), tmp_path / "work"
    )

    assert env.baseline.stable_passing == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]
    assert env.baseline.failing == ["::tests.test_optional"]
    assert env.baseline.flaky == []
