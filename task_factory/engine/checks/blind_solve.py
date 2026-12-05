"""Soft check: a solver given only the requirement passes the task's tests.

Evidence that the requirement says enough to solve the task (ENG-27). The
solver sees the requirement and the repository at the base commit, never the
reference patch or the new tests; its change is then tested with those tests.

This check is advisory. Not passing has two possible causes that it cannot
tell apart: the requirement leaves out something the tests depend on, or the
solver was not capable enough. It never rejects a task. Passing is strong
evidence; not passing is a prompt for a person to look.

This module only judges what was observed. Asking the solver and running the
tests happen in `stages/validate.py`.
"""

from __future__ import annotations

from task_factory.engine.checks.base import listed
from task_factory.engine.models import Baseline, CheckResult, TestRun

NAME = "blind_solve"


def not_run(reason: str) -> CheckResult:
    """The result when no solver change could be tested, and why."""
    return CheckResult(
        name=NAME,
        passed=False,
        hard=False,
        detail=f"No solver change could be tested: {reason}",
        data={"tested": False},
    )


def check(
    expected: list[str], baseline: Baseline, run: TestRun, files_changed: list[str]
) -> CheckResult:
    """Judge one run of the whole suite on the solver's change plus the new tests.

    `expected` is the new tests that pass with the reference patch. Fails
    closed: with nothing expected, or nothing run, the check does not pass.
    """
    failing = sorted(set(expected) - run.passed)
    broken = sorted(set(baseline.stable_passing) - run.passed)
    data = {
        "tested": True,
        "new_tests": len(expected),
        "new_tests_not_passing": failing,
        "existing_tests_broken": broken,
        "files_changed": files_changed,
    }
    if not expected:
        detail = "There were no new tests to judge the solver's change by."
    elif failing:
        detail = (
            f"With the solver's change, {len(failing)} of {len(expected)} new "
            f"tests do not pass: {listed(failing)}. The requirement may leave "
            "out something the tests depend on, or the solver may have erred."
        )
    elif broken:
        detail = (
            f"The solver's change passes the new tests but breaks {len(broken)} "
            f"existing tests: {listed(broken)}"
        )
    else:
        detail = (
            f"A solver given only the requirement passed all {len(expected)} new "
            "tests without breaking an existing one."
        )
    return CheckResult(
        name=NAME,
        passed=bool(expected) and not failing and not broken,
        hard=False,
        detail=detail,
        data=data,
    )
