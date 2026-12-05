"""The grader that goes inside a Harbor task (docs/reference/task-package.md,
"As a Harbor task").

This file is not imported by the product at run time: `utils/harbor.py` copies
its text into every Harbor task it writes, once into `environment/` (used when
the image is built) and once into `tests/` (used to grade). It must therefore
run on its own, on whatever Python the task's repository uses: standard
library only, and nothing newer than Python 3.8 at run time. The product's own
tests import it to test it.

Two commands:

    snapshot   at image build time, before anyone has touched the repository:
               record its tracked files, keep a copy of the files the grader
               puts back, and record the pytest configuration pytest itself
               chose. Written to a folder the agent cannot write to.
    grade      after the agent: put the repository's tests back as they were,
               add the task's new tests, run the suite once with the engine's
               own pytest flags and a JUnit report, and write the reward.

The reward is 0.0 if any test that passed at baseline does not pass, and
otherwise the share of the new tests that pass. It fails closed: a test the
report does not name has not passed, and if the report cannot be read no
reward is written at all, which Harbor records as an error rather than a
score.

What it deliberately does not do: switch off automatically loaded pytest
plugins (the baseline was measured with them on), or reinstall the
repository (a solution is graded as it stands in the environment it was
written in).
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

# The engine's pytest flags (task_factory/engine/runner/base.py, PYTEST_FLAGS),
# so that tests are run and named exactly as they were when the task was
# validated. A test in task_factory/tests holds the two together.
# --continue-on-collection-errors matters here too: a new test file that cannot
# be imported yet (before the feature exists) must not stop the session, which
# would leave every existing test unreported, and read as broken.
PYTEST_FLAGS = (
    "-q",
    "-p",
    "no:cacheprovider",
    "-o",
    "junit_family=xunit1",
    "--continue-on-collection-errors",
)

# Worst first, as the engine records a test reported twice.
_SEVERITY = {"error": 3, "failed": 2, "skipped": 1, "passed": 0}

# Folders whose files are the repository's tests and test data.
TEST_DIRS = frozenset({"test", "tests", "testing"})

# Files that run code when Python or pytest starts, wherever they are.
STARTUP_FILES = frozenset({"conftest.py", "sitecustomize.py", "usercustomize.py"})

BASE_FILES = "base-files.json"
BASE_COPY = "base"
PYTEST_CONFIG = "pytest.json"
CONFIG_DIR = "config"
EMPTY_CONFIG = "pytest.ini"


def is_protected(path: str) -> bool:
    """Whether the grader puts `path` back as it was at the base commit (or
    removes it, if the base commit did not have it).

    Test files (`test_*.py`, `*_test.py`), anything in a folder named `test`,
    `tests` or `testing`, and the files that run code when Python or pytest
    starts (`conftest.py`, `sitecustomize.py`, `usercustomize.py`, `*.pth`).
    `utils/harbor.py` leaves out a task whose own patch changes such a file.
    """
    parts = PurePosixPath(path).parts
    if not parts:
        return False
    name = parts[-1]
    is_test_file = name.endswith(".py") and (
        name.startswith("test_") or name.endswith("_test.py")
    )
    return (
        name in STARTUP_FILES
        or name.endswith(".pth")
        or is_test_file
        or any(part in TEST_DIRS for part in parts[:-1])
    )


def parse_junit(report: Path) -> dict[str, str]:
    """Test id -> outcome from a JUnit report, read as the engine reads it
    (task_factory/engine/runner/base.py, parse_junit). Raises `ValueError` if
    the report cannot be read.
    """
    try:
        root = ET.parse(str(report)).getroot()
    except (ET.ParseError, OSError) as exc:
        raise ValueError(f"the test report cannot be read: {exc}") from None
    outcomes: dict[str, str] = {}
    for case in root.iter("testcase"):
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        if case.find("error") is not None:
            outcome = "error"
        elif case.find("failure") is not None:
            outcome = "failed"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        else:
            outcome = "passed"
        previous = outcomes.get(test_id)
        if previous is None or _SEVERITY[outcome] > _SEVERITY[previous]:
            outcomes[test_id] = outcome
    return outcomes


def reward(
    outcomes: dict[str, str], fail_to_pass: list[str], pass_to_pass: list[str]
) -> dict:
    """The reward and what it was made from. A test the report does not name
    counts as not passed. Raises `ValueError` if there are no new tests,
    because then there is nothing to score.
    """
    if not fail_to_pass:
        raise ValueError("the task names no new tests")

    def outcome(test_id: str) -> str:
        return outcomes.get(test_id, "missing")

    broken = {t: outcome(t) for t in pass_to_pass if outcome(t) != "passed"}
    not_passed = {t: outcome(t) for t in fail_to_pass if outcome(t) != "passed"}
    passed = len(fail_to_pass) - len(not_passed)
    value = 0.0 if broken else passed / len(fail_to_pass)
    return {
        "reward": value,
        "new_tests": len(fail_to_pass),
        "new_tests_passed": passed,
        "new_tests_not_passed": not_passed,
        "existing_tests": len(pass_to_pass),
        "existing_tests_broken": broken,
    }


def _tracked_files(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=repo, check=True, capture_output=True
    ).stdout
    return sorted(p for p in out.decode("utf-8", "surrogateescape").split("\0") if p)


def _pytest_config(repo: Path) -> tuple[Path | None, Path]:
    """(the configuration file pytest chose, the folder it stops looking for
    conftest.py at), asked of pytest itself as it starts in `repo`.
    """
    import contextlib
    import io

    import pytest

    found: dict = {}

    class _Ask:
        def pytest_configure(self, config) -> None:
            found["inipath"] = config.inipath
            found["rootpath"] = config.rootpath

    cwd = os.getcwd()
    os.chdir(repo)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pytest.main(["--help", "-p", "no:cacheprovider"], plugins=[_Ask()])
    finally:
        os.chdir(cwd)
    if "rootpath" not in found:
        raise RuntimeError("pytest did not report its configuration")
    inipath = found["inipath"]
    return (
        (Path(inipath) if inipath else None),
        (Path(inipath).parent if inipath else Path(found["rootpath"])),
    )


def snapshot(repo: Path, out: Path) -> None:
    """Record what the grader needs from the untouched repository."""
    files = _tracked_files(repo)
    (out / BASE_COPY).mkdir(parents=True, exist_ok=True)
    for path in files:
        if is_protected(path) and (repo / path).is_file():
            target = out / BASE_COPY / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(repo / path, target)
    (out / BASE_FILES).write_text(json.dumps(files), encoding="utf-8")

    inipath, confcutdir = _pytest_config(repo)
    (out / CONFIG_DIR).mkdir(parents=True, exist_ok=True)
    if inipath is None:
        # No configuration at the base commit: grade with an empty one, so a
        # configuration file the solver adds is not read either.
        config = out / CONFIG_DIR / EMPTY_CONFIG
        config.write_text("", encoding="utf-8")
    else:
        config = out / CONFIG_DIR / inipath.name
        shutil.copy2(inipath, config)
    (out / PYTEST_CONFIG).write_text(
        json.dumps({"config": str(config), "confcutdir": str(confcutdir)}),
        encoding="utf-8",
    )


def restore(repo: Path, state: Path) -> None:
    """Put every protected file back as it was at the base commit, and remove
    any protected file the base commit did not have.
    """
    base_files = set(json.loads((state / BASE_FILES).read_text(encoding="utf-8")))
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            path = Path(dirpath, name)
            relative = path.relative_to(repo).as_posix()
            if is_protected(relative) and relative not in base_files:
                path.unlink()
    for relative in sorted(base_files):
        if not is_protected(relative):
            continue
        source = state / BASE_COPY / relative
        if not source.is_file():
            continue
        target = repo / relative
        if target.is_symlink() or target.is_dir():
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def add_new_tests(repo: Path, new_tests: Path) -> None:
    for source in sorted(new_tests.rglob("*")):
        if source.is_file():
            target = repo / source.relative_to(new_tests)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def run_suite(repo: Path, state: Path, test_cmd: str, report: Path) -> dict[str, str]:
    """Run the whole suite once with the base commit's pytest configuration."""
    config = json.loads((state / PYTEST_CONFIG).read_text(encoding="utf-8"))
    flags = [
        *PYTEST_FLAGS,
        "-c",
        config["config"],
        f"--rootdir={repo}",
        f"--confcutdir={config['confcutdir']}",
        f"--junitxml={report}",
    ]
    env = dict(os.environ, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(
        f"{test_cmd} {shlex.join(flags)}", shell=True, cwd=repo, env=env, check=False
    )
    return parse_junit(report)


def grade(args: argparse.Namespace) -> int:
    repo, state = Path(args.repo), Path(args.state)
    fail_to_pass = json.loads(Path(args.fail_to_pass).read_text(encoding="utf-8"))
    pass_to_pass = json.loads(Path(args.pass_to_pass).read_text(encoding="utf-8"))
    restore(repo, state)
    add_new_tests(repo, Path(args.new_tests))
    report = Path(args.report)
    report.parent.mkdir(parents=True, exist_ok=True)
    if report.exists():
        report.unlink()
    result = reward(
        run_suite(repo, state, args.test_cmd, report), fail_to_pass, pass_to_pass
    )
    Path(args.details).write_text(json.dumps(result, indent=1), encoding="utf-8")
    Path(args.reward).write_text(f"{result['reward']}\n", encoding="utf-8")
    print(
        f"reward {result['reward']}: {result['new_tests_passed']} of "
        f"{result['new_tests']} new tests passed; "
        f"{len(result['existing_tests_broken'])} of {result['existing_tests']} "
        "existing tests broken"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("--repo", required=True)
    snap.add_argument("--out", required=True)
    run = sub.add_parser("grade")
    for name in (
        "repo",
        "state",
        "new-tests",
        "fail-to-pass",
        "pass-to-pass",
        "test-cmd",
        "report",
        "details",
        "reward",
    ):
        run.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        snapshot(Path(args.repo), Path(args.out))
        return 0
    try:
        return grade(args)
    except (ValueError, OSError, KeyError) as exc:
        # No reward is written: Harbor records an error, never a score.
        print(f"grading failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
