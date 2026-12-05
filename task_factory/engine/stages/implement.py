"""Stage 4: the task author writes the requirement, the reference change and tests.

The author returns exact edits for existing files and whole contents only for
new ones (docs/TDD.md, section 4.6). This module asks for that answer and turns
it into file contents, refusing anything structurally unusable before a single
test is run (ENG-13). Whether the change is *correct* is not decided here; that
is stage 5, by running tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from task_factory.engine.errors import UnsafePathError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import (
    Edit,
    FileContent,
    Implementation,
    TaskSpec,
    TaskType,
)
from task_factory.engine.paths import is_test_path, normalise
from task_factory.engine.stages.repomap import render_file

SYSTEM = (
    "You are a senior engineer preparing a benchmark task in an existing "
    "repository. You write three things: the requirement as the task-taker will "
    "read it, a reference implementation, and tests that decide whether any "
    "implementation of the requirement is correct. Someone else will solve the "
    "task seeing only the requirement and the repository, so the requirement must "
    "state everything the tests depend on."
)

PROMPT = """\
Task to prepare:
- Title: {title}
- Type: {type}
- Size: {size}
- Area: {area}
- Summary: {summary}

Return four fields.

`instruction`: the requirement, in Markdown. Describe the behaviour, including \
every name, signature, default, error and edge case the tests rely on, so that a \
correct solution written from the instruction alone passes the tests. Say what the \
code must do, not how: include no implementation code.

`edits`: your changes to files that already exist. Each edit replaces one exact \
block of text with another:
- `old_text` must be copied character for character from the file as shown below, \
including indentation and blank lines.
- `old_text` must occur exactly once in that file. Include enough surrounding lines \
to make it unique.
- To insert code, use a nearby block as `old_text` and repeat it in `new_text` with \
your addition.
- Keep each edit small. Never return a whole existing file.
- Edits are applied in order, each to the result of the one before.

`new_files`: source files that do not exist yet, with their complete contents. \
Usually empty.

`test_files`: new pytest files only, at paths that do not exist yet, placed and \
written like the project's existing tests. They must fail against the current code \
and pass with your change. Test the behaviour the instruction describes, not \
details of your particular implementation. They must be deterministic: no network, \
real clock, randomness or reliance on test order.

The repository's existing tests must keep passing, so existing behaviour stays as \
it is unless a caller opts in to the new behaviour. Follow the project's style. \
This project's tests treat warnings as errors where it is configured to.

Files this task is expected to touch:

{target_files}

An existing test file, as an example of the project's test conventions:

{example_test}
{feedback}"""

PROMPT_BUG_FIX = """\
Bug-fix task to prepare:
- Title: {title}
- Size: {size}
- Area: {area}
- Summary: {summary}

The code below is correct. You will plant one defect in it. The task-taker gets \
the repository with your defect and a bug report, and must find and fix it. The \
correct fix is the original code, so do not write a fix.

Return four fields.

`instruction`: a bug report, in Markdown, as a user of the library would write \
it. Say what happens, what should happen instead, and how to see it, in terms of \
the public behaviour. State every expected result the tests rely on. Do not say \
which file, function or line is wrong, and include no implementation code.

`edits`: the defect, as changes to files that already exist. Each edit replaces \
one exact block of text with another:
- `old_text` must be copied character for character from the file as shown below, \
including indentation and blank lines.
- `old_text` must occur exactly once in that file. Include enough surrounding lines \
to make it unique.
- Keep each edit small. Never return a whole existing file.
- Edits are applied in order, each to the result of the one before.

The defect must be:
- A mistake a competent engineer could plausibly make: a wrong boundary, a \
dropped case, a wrong default, an inverted condition, a value not passed on.
- Hidden: every existing test of the project must still pass with it. A defect \
that existing tests catch is rejected, so choose behaviour the existing tests do \
not cover. Do not break imports, syntax or behaviour used everywhere.
- Small and in one place, with no comment or name that points at it.

`new_files`: leave empty.

`test_files`: new pytest files only, at paths that do not exist yet, placed and \
written like the project's existing tests. They must pass against the code as it \
is now and fail with your defect. Test the behaviour the bug report describes. \
They must be deterministic: no network, real clock, randomness or reliance on \
test order. This project's tests treat warnings as errors where it is configured \
to.

Files to plant the defect in:

{target_files}

An existing test file, as an example of the project's test conventions:

{example_test}
{feedback}"""

FEEDBACK = """
Your previous attempt was rejected. Fix the cause and return the complete answer \
again, all four fields.

Rejected because:
{failures}
{log}"""


@dataclass
class PlannedChange:
    """An author's answer turned into file contents, or the reasons it cannot be."""

    # Repository-relative path -> complete new content, for edited and new sources.
    sources: dict[str, str] = field(default_factory=dict)
    # Repository-relative path -> content, for the new test files.
    tests: dict[str, str] = field(default_factory=dict)
    # Why the answer is unusable. Empty means it can go on to validation.
    problems: list[str] = field(default_factory=list)
    # True when `sources` is a planted defect, not a solution (a bug-fix task).
    bug_fix: bool = False


