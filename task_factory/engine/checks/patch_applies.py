"""Hard check: the reference patch applies to a fresh copy of the starting state.

Proves the task is reproducible: anyone with the repository at that commit and
the stored patch gets the same code that was validated (ENG-18). For a bug-fix
task the starting state is itself made by a patch, the setup patch that plants
the defect, and that must apply to the base commit first.
"""

from __future__ import annotations

from task_factory.engine.models import CheckResult

NAME = "patch_applies"


def setup_failed(error: str, commit: str) -> CheckResult:
    """The result when a bug-fix task's setup patch does not apply."""
    return CheckResult(
        name=NAME,
        passed=False,
        detail=f"The setup patch does not apply to the base commit: {error}",
        data={"base_commit": commit, "error": error, "setup_patch": True},
    )


def check(
    patch: str, applied: bool, error: str, commit: str, bug_fix: bool = False
) -> CheckResult:
    """`applied` and `error` are the result of `git apply` on a fresh copy of
    the starting state. `bug_fix` only changes how that state is named.
    """
    start = "the base commit with the setup patch" if bug_fix else "the base commit"
    if not patch.strip():
        return CheckResult(
            name=NAME,
            passed=False,
            detail="The reference change is empty: it alters no source file.",
            data={"base_commit": commit},
        )
    if not applied:
        return CheckResult(
            name=NAME,
            passed=False,
            detail=f"The reference patch does not apply to {start}: {error}",
            data={"base_commit": commit, "error": error},
        )
    return CheckResult(
        name=NAME,
        passed=True,
        detail=f"The reference patch applies cleanly to {start}.",
        data={"base_commit": commit},
    )
