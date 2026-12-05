"""The pipeline: a repository in, task packages and a report out.

`build_task` takes one proposal through authoring and validation, with the
repair loop. `run` does stages 1 to 3 once, calls `build_task` for each kept
proposal, writes a package for each accepted task as soon as it is accepted,
and writes the run report at the end. A worker can call either: the platform
will build tasks one at a time, the command line runs the whole thing.

This is orchestration, and deliberately plain code. The order of stages never
changes, so nothing here asks a model what to do next.
"""

from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from task_factory.engine.checks.partial_patch import split_hunks
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import LLMError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import (
    CheckResult,
    Implementation,
    RepoEnv,
    RunResult,
    TaskOutcome,
    TaskSize,
    TaskSpec,
    TaskType,
    ValidationResult,
)
from task_factory.engine.report import write_report
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.stages.implement import implement_task, plan_change
from task_factory.engine.stages.package import (
    TASKS_DIR,
    PackagedTask,
    task_id,
    write_package,
)
from task_factory.engine.stages.propose import propose_tasks, select_specs, similarity
from task_factory.engine.stages.repomap import build_repo_map, source_files
from task_factory.engine.stages.validate import (
    patch_stats,
    run_blind_solve,
    run_partial_patch,
    validate_candidate,
    validate_patch,
)

logger = logging.getLogger(__name__)

# Where `prepare_environment` puts the checkout, under the work root.
CHECKOUT_DIR = "base"


