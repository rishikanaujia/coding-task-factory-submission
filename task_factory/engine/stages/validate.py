"""Stage 5: decide, by running things, whether a candidate task is accepted.

Nothing in this module asks a model for an opinion. It builds two working
copies of the repository at the base commit,

    before: starting state + the new tests
    after:  starting state + the reference patch + the new tests

The starting state is the base commit, or for a bug-fix task the base commit
with the planted defect applied.

runs the tests in each, and hands what it observed to the checks.

The two soft checks are also run here, on tasks that have already passed every
hard check. One of them asks a model (the solver) to attempt the task, but what
it records is still an observation: whether the solver's change passed the
tests. Neither soft check can change whether a task is accepted.

The patch is produced first and the after state is built by applying it to a
fresh copy, so the thing that is validated is exactly the thing that will be
packaged (ENG-24).
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from task_factory.engine import checks, gitutil
from task_factory.engine.checks import HARD_CHECKS, Observed, blind_solve, partial_patch
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.models import CheckResult, RepoEnv, TestRun, ValidationResult
from task_factory.engine.paths import write_files
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.solver import solve
from task_factory.engine.stages.implement import PlannedChange

logger = logging.getLogger(__name__)


def patch_stats(patch: str) -> tuple[int, int]:
    """(files changed, lines added or removed) in a patch."""
    lines = patch.splitlines()
    files = sum(1 for line in lines if line.startswith("diff --git "))
    changed = sum(
        1
        for line in lines
        if (line.startswith("+") and not line.startswith("+++"))
        or (line.startswith("-") and not line.startswith("---"))
    )
    return files, changed


def make_patches(
    checkout: Path, commit: str, plan: PlannedChange, scratch: Path
) -> tuple[str, str]:
    """(reference patch, setup patch) for an author's planned change.

    For a feature or behaviour change, the reference patch is the diff the
    planned sources make against the base commit, and there is no setup patch.
    For a bug fix the planned sources are the defect: that diff is the setup
    patch, and the reference patch is its exact reverse, which restores the
    original code (docs/TDD.md, section 4.13).
    """
    gitutil.clone_at(checkout, scratch, commit)
    write_files(scratch, plan.sources)
    forward = gitutil.staged_diff(scratch)
    if not plan.bug_fix:
        return forward, ""
    return gitutil.staged_diff_reversed(scratch), forward


def starting_state(
    checkout: Path, dest: Path, commit: str, setup_patch: str
) -> tuple[bool, str]:
    """Make `dest` a copy of the state a task starts from.

    That is the base commit, with the setup patch applied if there is one.
    Returns (ready, error message from git if the setup patch did not apply).
    """
    gitutil.clone_at(checkout, dest, commit)
    if not setup_patch.strip():
        return True, ""
    patch_file = dest.parent / f"{dest.name}.setup.diff"
    patch_file.write_text(setup_patch, encoding="utf-8")
    return gitutil.apply_patch(dest, patch_file)


def validate_candidate(
    instruction: str,
    plan: PlannedChange,
    env: RepoEnv,
    checkout: Path,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
) -> ValidationResult:
    """Turn an author's planned change into patches and validate them.

    `workdir` is emptied first and holds the working copies; the caller removes
    it.
    """
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    patch, setup_patch = make_patches(checkout, env.commit, plan, workdir / "scratch")
    return validate_patch(
        instruction,
        patch,
        plan.tests,
        env,
        checkout,
        runner,
        settings,
        workdir,
        setup_patch,
    )


def validate_patch(
    instruction: str,
    patch: str,
    tests: dict[str, str],
    env: RepoEnv,
    checkout: Path,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
    setup_patch: str = "",
) -> ValidationResult:
    """Build the before and after states from a patch, run the tests, and apply
    the six hard checks.

    Used for a candidate during a run and for an existing package being
    re-validated: both are judged by exactly this code. Both states start from
    the base commit, with `setup_patch` applied first when there is one (a
    bug-fix task). Returns after the first check alone if a patch does not
    apply, since nothing else can be observed. `workdir` holds the working
    copies; the caller removes it.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    bug_fix = bool(setup_patch.strip())
    test_paths = sorted(tests)
    patch_file = workdir / "patch.diff"
    patch_file.write_text(patch, encoding="utf-8")

    def stopped(result: CheckResult) -> ValidationResult:
        return ValidationResult(checks=[result], patch=patch, setup_patch=setup_patch)

    after = workdir / "after"
    ready, error = starting_state(checkout, after, env.commit, setup_patch)
    if not ready:
        return stopped(checks.patch_applies.setup_failed(error, env.commit))
    applied, error = (
        gitutil.apply_patch(after, patch_file) if patch.strip() else (False, "")
    )
    applies = checks.patch_applies.check(patch, applied, error, env.commit, bug_fix)
    if not applies.passed:
        return stopped(applies)

    before = workdir / "before"
    starting_state(checkout, before, env.commit, setup_patch)
    write_files(before, tests)
    write_files(after, tests)

    # A feature's new tests are run alone against the original code, which the
    # baseline already covers. A bug fix's starting state is new code (the
    # defect), so the whole suite is run there: existing tests must pass in it.
    logger.info(
        "testing the whole suite with the planted defect"
        if bug_fix
        else "testing the new tests against the original code"
    )
    run_before = runner.run_tests(
        before,
        env.image,
        env.test_cmd,
        paths=() if bug_fix else test_paths,
        timeout_s=settings.test_timeout_s,
    )
    runs_after: list[TestRun] = []
    for i in range(settings.validation_runs):
        logger.info(
            "testing the whole suite with the patch, run %d of %d",
            i + 1,
            settings.validation_runs,
        )
        runs_after.append(
            runner.run_tests(
                after, env.image, env.test_cmd, timeout_s=settings.test_timeout_s
            )
        )

    seen = Observed(
        baseline=env.baseline,
        test_paths=test_paths,
        before=run_before,
        after=runs_after,
        patch=patch,
        instruction=instruction,
        bug_fix=bug_fix,
    )
    results = [applies, *(check(seen) for check in HARD_CHECKS)]

    # For repair feedback, show the output of the run that explains the failure:
    # the before state if the problem is there (the new tests passed when they
    # should not have, or the planted defect broke existing tests), otherwise
    # the after state.
    failed = {r.name: r for r in results if not r.passed}
    in_start = "new_tests_fail_without_patch" in failed or bool(
        failed.get("existing_tests_still_pass")
        and failed["existing_tests_still_pass"].data.get("broken_in_starting_state")
    )
    failed_after = bool(set(failed) - {"new_tests_fail_without_patch"}) and not (
        in_start
        and set(failed) <= {"new_tests_fail_without_patch", "existing_tests_still_pass"}
    )
    log_run = runs_after[0] if failed_after else run_before

    start = "base commit with the setup patch" if bug_fix else "original code"
    return ValidationResult(
        checks=results,
        patch=patch,
        setup_patch=setup_patch,
        fail_to_pass=seen.fail_to_pass,
        pass_to_pass=seen.pass_to_pass,
        commands=[
            f"[{start}] {run_before.command}",
            f"[with the patch, {len(runs_after)} runs] {runs_after[0].command}",
        ],
        log_tail=log_run.output_tail,
    )


