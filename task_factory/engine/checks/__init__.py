"""The validation checks. One module per check, each returning a `CheckResult`.

A check is a pure function of what was observed: it runs nothing and asks no
model. That is the guarantee the engine makes about every accepted task, so
these modules must stay free of model calls and of settings that could switch a
check off.

`HARD_CHECKS` is the fixed list of the five checks that compare test results
and inspect the requirement. The sixth hard check, `patch_applies`, is evaluated
on its own, earlier, because nothing can be observed until the patch applies.

`blind_solve` and `partial_patch` are soft checks: they are recorded as
evidence and never decide whether a task is accepted.
"""

from task_factory.engine.checks import (
    blind_solve,
    existing_tests_still_pass,
    instruction_has_no_solution_code,
    new_tests_fail_without_patch,
    new_tests_pass_with_patch,
    new_tests_stable_across_runs,
    partial_patch,
    patch_applies,
)
from task_factory.engine.checks.base import Observed

HARD_CHECKS = (
    new_tests_pass_with_patch.check,
    new_tests_fail_without_patch.check,
    existing_tests_still_pass.check,
    new_tests_stable_across_runs.check,
    instruction_has_no_solution_code.check,
)

__all__ = ["HARD_CHECKS", "Observed", "blind_solve", "partial_patch", "patch_applies"]
