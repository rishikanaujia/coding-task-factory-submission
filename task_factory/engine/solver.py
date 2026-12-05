"""The solver: produce a change from a requirement and a repository alone.

It is given the requirement as a task-taker would read it and the repository at
the base commit. It never sees the reference patch or the task's new tests.
It serves the blind-solve check now (ENG-27), and later evaluations, where each
evaluated model is a solver.

This first version makes two requests and cannot run code (docs/TDD.md, section
4.8):

1. Shown the requirement and the repository map, it names the files it needs.
2. Shown those files, it returns edits and new files, in the same format as the
   task author's.

The file paths it names are model output and are treated as data: normalised,
limited in number, and ignored unless they are tracked files in the repository.
The solver may not add or change tests; a solution that does is unusable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from task_factory.engine import gitutil
from task_factory.engine.errors import UnsafePathError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import FileRequest, Solution
from task_factory.engine.paths import normalise
from task_factory.engine.stages.implement import apply_edits
from task_factory.engine.stages.repomap import build_repo_map, render_file

logger = logging.getLogger(__name__)

# Files the solver may read. Enough for a change that touches a few modules and
# their callers, while keeping the second request a predictable size.
MAX_FILES = 8

SYSTEM = (
    "You are a software engineer working in an existing repository. You are "
    "given a requirement and implement it exactly as written, following the "
    "project's existing style. You cannot run code."
)

PROMPT_FILES = """\
Implement this requirement in the repository mapped below.

Requirement:

{requirement}

First, say what you need to read. Return:
- `paths`: up to {max_files} existing files from the map that you need to see \
in order to make the change.
- `definitions`: the functions and classes in those files you expect to change. \
A large file is shown as an outline plus only these definitions.

{repo_map}
"""

PROMPT_SOLVE = """\
Implement this requirement.

Requirement:

{requirement}

Return two fields.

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

Do not add or change tests. The project's existing tests must keep passing.

The files you asked for:

{files}
"""


@dataclass
class SolvedChange:
    """A solver's answer turned into file contents, or the reasons it cannot be."""

    # Repository-relative path -> complete new content.
    sources: dict[str, str] = field(default_factory=dict)
    # Why the answer is unusable. Empty means it can be tested.
    problems: list[str] = field(default_factory=list)
    # The files the solver was shown.
    files_read: list[str] = field(default_factory=list)


def readable_files(request: FileRequest, repo: Path) -> list[str]:
    """The requested paths that are tracked files in the repository, in the
    order asked, without repeats, up to `MAX_FILES`.

    Anything else (unsafe, missing, or beyond the limit) is dropped: a wrong
    path is the solver's loss, not an error.
    """
    tracked = set(gitutil.tracked_files(repo))
    chosen: list[str] = []
    for raw in request.paths:
        try:
            path = normalise(raw)
        except UnsafePathError:
            continue
        if path in tracked and path not in chosen:
            chosen.append(path)
    return chosen[:MAX_FILES]


def solve(
    llm: LLMClient, repo: Path, requirement: str, large_file_bytes: int
) -> SolvedChange:
    """Ask the solver to implement `requirement` in `repo`.

    `repo` must be a checkout of the base commit without the task's new tests:
    whatever is in it, the solver can ask to read. Raises `LLMError` if the
    model gives no usable answer to either request.
    """
    request = llm.generate(
        SYSTEM,
        PROMPT_FILES.format(
            requirement=requirement,
            max_files=MAX_FILES,
            repo_map=build_repo_map(repo),
        ),
        FileRequest,
    )
    files = readable_files(request, repo)
    if not files:
        return SolvedChange(
            problems=["the solver asked for no file that exists in the repository"]
        )
    shown = "\n\n".join(
        render_file(repo, path, request.definitions, large_file_bytes) for path in files
    )
    solution = llm.generate(
        SYSTEM, PROMPT_SOLVE.format(requirement=requirement, files=shown), Solution
    )
    sources, problems = apply_edits(solution.edits, solution.new_files, repo)
    return SolvedChange(sources=sources, problems=problems, files_read=files)