# --- soft checks --------------------------------------------------------------


def run_blind_solve(
    solver: LLMClient,
    instruction: str,
    tests: dict[str, str],
    validation: ValidationResult,
    env: RepoEnv,
    checkout: Path,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
) -> CheckResult:
    """Have the solver attempt the task from the requirement alone, then test
    its change with the task's new tests (ENG-27).

    The solver works in a fresh copy of the base commit that does not contain
    the new tests or the reference patch; the tests are written in only after
    it has answered. Any failure to get or test an answer is recorded as the
    check not passing, never raised: a soft check must not lose an accepted
    task.
    """
    expected = [*validation.fail_to_pass, *validation.pass_to_pass]
    try:
        clean = workdir / "blind"
        ready, error = starting_state(
            checkout, clean, env.commit, validation.setup_patch
        )
        if not ready:
            return blind_solve.not_run(
                f"the starting state could not be built: {error}"
            )
        solved = solve(solver, clean, instruction, settings.large_file_bytes)
        if solved.problems:
            return blind_solve.not_run(
                "the solver's answer was unusable: " + "; ".join(solved.problems)
            )
        write_files(clean, solved.sources)
        write_files(clean, tests)
        logger.info("testing the whole suite with the solver's change")
        run = runner.run_tests(
            clean, env.image, env.test_cmd, timeout_s=settings.test_timeout_s
        )
    except EngineError as exc:
        return blind_solve.not_run(str(exc).splitlines()[0])
    return blind_solve.check(expected, env.baseline, run, sorted(solved.sources))


def _read(path: Path) -> str:
    """A file's text, or empty if it does not exist (a new file left out)."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def run_partial_patch(
    tests: dict[str, str],
    validation: ValidationResult,
    env: RepoEnv,
    checkout: Path,
    runner: TestRunner,
    settings: EngineSettings,
    workdir: Path,
) -> CheckResult:
    """Leave out each hunk of the reference patch in turn and run the new
    tests (ENG-28). A single-hunk patch is not run at all.
    """
    hunks = partial_patch.split_hunks(validation.patch)
    if len(hunks) <= 1:
        return partial_patch.check(len(hunks), [])
    expected = {*validation.fail_to_pass, *validation.pass_to_pass}
    test_paths = sorted(tests)
    results: list[partial_patch.HunkResult] = []
    ran = 0
    try:
        # The fully patched code, to compare each reduced version against.
        full = workdir / "partial-full"
        starting_state(checkout, full, env.commit, validation.setup_patch)
        full_file = workdir / "partial-full.diff"
        full_file.write_text(validation.patch, encoding="utf-8")
        gitutil.apply_patch(full, full_file)

        for number, hunk in enumerate(hunks, start=1):
            if ran >= partial_patch.MAX_HUNKS:
                break
            copy = workdir / f"partial-{number}"
            starting_state(checkout, copy, env.commit, validation.setup_patch)
            patch_file = workdir / f"partial-{number}.diff"
            patch_file.write_text(hunk.patch_without, encoding="utf-8")
            # A reduced patch that is empty (the hunk was the only one in the
            # only file) cannot occur here: single-hunk patches returned above.
            applied, _ = gitutil.apply_patch(copy, patch_file)
            if not applied:
                results.append(partial_patch.HunkResult(hunk, False, ()))
                continue
            if partial_patch.cannot_change_behaviour(
                hunk.path, _read(full / hunk.path), _read(copy / hunk.path)
            ):
                results.append(partial_patch.HunkResult(hunk, True, (), inert=True))
                continue
            ran += 1
            write_files(copy, tests)
            logger.info(
                "testing the new tests without hunk %d of %d", number, len(hunks)
            )
            run = runner.run_tests(
                copy,
                env.image,
                env.test_cmd,
                paths=test_paths,
                timeout_s=settings.test_timeout_s,
            )
            failing = tuple(sorted(expected - run.passed))
            results.append(partial_patch.HunkResult(hunk, True, failing))
    except EngineError as exc:
        return CheckResult(
            name=partial_patch.NAME,
            passed=False,
            hard=False,
            detail=f"The check could not be completed: {str(exc).splitlines()[0]}",
            data={"hunks": len(hunks), "tested": len(results)},
        )
    return partial_patch.check(len(hunks), results)
