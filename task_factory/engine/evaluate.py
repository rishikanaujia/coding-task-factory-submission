"""One attempt at a task by a model under evaluation (EVA-01 to EVA-03).

The model is a solver (`engine/solver.py`): it is given the requirement and
the repository at the task's starting state, and never the reference patch
or the task's new tests. Its change is then tested with those tests.

Whether the attempt solved the task is decided here from the test results
alone: every new test passes and no reliably passing existing test breaks.
Nothing the model says decides it. This is the same judgement as the
blind-solve check makes, used for a different purpose: there it is evidence
about a task, here it is the measurement of a model.

Fails closed. An answer that cannot be used, a model that does not answer, a
test run that is killed for time, a starting state that cannot be built:
each is an attempt that did not solve the task, with its reason. Nothing is
counted as solved without a test run that says so. Nothing is raised for a
failure of the attempt itself: one model's failure must not end an
evaluation of several.
"""

from __future__ import annotations

import difflib
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError, UnsafePathError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import RepoEnv
from task_factory.engine.paths import write_files
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.solver import solve
from task_factory.engine.stages.validate import starting_state

logger = logging.getLogger(__name__)

SOLVED = "solved"
# Some of the task's new tests did not pass.
TESTS_FAILED = "tests_failed"
# The new tests passed, and a reliably passing existing test no longer does.
BROKE_EXISTING = "broke_existing"
# The model answered, and its answer could not be applied.
UNUSABLE = "unusable_answer"
# The model could not be asked, or gave no answer that fits.
MODEL_ERROR = "model_error"
TIMED_OUT = "timed_out"
# The attempt could not be made at all: nothing about the model was learnt.
COULD_NOT_RUN = "could_not_run"

OUTCOMES = (
    SOLVED,
    TESTS_FAILED,
    BROKE_EXISTING,
    UNUSABLE,
    MODEL_ERROR,
    TIMED_OUT,
    COULD_NOT_RUN,
)

# How the model worked. Recorded with every result, so that results made
# another way later are never mistaken for these.
SOLVER_SINGLE_REQUEST = "single_request"


@dataclass(frozen=True)
class Attempt:
    """What was observed in one attempt."""

    outcome: str
    # One line a person can read, in the engine's own words.
    detail: str = ""
    # How many new tests the task has, and which did not pass.
    new_tests: int = 0
    new_tests_not_passing: list[str] = field(default_factory=list)
    existing_tests_broken: list[str] = field(default_factory=list)
    # What the model changed, and the change itself as a diff. Model output:
    # shown as data, run only in the sandbox.
    files_changed: list[str] = field(default_factory=list)
    patch: str = ""
    # Seconds the whole attempt took.
    seconds: float = 0.0

    @property
    def solved(self) -> bool:
        return self.outcome == SOLVED


def _diff(repo: Path, sources: dict[str, str]) -> str:
    """The solver's change as a unified diff against what was there."""
    parts: list[str] = []
    for path in sorted(sources):
        existing = repo / path
        before = existing.read_text(encoding="utf-8") if existing.is_file() else ""
        parts.extend(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                sources[path].splitlines(keepends=True),
                fromfile=f"a/{path}" if before else "/dev/null",
                tofile=f"b/{path}",
            )
        )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for line in parts
    )


def attempt_task(
    solver: LLMClient,
    instruction: str,
    tests: dict[str, str],
    expected: list[str],
    setup_patch: str,
    env: RepoEnv,
    checkout: Path,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
    time_limit_s: int,
) -> Attempt:
    """Have `solver` attempt the task once, then test its change.

    `expected` is the task's new tests, which pass with the reference patch.
    `tests` are the task's test files; they are written into the solver's
    copy of the repository only after it has answered. `time_limit_s` covers
    the model's requests and the test run together.
    """
    started = time.monotonic()

    def done(outcome: str, detail: str = "", **observed) -> Attempt:
        return Attempt(
            outcome=outcome,
            detail=detail,
            new_tests=len(expected),
            seconds=round(time.monotonic() - started, 2),
            **observed,
        )

    if not expected:
        # Nothing to judge by, so nothing can be called solved.
        return done(COULD_NOT_RUN, "The task records no new tests to judge by.")
    try:
        ready, error = starting_state(checkout, workdir, env.commit, setup_patch)
    except EngineError as exc:
        ready, error = False, str(exc)
    if not ready:
        return done(
            COULD_NOT_RUN,
            "The task's starting state could not be built: "
            + (error.strip().splitlines() or ["unknown"])[0],
        )

    try:
        solved = solve(solver, workdir, instruction, settings.large_file_bytes)
    except UnsafePathError as exc:
        # The model answered, with a path that may not be written.
        return done(UNUSABLE, (str(exc).strip().splitlines() or ["unusable"])[0])
    except EngineError as exc:
        # Everything else `solve` raises is the model not being asked or
        # not answering: no answer that fits, a refused key (which is a
        # `ConfigError`, not an `LLMError`), a provider that is down. Found
        # in the first real evaluation, where a refused key was recorded as
        # an unusable answer.
        return done(MODEL_ERROR, (str(exc).strip().splitlines() or ["no answer"])[0])
    if solved.problems:
        return done(UNUSABLE, "; ".join(solved.problems))

    files_changed = sorted(solved.sources)
    patch = _diff(workdir, solved.sources)
    changed = {"files_changed": files_changed, "patch": patch}
    remaining = time_limit_s - (time.monotonic() - started)
    if remaining <= 0:
        return done(TIMED_OUT, "The model took longer than the time limit.", **changed)

    try:
        write_files(workdir, solved.sources)
        # Only now: the solver has answered, and never saw these.
        write_files(workdir, tests)
        run = runner.run_tests(
            workdir,
            env.image,
            env.test_cmd,
            timeout_s=max(1, min(settings.test_timeout_s, int(remaining))),
        )
    except EngineError as exc:
        return done(
            COULD_NOT_RUN,
            "The tests could not be run: "
            + (str(exc).strip().splitlines() or ["unknown"])[0],
            **changed,
        )
    if run.timed_out:
        return done(TIMED_OUT, "The test run reached the time limit.", **changed)

    passed = run.passed
    failing = sorted(set(expected) - passed)
    broken = sorted(set(env.baseline.stable_passing) - passed)
    observed = {
        **changed,
        "new_tests_not_passing": failing,
        "existing_tests_broken": broken,
    }
    if failing:
        return done(
            TESTS_FAILED,
            f"{len(failing)} of {len(expected)} new tests did not pass.",
            **observed,
        )
    if broken:
        return done(
            BROKE_EXISTING,
            f"{len(broken)} existing "
            f"{'test' if len(broken) == 1 else 'tests'} that passed reliably "
            "no longer pass.",
            **observed,
        )
    return done(SOLVED, f"All {len(expected)} new tests pass.", **observed)
