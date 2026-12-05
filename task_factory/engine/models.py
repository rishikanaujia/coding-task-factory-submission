"""Data passed between pipeline stages and written into task packages.

Two kinds of model live here:

- Answers a model returns (`TaskSpec`, `Implementation` and their parts). They
  inherit from `StrictLLMOutputModel`, because model output is data to be
  checked, never trusted.
- Records the engine itself produces (`TestRun`, `Baseline`, `CheckResult`).

What is written to disk (packages, the run report) is built from these records
in `stages/package.py` and `report.py`.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any, get_origin

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictLLMOutputModel(BaseModel):
    """Base for every schema a model's answer is validated against.

    Unknown fields are an error (`extra="forbid"`): an invented field should fail
    loudly, not be dropped in silence. Two known quirks of model output are
    repaired before validating, because the real data is fine and failing would
    waste a retry:

    - Keys beginning with `$` are stripped. Some models leak tool-calling
      metadata into the arguments (a stray `$FUNCTION_NAME`, for example).
    - A list field given as a string holding a JSON list is parsed. Some models
      return nested lists as text. Seen on the first real run: the small model
      did this on most answers, doubling the number of requests. Only fields
      declared as lists are touched, so a string field whose content happens to
      start with `[` (a TOML file, say) is left exactly as it is.
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _repair_known_output_quirks(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        cleaned = {k: v for k, v in data.items() if not str(k).startswith("$")}
        for name, value in cleaned.items():
            field = cls.model_fields.get(name)
            if (
                field is not None
                and isinstance(value, str)
                and get_origin(field.annotation) is list
            ):
                try:
                    parsed = json.loads(value)
                except ValueError:
                    continue  # Leave it; validation reports it as not a list.
                if isinstance(parsed, list):
                    cleaned[name] = parsed
        return cleaned


class TaskType(StrEnum):
    FEATURE = "feature"
    BEHAVIOUR_CHANGE = "behaviour_change"
    BUG_FIX = "bug_fix"


class TaskSize(StrEnum):
    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


# --- What a model returns ----------------------------------------------------


class TaskSpec(StrictLLMOutputModel):
    """One proposed task, before any code is written (the task designer's output)."""

    title: str = Field(description="Short imperative title")
    type: TaskType
    size: TaskSize = Field(
        description="small: one function. medium: one file. large: several files"
    )
    area: str = Field(
        description="Repository-relative path of the module or package the task is in"
    )
    summary: str = Field(
        description="Two or three sentences on the behaviour to add or change"
    )
    target_files: list[str] = Field(
        description="Existing repository-relative source files the change will touch"
    )
    target_definitions: list[str] = Field(
        default_factory=list,
        description=(
            "Functions and classes in the target files expected to change. Used to "
            "decide what the task author is shown of a file too large to show whole"
        ),
    )


class TaskSpecList(StrictLLMOutputModel):
    tasks: list[TaskSpec]


class FileContent(StrictLLMOutputModel):
    path: str = Field(description="Repository-relative path")
    content: str = Field(description="Complete contents of the file")


class Edit(StrictLLMOutputModel):
    """A change to an existing file: replace one exact block with another.

    `old_text` must occur exactly once in the file as it stands after earlier
    edits. Matching is exact; there is no fuzzy matching. See docs/TDD.md, 4.6.
    """

    path: str = Field(description="Repository-relative path of an existing file")
    old_text: str = Field(description="An exact block currently in the file")
    new_text: str = Field(description="What replaces it")


class Implementation(StrictLLMOutputModel):
    """A candidate task: the requirement, the reference change and its tests."""

    # Field order is the order a model writes them in. Tests come before the
    # change because a weak model tends to stop after the first long list; the
    # two fields after it have defaults, so what gets lost is reported as "no
    # source change" and repaired, not as a malformed answer.
    instruction: str = Field(
        description="The requirement, in Markdown, without solution code"
    )
    test_files: list[FileContent] = Field(description="New test files only")
    edits: list[Edit] = Field(
        default_factory=list, description="Changes to existing source files"
    )
    new_files: list[FileContent] = Field(
        default_factory=list, description="Source files that do not exist yet"
    )


class FileRequest(StrictLLMOutputModel):
    """The files the solver asks to read before it writes anything."""

    paths: list[str] = Field(description="Repository-relative paths of existing files")
    definitions: list[str] = Field(
        default_factory=list,
        description=(
            "Functions and classes in those files you expect to change, written "
            "as `function_name`, `ClassName` or `ClassName.method`. Used to "
            "decide what is shown of a file too large to show whole"
        ),
    )


class Solution(StrictLLMOutputModel):
    """A solver's change: the same edit format as the author's, without a
    requirement or tests (docs/TDD.md, sections 4.6 and 4.8).
    """

    edits: list[Edit] = Field(
        default_factory=list, description="Changes to existing source files"
    )
    new_files: list[FileContent] = Field(
        default_factory=list, description="Source files that do not exist yet"
    )


# --- What the engine records -------------------------------------------------


class TestRun(BaseModel):
    """The result of one test command."""

    # The name starts with "Test", so pytest would otherwise try to collect it.
    __test__ = False

    command: str
    # None when the run was killed for exceeding its time limit.
    exit_code: int | None
    timed_out: bool = False
    duration_s: float
    # test id -> "passed" | "failed" | "error" | "skipped"
    outcomes: dict[str, str] = Field(default_factory=dict)
    # test id -> the file the test lives in, where the report says
    files: dict[str, str] = Field(default_factory=dict)
    # The end of the command's output, kept for failure reports and repair feedback.
    output_tail: str = ""

    @property
    def passed(self) -> set[str]:
        return {test for test, outcome in self.outcomes.items() if outcome == "passed"}

    def summary(self) -> dict[str, int]:
        """Count of tests per outcome."""
        counts: dict[str, int] = {}
        for outcome in self.outcomes.values():
            counts[outcome] = counts.get(outcome, 0) + 1
        return counts


class Baseline(BaseModel):
    """What the untouched repository's own tests do, over several runs.

    Only `stable_passing` is used to judge a task. The other two groups are
    recorded so they can be shown, and are otherwise ignored.
    """

    runs: int
    command: str
    stable_passing: list[str]
    # Never passed at the base commit.
    failing: list[str]
    # Outcome differed between runs.
    flaky: list[str]


class RepoEnv(BaseModel):
    """A repository pinned to a commit, with the environment its tests run in.

    Everything a later stage, or a person reproducing a task, needs in order to
    run the same tests the same way.
    """

    name: str
    # What the user gave: a local path or an address.
    source: str
    # Where the code can be fetched from by someone else: the address itself,
    # or for a local path the address it was cloned from. Empty if unknown.
    # Never holds credentials.
    origin: str = ""
    commit: str
    runner: str
    # Identifies the built environment: an image tag for the container runner.
    image: str
    python_version: str
    install_cmd: str
    test_cmd: str
    baseline: Baseline


class CheckResult(BaseModel):
    """The outcome of one validation check. Evidence is a list of these, unchanged."""

    name: str
    passed: bool
    # A failed hard check rejects the task. A soft check only informs.
    hard: bool = True
    # One sentence a person can read without the data.
    detail: str
    data: dict[str, Any] = Field(default_factory=dict)


class ValidationResult(BaseModel):
    """Everything stage 5 observed about one candidate task."""

    checks: list[CheckResult]
    # The reference patch, exactly as it was applied to build the after state.
    patch: str = ""
    # For a bug-fix task: the patch that plants the defect, exactly as it was
    # applied to the base commit to build the starting state. Empty otherwise.
    setup_patch: str = ""
    # New tests that fail on the original code and pass with the patch.
    fail_to_pass: list[str] = Field(default_factory=list)
    # New tests that pass either way.
    pass_to_pass: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    # The end of the most relevant test output, for repair feedback.
    log_tail: str = ""

    @property
    def accepted(self) -> bool:
        """True only if every hard check passed. Soft checks never decide."""
        return bool(self.checks) and all(c.passed for c in self.checks if c.hard)

    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.hard and not c.passed]


