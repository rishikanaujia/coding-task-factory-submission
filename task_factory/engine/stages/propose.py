"""Stage 3: the task designer proposes tasks; plain code decides which are kept.

The model's proposals are data. Each is checked against the repository
(ENG-10), and proposals whose wording overlaps one already kept are dropped as
duplicates (ENG-11). Everything dropped is counted and named, never hidden.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from pathlib import Path, PurePosixPath

from task_factory.engine.errors import UnsafePathError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import TaskSize, TaskSpec, TaskSpecList, TaskType
from task_factory.engine.paths import is_test_path, normalise

# Words too common in task descriptions to say anything about whether two
# tasks are the same.
STOPWORDS = frozenset(
    "a an and are as at be by for from in into is it its of on or that the this "
    "to when with add adds added support supports new allow allows option let "
    "lets make makes so can".split()
)

SYSTEM = (
    "You design software development tasks for a benchmark that measures how "
    "well engineers and coding agents work in a real codebase. A good task is "
    "something a maintainer of this project could plausibly ask for, has one "
    "clear correct behaviour, and can be verified entirely by automated tests."
)

PROMPT = """\
Below is a map of a repository. Propose {count} distinct tasks for it.

What makes the set useful is variety. Spread the tasks across different parts of \
the codebase, across the three types below, and across sizes. Two tasks that differ \
only in a constant, a label or a name are the same task, and only one will be kept.

Types:
- feature: a new capability.
- behaviour_change: an existing capability gains an option, or handles cases it \
currently rejects or ignores.
- bug_fix: a defect will be planted in existing, working behaviour, and the task \
is to find and fix it. Name a specific behaviour of one function or method in \
which a plausible mistake could hide: an edge case, a boundary, a default, an \
interaction between two options. Prefer behaviour that looks lightly tested. \
Describe the correct behaviour in the summary; the defect is written later.

Constraints, because of how tasks are validated:
- The repository's existing tests must still pass after the change. So every \
feature and behaviour_change must be additive: new functions, new parameters whose \
defaults keep today's behaviour, new cases that currently raise or are unhandled.
- The behaviour must be checkable by deterministic unit tests: no network, no real \
clock, no randomness, no external services.
- For a feature or behaviour_change, the capability must not exist already. The \
map shows the parameters of every function and constructor: do not propose adding \
an option that is already there, or one that an existing option already provides \
under another name.
- `target_files` must be existing source files from the map, never test files.
- `target_definitions` names the functions and classes in those files that the \
change will touch, written as `function_name`, `ClassName` or `ClassName.method`.
- Do not propose security-related tasks.
{limits}
{repo_map}
"""

LIMITS = """\
- Propose only tasks of {what}. Anything else will be dropped.
"""


def _words(spec: TaskSpec) -> frozenset[str]:
    text = f"{spec.title} {spec.summary}".lower()
    return frozenset(w for w in re.findall(r"[a-z0-9_]+", text) if w not in STOPWORDS)


def similarity(a: TaskSpec, b: TaskSpec) -> float:
    """Word overlap between two specifications: 0 (nothing shared) to 1 (the same).

    The share of distinct meaningful words, in title and summary together, that
    appear in both. Crude, but it needs no model and gives the same answer
    every time, which is what a duplicate rule must do.
    """
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def invalid_reason(spec: TaskSpec, repo: Path) -> str | None:
    """Why a proposal cannot be used, or None if it can (ENG-10)."""
    if not spec.target_files:
        return "no target files"
    for path in spec.target_files:
        try:
            clean = normalise(path)
        except UnsafePathError as exc:
            return str(exc)
        if is_test_path(clean):
            return f"target file is a test file: {path}"
        if not (repo / clean).is_file():
            return f"target file does not exist: {path}"
    return None


def area_of(target_files: list[str]) -> str:
    """The part of the codebase a task is in, worked out from its target files.

    One file: that file. Several: the folder they share. The designer's own
    `area` is not used: it named the module in some runs and the whole package
    in others, which made the report's spread by area say nothing (every task
    in one run had the same area). Deriving it gives one rule for every task.
    """
    if len(target_files) == 1:
        return target_files[0]
    folders = [PurePosixPath(path).parent.parts for path in target_files]
    shared: list[str] = []
    for parts in zip(*folders, strict=False):
        if len(set(parts)) != 1:
            break
        shared.append(parts[0])
    return "/".join(shared) or "."


def not_asked_for(
    spec: TaskSpec,
    types: Collection[TaskType] | None,
    sizes: Collection[TaskSize] | None,
) -> str | None:
    """Why a proposal is outside what the run asked for, or None if it is not.

    The designer is told the allowed types and sizes, and this decides: a
    model that ignores the instruction does not get its proposal through.
    None or empty means "any".
    """
    if types and spec.type not in types:
        return f"type {spec.type.value} was not asked for"
    if sizes and spec.size not in sizes:
        return f"size {spec.size.value} was not asked for"
    return None


def select_specs(
    candidates: list[TaskSpec],
    repo: Path,
    count: int,
    threshold: float,
    types: Collection[TaskType] | None = None,
    sizes: Collection[TaskSize] | None = None,
) -> tuple[list[TaskSpec], list[str], list[str]]:
    """Choose up to `count` usable, distinct proposals, in the order proposed.

    Returns (kept, dropped as duplicates, dropped as invalid). The dropped lists
    hold titles, with the reason for the invalid ones. A proposal of a type or
    size that was not asked for is invalid.
    """
    kept: list[TaskSpec] = []
    duplicates: list[str] = []
    invalid: list[str] = []
    for spec in candidates:
        reason = invalid_reason(spec, repo) or not_asked_for(spec, types, sizes)
        if reason:
            invalid.append(f"{spec.title} ({reason})")
        elif any(similarity(spec, other) >= threshold for other in kept):
            duplicates.append(spec.title)
        elif len(kept) < count:
            files = [normalise(path) for path in spec.target_files]
            kept.append(
                spec.model_copy(update={"target_files": files, "area": area_of(files)})
            )
    return kept, duplicates, invalid


def limits_text(
    types: Collection[TaskType] | None, sizes: Collection[TaskSize] | None
) -> str:
    """The line of the prompt that names the allowed types and sizes, in a
    fixed order; empty when there is no limit.
    """
    parts = []
    if types:
        chosen = [t.value for t in TaskType if t in types]
        parts.append("these types: " + ", ".join(chosen))
    if sizes:
        chosen = [s.value for s in TaskSize if s in sizes]
        parts.append("these sizes: " + ", ".join(chosen))
    return LIMITS.format(what=" and ".join(parts)) if parts else ""


def propose_tasks(
    llm: LLMClient,
    repo_map: str,
    count: int,
    types: Collection[TaskType] | None = None,
    sizes: Collection[TaskSize] | None = None,
) -> list[TaskSpec]:
    """Ask the task designer for proposals.

    More are requested than needed, because some will be dropped as invalid or
    duplicate and asking again would cost a second request. `types` and `sizes`
    limit what is asked for; `select_specs` enforces the same limits.
    """
    asked = count + max(2, count // 2)
    prompt = PROMPT.format(
        count=asked, repo_map=repo_map, limits=limits_text(types, sizes)
    )
    return llm.generate(SYSTEM, prompt, TaskSpecList).tasks
