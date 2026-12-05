"""Soft check: every part of the reference patch is needed to pass the tests.

Evidence that the tests cover the whole change (ENG-28). The reference patch
is split into its hunks; with any one hunk left out, at least one new test
should fail. A hunk that can be left out with every test still passing is a
part of the change the tests do not check, so a solution missing it would be
scored correct.

A hunk that cannot change what the code does is set aside, not counted: in a
Python file, one that only touches comments, docstrings or `@overload` typing
stubs. No test could detect it, and on the first real runs such hunks were the
only ones flagged (a documented parameter is at least two hunks, one of them
the docstring). They are listed in the result so the reader can see what was
not tested and why.

This check is advisory and never rejects a task. A hunk can still be
legitimately untested, for example a type annotation on a real function.

This module splits patches and judges results. Applying the reduced patches
and running the tests happen in `stages/validate.py`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from task_factory.engine.models import CheckResult

NAME = "partial_patch"

# Hunks tested per task. Each costs a clone and a run of the new tests; a patch
# with more testable hunks than this has the first ones tested and says so.
# Hunks set aside as unable to change behaviour do not count towards it.
MAX_HUNKS = 8


@dataclass(frozen=True)
class Hunk:
    """One removable part of a patch."""

    path: str
    # The hunk's `@@ ... @@` line, or a note for a file with no text hunks.
    header: str
    # The whole patch with this part left out.
    patch_without: str
    # This part itself, as the patch has it: shown to the author when it is
    # not tested (ENG-58).
    text: str = ""


@dataclass(frozen=True)
class HunkResult:
    hunk: Hunk
    # False when the reduced patch would not apply, so nothing could be tested.
    applied: bool
    # New tests that did not pass with this hunk left out.
    failing: tuple[str, ...]
    # True when leaving the hunk out cannot change behaviour, so no tests were
    # run for it.
    inert: bool = False


def _behaviour(source: str) -> str | None:
    """A form of a Python file that is equal for two versions exactly when
    they differ only in comments, docstrings and `@overload` stubs. None if
    the file does not parse.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None

    def is_overload(node: ast.AST) -> bool:
        for decorator in getattr(node, "decorator_list", []):
            name = decorator.attr if isinstance(decorator, ast.Attribute) else None
            name = decorator.id if isinstance(decorator, ast.Name) else name
            if name == "overload":
                return True
        return False

    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        body[:] = [child for child in body if not is_overload(child)]
        documented = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        if (
            isinstance(node, documented)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            del body[0]
    return ast.dump(tree)


def cannot_change_behaviour(path: str, with_hunk: str, without_hunk: str) -> bool:
    """Whether a hunk in `path` only touches comments, docstrings or overloads.

    Fails closed: anything that is not a Python file, or does not parse, is
    treated as able to change behaviour, so it is tested.
    """
    if not path.endswith(".py"):
        return False
    a, b = _behaviour(with_hunk), _behaviour(without_hunk)
    return a is not None and a == b


def _path_of(header_lines: list[str]) -> str:
    lines = [line.rstrip("\r\n") for line in header_lines]
    for line in lines:
        if line.startswith("+++ b/"):
            return line[len("+++ b/") :]
    for line in lines:
        if line.startswith("--- a/"):
            return line[len("--- a/") :]
    first = lines[0] if lines else ""
    return first.rsplit(" b/", 1)[-1] if " b/" in first else first


def split_hunks(patch: str) -> list[Hunk]:
    """Each part of `patch` that can be left out on its own.

    A file's text hunks are separate parts. A file with no text hunks (a
    binary file, a mode change) is one part. Leaving out a file's only hunk
    leaves out the file's whole section, so a new file is not created empty.
    """
    # Split into per-file sections, each a header and a list of hunks.
    sections: list[tuple[list[str], list[list[str]]]] = []
    for line in patch.splitlines(keepends=True):
        if line.startswith("diff --git "):
            sections.append(([line], []))
        elif not sections:
            continue  # Text before the first file section is not part of any.
        elif line.startswith("@@"):
            sections[-1][1].append([line])
        elif sections[-1][1]:
            sections[-1][1][-1].append(line)
        else:
            sections[-1][0].append(line)

    def render(skip_section: int, skip_hunk: int | None) -> str:
        out: list[str] = []
        for s, (header, hunks) in enumerate(sections):
            kept = [
                h
                for i, h in enumerate(hunks)
                if not (s == skip_section and i == skip_hunk)
            ]
            if s == skip_section and (skip_hunk is None or not kept):
                continue
            out += header
            for hunk in kept:
                out += hunk
        return "".join(out)

    parts: list[Hunk] = []
    for s, (header, hunks) in enumerate(sections):
        path = _path_of(header)
        if not hunks:
            parts.append(Hunk(path, "(whole file)", render(s, None), "".join(header)))
        for i, hunk in enumerate(hunks):
            parts.append(
                Hunk(path, hunk[0].strip(), render(s, i), "".join(header + hunk))
            )
    return parts


def check(total_hunks: int, results: list[HunkResult]) -> CheckResult:
    """Judge what happened with each hunk left out.

    Passes only if every hunk that was tested made at least one new test fail,
    and at least one hunk was tested or every hunk was set aside as unable to
    change behaviour. A patch with a single hunk is not tested here: leaving
    it out gives the original code, which `new_tests_fail_without_patch`
    already covers, and the result says so.
    """
    if total_hunks <= 1:
        return CheckResult(
            name=NAME,
            passed=True,
            hard=False,
            detail=(
                "The patch has a single hunk, so there is no part to leave out; "
                "new_tests_fail_without_patch already covers the whole of it."
            ),
            data={"hunks": total_hunks, "tested": 0},
        )
    inert = [r for r in results if r.inert]
    tested = [r for r in results if r.applied and not r.inert]
    unneeded = [r for r in tested if not r.failing]
    untestable = [r for r in results if not r.applied and not r.inert]

    def name(result: HunkResult) -> str:
        return f"{result.hunk.path} {result.hunk.header}"

    data = {
        "hunks": total_hunks,
        "tested": len(tested),
        "not_needed_by_any_test": [name(r) for r in unneeded],
        "could_not_be_left_out_alone": [name(r) for r in untestable],
        "documentation_or_typing_only": [name(r) for r in inert],
        "not_examined": total_hunks - len(results),
    }
    aside = (
        f" {len(inert)} more only touch comments, docstrings or typing stubs "
        "and were not tested."
        if inert
        else ""
    )
    if len(results) < total_hunks:
        aside += f" {total_hunks - len(results)} were not examined."
    if not tested and inert and not untestable and len(results) == total_hunks:
        passed = True
        detail = (
            f"All {len(inert)} hunks only touch comments, docstrings or typing "
            "stubs, so there was nothing a test could detect."
        )
    elif not tested:
        passed = False
        detail = "No hunk of the patch could be left out on its own to test it." + aside
    elif unneeded:
        passed = False
        detail = (
            f"{len(unneeded)} of {len(tested)} hunks tested can be left out with "
            f"every new test still passing: {'; '.join(name(r) for r in unneeded)}. "
            "The tests do not check that part of the change." + aside
        )
    else:
        passed = True
        detail = (
            f"Leaving out any one of the {len(tested)} hunks tested makes at "
            "least one new test fail." + aside
        )
    return CheckResult(name=NAME, passed=passed, hard=False, detail=detail, data=data)
