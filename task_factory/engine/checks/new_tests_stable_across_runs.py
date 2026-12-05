"""Hard check: each new test gives the same result on every run with the patch.

Proves the tests are not flaky (ENG-22). A test that passes only sometimes
would score a correct solution as wrong at random.
"""

from __future__ import annotations

from task_factory.engine.checks.base import Observed, listed
from task_factory.engine.models import CheckResult

NAME = "new_tests_stable_across_runs"


def check(seen: Observed) -> CheckResult:
    unstable = sorted(
        test
        for test in seen.new_tests
        if len({run.outcomes.get(test) for run in seen.after}) > 1
    )
    data = {"runs": len(seen.after), "unstable": unstable}
    if unstable:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=(
                f"{len(unstable)} new tests changed result between runs: "
                f"{listed(unstable)}"
            ),
            data=data,
        )
    return CheckResult(
        name=NAME,
        passed=True,
        detail=f"New tests gave identical results across {len(seen.after)} runs.",
        data=data,
    )