def plan_change(
    impl: Implementation, repo: Path, bug_fix: bool = False
) -> PlannedChange:
    """Apply an answer's edits in memory and check it is structurally usable.

    Rejections (ENG-13) are collected, not raised, so all of them can be fed
    back to the author at once. Matching is exact; there is no fuzzy matching
    (ENG-14): a model that misremembers a line must be told, not accommodated.
    """
    plan = PlannedChange(bug_fix=bug_fix)
    problems = plan.problems
    if bug_fix and impl.new_files:
        problems.append(
            "new_files must be empty for a bug-fix task: the defect goes in "
            "existing code, as edits"
        )

    if not impl.instruction.strip():
        problems.append("the instruction is empty")
    plan.sources, source_problems = apply_edits(impl.edits, impl.new_files, repo)
    problems += source_problems
    if not impl.test_files:
        problems.append("no test files were added")

    for test in impl.test_files:
        label = f"test file {test.path}"
        try:
            path = normalise(test.path)
        except UnsafePathError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if not is_test_path(path):
            problems.append(f"{label}: is not named or placed like a test file")
        elif (repo / path).exists():
            problems.append(f"{label}: already exists; tests must go in new files")
        elif path in plan.tests:
            problems.append(f"{label}: listed twice")
        else:
            plan.tests[path] = test.content

    return plan


def apply_edits(
    edits: list[Edit], new_files: list[FileContent], repo: Path
) -> tuple[dict[str, str], list[str]]:
    """Apply edits and new files in memory, for the author or the solver.

    Returns (repository-relative path -> complete new content, problems). Test
    files are refused here for both: the author's tests go in new files given
    separately, and the solver may not touch tests at all.
    """
    sources: dict[str, str] = {}
    problems: list[str] = []
    if not edits and not new_files:
        problems.append("no source change: there are no edits and no new files")

    for number, edit in enumerate(edits, start=1):
        label = f"edit {number} ({edit.path})"
        try:
            path = normalise(edit.path)
        except UnsafePathError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if is_test_path(path):
            problems.append(
                f"{label}: this is a test file; existing tests must not be changed"
            )
            continue
        if path not in sources:
            target = repo / path
            if not target.is_file():
                problems.append(
                    f"{label}: the file does not exist; use new_files to create it"
                )
                continue
            sources[path] = target.read_text(encoding="utf-8", errors="replace")
        current = sources[path]

        if not edit.old_text:
            problems.append(f"{label}: old_text is empty")
        elif edit.old_text == edit.new_text:
            problems.append(f"{label}: old_text and new_text are identical")
        else:
            found = current.count(edit.old_text)
            if found == 0:
                problems.append(
                    f"{label}: old_text was not found in the file. It must be copied "
                    "exactly, including indentation"
                )
            elif found > 1:
                problems.append(
                    f"{label}: old_text occurs {found} times in the file; include "
                    "more surrounding lines so it is unique"
                )
            else:
                sources[path] = current.replace(edit.old_text, edit.new_text)

    for new in new_files:
        label = f"new file {new.path}"
        try:
            path = normalise(new.path)
        except UnsafePathError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if is_test_path(path):
            problems.append(f"{label}: this is a test file; put it under test_files")
        elif (repo / path).exists() or path in sources:
            problems.append(f"{label}: already exists; change it with an edit")
        else:
            sources[path] = new.content

    return sources, problems


def pick_example_test(
    repo: Path, spec: TaskSpec, test_files: list[str], limit: int
) -> str:
    """An existing test file to show the author the project's conventions.

    Prefers one whose name matches a target file, and one small enough to show
    whole: the point is style, not coverage.
    """
    candidates = [p for p in test_files if Path(p).name != "conftest.py"]
    if not candidates:
        return "(the repository has no tests to copy conventions from)"

    def size(path: str) -> int:
        return (repo / path).stat().st_size

    fits = [p for p in candidates if size(p) <= limit] or candidates
    stems = {Path(p).stem for p in spec.target_files}
    related = [p for p in fits if any(stem and stem in Path(p).stem for stem in stems)]
    chosen = min(related or fits, key=size)
    return render_file(repo, chosen, [], limit)


def build_prompt(
    repo: Path,
    spec: TaskSpec,
    test_files: list[str],
    large_file_bytes: int,
    failures: list[str] | None = None,
    log_tail: str = "",
) -> str:
    """The author's prompt, with repair feedback when a previous attempt failed."""
    feedback = ""
    if failures:
        log = (
            f"\nEnd of the test output from that attempt:\n{log_tail}\n"
            if log_tail
            else ""
        )
        feedback = FEEDBACK.format(
            failures="\n".join(f"- {f}" for f in failures), log=log
        )
    targets = "\n\n".join(
        render_file(repo, normalise(p), spec.target_definitions, large_file_bytes)
        for p in spec.target_files
    )
    if spec.type is TaskType.BUG_FIX:
        return PROMPT_BUG_FIX.format(
            title=spec.title,
            size=spec.size.value,
            area=spec.area,
            summary=spec.summary,
            target_files=targets,
            example_test=pick_example_test(repo, spec, test_files, large_file_bytes),
            feedback=feedback,
        )
    return PROMPT.format(
        title=spec.title,
        type=spec.type.value,
        size=spec.size.value,
        area=spec.area,
        summary=spec.summary,
        target_files=targets,
        example_test=pick_example_test(repo, spec, test_files, large_file_bytes),
        feedback=feedback,
    )


def implement_task(
    llm: LLMClient,
    repo: Path,
    spec: TaskSpec,
    test_files: list[str],
    large_file_bytes: int,
    failures: list[str] | None = None,
    log_tail: str = "",
) -> Implementation:
    """Ask the task author for one attempt. Raises `LLMError` if none comes back."""
    prompt = build_prompt(repo, spec, test_files, large_file_bytes, failures, log_tail)
    return llm.generate(SYSTEM, prompt, Implementation)
