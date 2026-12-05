"""Hard check: the requirement does not hand over the solution.

Proves the task is not given away (ENG-23). The requirement is what a
task-taker reads; if it repeats the body of the reference change line for line,
solving the task is copying.

Signatures, imports, comments and short lines are not counted. A requirement
legitimately states names and signatures, and short lines (`return None`) match
by coincidence.
"""

from __future__ import annotations

from task_factory.engine.checks.base import Observed
from task_factory.engine.models import CheckResult

NAME = "instruction_has_no_solution_code"

# This many repeated body lines fails the check whatever the size of the change.
LEAKED_LINES_LIMIT = 3

# A short solution may have fewer body lines than that limit in total, so the
# absolute limit alone would let a two-line solution be quoted whole. Repeating
# at least this share of the body, and at least two lines, also fails.
LEAKED_SHARE_LIMIT = 0.5

# Lines shorter than this are too likely to match by chance.
MIN_LINE_CHARS = 30

_NOT_BODY = ("def ", "async def ", "class ", "import ", "from ", "#", '"""', "'''", "@")


def solution_body_lines(patch: str) -> list[str]:
    """The lines a patch adds that count as solution body, without duplicates."""
    body: list[str] = []
    for line in patch.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        code = line[1:].strip()
        if len(code) < MIN_LINE_CHARS or code.startswith(_NOT_BODY):
            continue
        if code not in body:
            body.append(code)
    return body


def repeated_solution_lines(instruction: str, patch: str) -> list[str]:
    """Solution body lines that also appear, word for word, in the instruction."""
    return [line for line in solution_body_lines(patch) if line in instruction]


def check(seen: Observed) -> CheckResult:
    body = solution_body_lines(seen.patch)
    repeated = [line for line in body if line in seen.instruction]
    leaked = len(repeated) >= LEAKED_LINES_LIMIT or (
        len(repeated) >= 2 and len(repeated) >= LEAKED_SHARE_LIMIT * len(body)
    )
    return CheckResult(
        name=NAME,
        passed=not leaked,
        detail=(
            f"The requirement repeats {len(repeated)} of the solution's "
            f"{len(body)} body lines word for word."
            if leaked
            else "The requirement does not repeat the solution's code."
        ),
        data={"repeated_lines": repeated, "body_lines": len(body)},
    )