def build_task(
    spec: TaskSpec,
    env: RepoEnv,
    checkout: Path,
    author: LLMClient,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
    test_files: list[str],
    solver: LLMClient | None = None,
    on_attempt: Callable[[int, list[str]], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> TaskOutcome:
    """Author and validate one task, repairing after a failure (ENG-26).

    Each attempt is one request to the author. An answer that is structurally
    unusable, or that fails a hard check, goes back with the reasons, up to
    `settings.max_repairs` extra attempts. A model failure ends the task at
    once: retrying is the client's job, and it has already tried.

    Once a task has passed every hard check, the soft checks that are switched
    on are run and their results added to its evidence. They run after the
    decision and cannot change it. Blind solve also needs `solver`.

    Two hooks for a caller that shows progress, neither of which can change a
    result. `on_attempt(number, failures)` is called when an attempt ends,
    with what was wrong with it (empty if it was accepted). `should_stop()` is
    asked before each attempt; if it says yes, building ends there and the
    outcome is marked `stopped`: neither accepted nor rejected.
    """

    def attempt_done(number: int, problems: list[str]) -> None:
        if on_attempt is not None:
            on_attempt(number, problems)

    outcome = TaskOutcome(spec=spec, accepted=False, attempts=0)
    started = time.monotonic()
    failures: list[str] | None = None
    log_tail = ""

    for attempt in range(1, settings.max_repairs + 2):
        if should_stop is not None and should_stop():
            outcome.stopped = True
            outcome.reason = "stopped before it was decided"
            break
        outcome.attempts = attempt
        try:
            impl = implement_task(
                author,
                checkout,
                spec,
                test_files,
                settings.large_file_bytes,
                failures,
                log_tail,
            )
        except LLMError as exc:
            outcome.reason = f"model error: {exc}"
            logger.warning("%s: attempt %d: %s", spec.title, attempt, outcome.reason)
            attempt_done(attempt, [outcome.reason])
            break

        plan = plan_change(impl, checkout, spec.type is TaskType.BUG_FIX)
        if plan.problems:
            failures, log_tail = plan.problems, ""
            outcome.attempt_failures.append(plan.problems)
            logger.info(
                "%s: attempt %d rejected before running: %s",
                spec.title,
                attempt,
                "; ".join(plan.problems),
            )
            attempt_done(attempt, plan.problems)
            continue

        validation = validate_candidate(
            impl.instruction, plan, env, checkout, runner, settings, workdir
        )
        outcome.validation = validation
        outcome.files_changed, outcome.lines_changed = patch_stats(validation.patch)
        if validation.accepted:
            outcome.accepted = True
            outcome.implementation = impl
            logger.info(
                "%s: accepted on attempt %d (%d fail-to-pass tests)",
                spec.title,
                attempt,
                len(validation.fail_to_pass),
            )
            attempt_done(attempt, [])
            tests = plan.tests
            coverage = (
                run_partial_patch(
                    tests, validation, env, checkout, runner, settings, workdir
                )
                if settings.partial_patch
                else None
            )
            if (
                coverage is not None
                and not coverage.passed
                and settings.repair_untested
                and not (should_stop is not None and should_stop())
            ):
                outcome.attempts = attempt + 1
                outcome.attempt_failures.append([coverage.name])
                repair = _repair_untested(
                    spec,
                    coverage,
                    validation,
                    env,
                    checkout,
                    author,
                    runner,
                    settings,
                    workdir,
                    test_files,
                )
                if repair.kept:
                    impl, validation, tests = (
                        repair.impl,
                        repair.validation,
                        repair.tests,
                    )
                    outcome.implementation = impl
                    outcome.validation = validation
                    outcome.files_changed, outcome.lines_changed = patch_stats(
                        validation.patch
                    )
                    coverage = repair.coverage
                    attempt_done(attempt + 1, [])
                else:
                    outcome.attempt_failures.append(repair.problems)
                    attempt_done(attempt + 1, repair.problems)
                coverage = _with_repair_note(coverage, repair)
                logger.info(
                    "%s: untested parts %s",
                    spec.title,
                    "covered on a repair attempt"
                    if repair.kept
                    else "not covered; the accepted task is kept as it was",
                )
            soft = [coverage] if coverage is not None else []
            if settings.blind_solve and solver is not None:
                soft.append(
                    run_blind_solve(
                        solver,
                        impl.instruction,
                        tests,
                        validation,
                        env,
                        checkout,
                        runner,
                        settings,
                        workdir,
                    )
                )
            for check in soft:
                logger.info(
                    "%s: %s %s",
                    spec.title,
                    check.name,
                    "passed" if check.passed else "did not pass",
                )
            validation.checks += soft
            break

        failed = validation.failures()
        failures = [c.detail for c in failed]
        log_tail = validation.log_tail
        outcome.attempt_failures.append([c.name for c in failed])
        logger.info(
            "%s: attempt %d rejected: %s",
            spec.title,
            attempt,
            ", ".join(c.name for c in failed),
        )
        attempt_done(attempt, [c.name for c in failed])

    if not outcome.accepted and not outcome.reason:
        outcome.reason = "; ".join(failures or ["no attempt completed"])
    shutil.rmtree(workdir, ignore_errors=True)
    outcome.duration_s = round(time.monotonic() - started, 1)
    return outcome


# Asked of the author when an accepted task's tests leave part of its change
# unchecked (ENG-58).
UNTESTED_FEEDBACK = (
    "Your previous answer passed every check, but its tests do not check every "
    "part of its change: with any one of the parts below left out, every new "
    "test still passes, so a solution without that part would be scored "
    "correct. Return the complete answer again, with the same requirement and "
    "change unless they must differ, and add tests that fail when any one of "
    "these parts is missing. If a part changes no behaviour at all, leave it "
    "out of the change instead."
)


@dataclass
class _Repair:
    """What came of asking for tests that cover the untested parts."""

    kept: bool
    # Why the repaired candidate was not kept, in words. Empty when kept.
    problems: list[str] = field(default_factory=list)
    impl: Implementation | None = None
    validation: ValidationResult | None = None
    tests: dict[str, str] = field(default_factory=dict)
    coverage: CheckResult | None = None


def _repair_untested(
    spec: TaskSpec,
    coverage: CheckResult,
    validation: ValidationResult,
    env: RepoEnv,
    checkout: Path,
    author: LLMClient,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
    test_files: list[str],
) -> _Repair:
    """One more attempt for a task that was accepted but whose tests leave
    part of its change unchecked (ENG-58).

    The author is shown the untested parts. Its new answer replaces the
    accepted one only if it passes all six hard checks again and partial
    patch as well: deterministic checks decide, never the model. Anything
    else (a model error, an unusable answer, a failed check, parts still
    untested) leaves the task exactly as it was accepted, so a repair can
    improve a task and never lose one.
    """
    untested = set(coverage.data.get("not_needed_by_any_test", []))
    parts = [
        hunk.text
        for hunk in split_hunks(validation.patch)
        if f"{hunk.path} {hunk.header}" in untested
    ]
    feedback = [UNTESTED_FEEDBACK, *(f"Untested part:\n{text}" for text in parts)]
    try:
        impl = implement_task(
            author,
            checkout,
            spec,
            test_files,
            settings.large_file_bytes,
            feedback,
            "",
        )
    except LLMError as exc:
        return _Repair(kept=False, problems=[f"model error: {exc}"])
    plan = plan_change(impl, checkout, spec.type is TaskType.BUG_FIX)
    if plan.problems:
        return _Repair(kept=False, problems=plan.problems)
    repaired = validate_candidate(
        impl.instruction, plan, env, checkout, runner, settings, workdir
    )
    if not repaired.accepted:
        return _Repair(kept=False, problems=[c.name for c in repaired.failures()])
    covered = run_partial_patch(
        plan.tests, repaired, env, checkout, runner, settings, workdir
    )
    if not covered.passed:
        return _Repair(kept=False, problems=[covered.name])
    return _Repair(
        kept=True, impl=impl, validation=repaired, tests=plan.tests, coverage=covered
    )


def _with_repair_note(coverage: CheckResult, repair: _Repair) -> CheckResult:
    """The partial patch result, saying that a repair was tried and how it
    ended, so the evidence never hides an attempt.
    """
    if repair.kept:
        note = (
            " The first accepted answer left part of its change untested; on a "
            "repair attempt the author added tests, and the repaired task, which "
            "passed every check again, is the one kept."
        )
    else:
        note = (
            " A repair attempt to add tests for the untested parts was not kept ("
            + "; ".join(repair.problems)
            + "), so the task is the one first accepted."
        )
    return coverage.model_copy(
        update={
            "detail": coverage.detail + note,
            "data": {
                **coverage.data,
                "repair": {"tried": True, "kept": repair.kept, "why": repair.problems},
            },
        }
    )


def revalidate(
    package: PackagedTask,
    source: str,
    settings: EngineSettings,
    runner: TestRunner,
    workroot: Path,
) -> tuple[RepoEnv, ValidationResult]:
    """Run the six hard checks again on an existing package (ENG-36).

    Nothing from the package's evidence is trusted or reused: the repository
    is checked out at the recorded commit, its baseline is measured afresh,
    and the package's patch and tests go through the same validation as a new
    candidate. No model is involved. `settings` must already carry the
    package's install command, test command and Python version, or the
    caller's replacements for them.
    """
    env = prepare_environment(source, package.base_commit, settings, runner, workroot)
    result = validate_patch(
        package.instruction,
        package.patch,
        package.tests,
        env,
        workroot / CHECKOUT_DIR,
        runner,
        settings,
        workroot / "validate",
        package.setup_patch,
    )
    return env, result


def run(
    source: str,
    ref: str | None,
    count: int,
    settings: EngineSettings,
    designer: LLMClient,
    author: LLMClient,
    runner: TestRunner,
    workroot: Path,
    run_dir: Path | None = None,
    solver: LLMClient | None = None,
    types: Collection[TaskType] | None = None,
    sizes: Collection[TaskSize] | None = None,
) -> RunResult:
    """Run the pipeline for up to `count` tasks.

    `types` and `sizes` limit what the designer may propose (ENG-53); None
    or empty means any.

    With `run_dir`, each accepted task is written there as a package as soon
    as it is accepted, so a run that is interrupted keeps what it finished, and
    `report.json` and `report.md` are written at the end. Without it nothing
    is written and the result is only returned.

    Raises `RunnerError` or `GitError` if stage 1 fails, and `LLMError` if the
    designer cannot produce proposals: without either there is nothing to do,
    and no report is written. A failure inside one task is recorded in its
    outcome and does not stop the others.
    """
    started = time.monotonic()
    started_at = datetime.now(UTC).isoformat(timespec="seconds")

    def describe() -> dict[str, dict[str, object]]:
        agents = {"designer": designer, "author": author, "solver": solver}
        return {name: llm.describe() for name, llm in agents.items() if llm}

    logger.info("stage 1: environment")
    env = prepare_environment(source, ref, settings, runner, workroot)
    checkout = workroot / CHECKOUT_DIR
    logger.info(
        "%d reliably passing tests, %d failing, %d flaky",
        len(env.baseline.stable_passing),
        len(env.baseline.failing),
        len(env.baseline.flaky),
    )

    logger.info("stage 2: map")
    repo_map = build_repo_map(checkout)
    _, test_files = source_files(checkout)

    logger.info("stage 3: propose")
    candidates = propose_tasks(designer, repo_map, count, types, sizes)
    specs, duplicates, invalid = select_specs(
        candidates, checkout, count, settings.duplicate_threshold, types, sizes
    )
    logger.info(
        "%d proposed, %d kept, %d duplicate, %d invalid",
        len(candidates),
        len(specs),
        len(duplicates),
        len(invalid),
    )

    result = RunResult(
        env=env,
        run_id=run_dir.name if run_dir else "",
        started_at=started_at,
        requested=count,
        # In the enums' order, so the report does not depend on how they were
        # given.
        types=[t for t in TaskType if types and t in types],
        sizes=[s for s in TaskSize if sizes and s in sizes],
        proposed=len(candidates),
        dropped_as_duplicate=duplicates,
        dropped_as_invalid=invalid,
    )
    for index, spec in enumerate(specs, start=1):
        logger.info("task %d of %d: %s", index, len(specs), spec.title)
        outcome = build_task(
            spec,
            env,
            checkout,
            author,
            runner,
            settings,
            workroot / f"task-{index}",
            test_files,
            solver,
        )
        outcome.task_id = task_id(index, spec.title)
        others = [s for s in specs if s is not spec]
        outcome.max_similarity = round(
            max((similarity(spec, other) for other in others), default=0.0), 2
        )
        if outcome.accepted and run_dir is not None:
            # The models are described now, not at the end, so the evidence
            # records the structured-output method in use when it was written.
            write_package(run_dir, outcome, env, settings, describe())
            outcome.package = f"{TASKS_DIR}/{outcome.task_id}"
        result.outcomes.append(outcome)

    result.duration_s = round(time.monotonic() - started, 1)
    if run_dir is not None:
        write_report(run_dir, result, settings, describe())
    return result
