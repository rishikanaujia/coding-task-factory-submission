"""The runner interface, and the test-report parsing every runner shares.

A runner executes a repository's tests somewhere (a container, or the current
interpreter) and reports one outcome per test. Outcomes come from the JUnit
report pytest writes, never from scraping console output.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from task_factory.engine.models import TestRun

# How much of a command's output is kept. Enough to show the failure summary at
# the end of a pytest run; the full log is not needed for repair feedback.
OUTPUT_TAIL_CHARS = 6000

# Added to every test command.
# -p no:cacheprovider: do not write .pytest_cache into the working copy.
# junit_family=xunit1: the report format that records each test's file, which is
#   how a task's new tests are told apart from the repository's existing ones.
# --continue-on-collection-errors: a test module that cannot be imported is
#   recorded as an error and the rest of the suite still runs. Without it
#   pytest stops before running anything, and one such module (an optional
#   package the tests want, an unbuilt C extension, a git submodule that was
#   not fetched: pygments, pyyaml and tomlkit, measured on 29 November 2026)
#   left a repository with no baseline at all. Nothing is let through by it:
#   the module is an error, never a pass, and every check asks whether a test
#   is among those that passed, never whether there were no errors.
PYTEST_FLAGS = (
    "-q",
    "-p",
    "no:cacheprovider",
    "-o",
    "junit_family=xunit1",
    "--continue-on-collection-errors",
)

# Worst first. When a report lists a test twice (a pass in the call phase and an
# error in teardown, for example), the worst outcome is the one recorded.
_SEVERITY = {"error": 3, "failed": 2, "skipped": 1, "passed": 0}


class TestRunner(Protocol):
    # The name starts with "Test", so pytest would otherwise try to collect it.
    __test__ = False

    name: str

    def prepare(
        self, checkout: Path, install_cmd: str, python_version: str, tag: str
    ) -> str:
        """Build whatever is needed to test the repository at `checkout`.

        Returns an identifier for the environment (an image tag, for a
        container runner) to pass to `run_tests`. Raises `RunnerError` if it
        cannot be built.
        """
        ...

    def run_tests(
        self,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str] = (),
        timeout_s: int = 900,
    ) -> TestRun:
        """Run the tests in `workdir` and return one outcome per test.

        `paths` limits the run to those test files; empty means the whole
        suite. A run that exceeds `timeout_s` is killed and returned with
        `timed_out=True` and no outcomes.
        """
        ...


def parse_junit(report: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Return (test id -> outcome, test id -> file) from a JUnit XML report.

    Fails closed: a missing or unreadable report yields no outcomes, and every
    caller treats "no test passed" as a failure. A test id is
    `<classname>::<name>` as pytest reports them.
    """
    outcomes: dict[str, str] = {}
    files: dict[str, str] = {}
    try:
        root = ET.parse(report).getroot()
    except (ET.ParseError, OSError):
        return outcomes, files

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
        file = case.get("file")
        if file:
            files[test_id] = file
    return outcomes, files


def tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    """The last `limit` characters of `text`."""
    return text if len(text) <= limit else text[-limit:]
