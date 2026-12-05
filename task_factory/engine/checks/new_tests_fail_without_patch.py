"""Hard check: at least one new test fails on the original code and passes with
the patch.

Proves the tests detect the missing behaviour (ENG-20). Without this, a task
could ship with tests that pass whether or not the requirement was implemented,
and every "solution", including doing nothing, would be scored as correct.

New tests that pass either way are allowed and recorded; they guard existing
behaviour. What is required is that at least one test tells the two states apart.
"""

from __future__ import annotations

from task_factory.engine.checks.base import Observed
from task_factory.engine.models import CheckResult

NAME = "new_tests_fail_without_patch"


def check(seen: Observed) -> CheckResult:
    data = {"fail_to_pass": seen.fail_to_pass, "pass_to_pass": seen.pass_to_pass}
    if not seen.fail_to_pass:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=(
                f"No new test fails on {seen.start} and passes with the patch, "
                "so the tests do not detect whether the requirement was implemented."
            ),
            data=data,
        )
    return CheckResult(
        name=NAME,
        passed=True,
        detail=(
            f"{len(seen.fail_to_pass)} new tests fail on {seen.start} and pass "
            f"with the patch; {len(seen.pass_to_pass)} pass either way."
        ),
        data=data,
    )
