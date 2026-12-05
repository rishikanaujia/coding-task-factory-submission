"""Hard check: every reliably passing existing test still passes with the patch.

Proves the change breaks nothing (ENG-21). Only tests that passed in every
baseline run count: a test that was already failing or flaky before the change
says nothing about the change.

For a bug-fix task the same tests must also pass in the starting state, with
the planted defect in place (ENG-50). A defect the repository's own tests
catch is rejected: the task-taker would be handed failing tests that point at
it, and trivial breakage (a syntax error, a missing import) would pass as a
bug. This part is judged first, because a defect that fails it has to be
replaced, whatever else is true.
"""

from __future__ import annotations

from task_factory.engine.checks.base import Observed, listed
from task_factory.engine.models import CheckResult

NAME = "existing_tests_still_pass"


def check(seen: Observed) -> CheckResult:
    protected = set(seen.baseline.stable_passing)
    broken = sorted(protected - seen.passed_every_after_run)
    data: dict[str, object] = {"checked": len(protected), "broken": broken}
    if seen.bug_fix:
        caught = sorted(protected - seen.before.passed)
        data["broken_in_starting_state"] = caught
        if caught:
            return CheckResult(
                name=NAME,
                passed=False,
                detail=(
                    f"The planted defect is caught by {len(caught)} existing "
                    f"tests, so it is not a hidden bug: {listed(caught)}"
                ),
                data=data,
            )
    if broken:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=(
                f"{len(broken)} existing tests no longer pass with the patch: "
                f"{listed(broken)}"
            ),
            data=data,
        )
    return CheckResult(
        name=NAME,
        passed=True,
        detail=(
            f"All {len(protected)} reliably passing existing tests still pass "
            "with the patch"
            + (", and pass with the planted defect." if seen.bug_fix else ".")
        ),
        data=data,
    )
