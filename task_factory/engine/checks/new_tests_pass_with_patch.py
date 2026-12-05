"""Hard check: with the reference patch, every new test passes.

Proves the task is solvable: at least one implementation, the reference one,
satisfies the tests (ENG-19). Also fails when no new test ran at all, which is
what happens if the new files are somewhere the test command does not look.
"""

from __future__ import annotations

from task_factory.engine.checks.base import Observed, listed
from task_factory.engine.models import CheckResult

NAME = "new_tests_pass_with_patch"


def check(seen: Observed) -> CheckResult:
    not_passing = sorted(seen.new_tests - seen.passed_every_after_run)
    data = {"new_tests": len(seen.new_tests), "not_passing": not_passing}
    if not seen.new_tests:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=(
                "No test from the new test files ran with the reference patch. "
                "The files may be where the test command does not collect them."
            ),
            data=data,
        )
    if not_passing:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=(
                f"{len(not_passing)} of {len(seen.new_tests)} new tests do not pass "
                f"with the reference patch: {listed(not_passing)}"
            ),
            data=data,
        )
    return CheckResult(
        name=NAME,
        passed=True,
        detail=f"All {len(seen.new_tests)} new tests pass with the reference patch.",
        data=data,
    )