class TaskOutcome(BaseModel):
    """What became of one proposed task: accepted, or rejected and why."""

    spec: TaskSpec
    # Unique within the run; the name of the package folder if accepted.
    task_id: str = ""
    accepted: bool
    attempts: int
    # The failed checks (or structural problems) of each rejected attempt, in order.
    attempt_failures: list[list[str]] = Field(default_factory=list)
    # Why the task was finally rejected. Empty when accepted.
    reason: str = ""
    # True if building was stopped at the caller's request before the task was
    # accepted or rejected. Such a task has no result: it was not decided.
    stopped: bool = False
    # Set for an accepted task: what stage 6 will package.
    implementation: Implementation | None = None
    validation: ValidationResult | None = None
    files_changed: int = 0
    lines_changed: int = 0
    # Highest wording similarity to another task in the same run, 0 to 1.
    max_similarity: float = 0.0
    # Authoring, validation and repairs together.
    duration_s: float = 0.0
    # Where the package was written, relative to the run folder. Empty if the
    # task was rejected or the run writes nothing to disk.
    package: str = ""


class RunResult(BaseModel):
    """The outcome of one run of the pipeline."""

    env: RepoEnv
    run_id: str = ""
    # UTC, ISO 8601.
    started_at: str = ""
    duration_s: float = 0.0
    # Tasks asked for.
    requested: int = 0
    # The types and sizes the run was limited to (ENG-53); empty means any.
    types: list[TaskType] = Field(default_factory=list)
    sizes: list[TaskSize] = Field(default_factory=list)
    proposed: int
    dropped_as_duplicate: list[str] = Field(default_factory=list)
    dropped_as_invalid: list[str] = Field(default_factory=list)
    outcomes: list[TaskOutcome] = Field(default_factory=list)
