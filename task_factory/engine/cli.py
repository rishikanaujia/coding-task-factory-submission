"""The `task-factory` command.

Commands are added with the slice that builds them. So far:

    task-factory baseline <repo>    check that a repository installs and its
                                    tests run; no model is needed
    task-factory models             check that the configured models answer
    task-factory run <repo>         generate tasks and validate each one
    task-factory validate <package> re-run the six checks on a package
    task-factory harbor <run>       write a run's tasks as Harbor tasks

This is the only module that prints, and the only one that loads a `.env` file.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import shutil
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

from task_factory.engine import pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError, PackageError
from task_factory.engine.llm.check import ModelCheck, check_models
from task_factory.engine.llm.roles import AUTHOR, DESIGNER, SOLVER, client_for_agent
from task_factory.engine.models import (
    CheckResult,
    RepoEnv,
    RunResult,
    TaskSize,
    TaskType,
)
from task_factory.engine.report import REPORT_JSON, REPORT_MD, new_run_dir
from task_factory.engine.runner import RUNNERS, make_runner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.stages.package import TASKS_DIR, read_package
from task_factory.utils import harbor
from task_factory.utils.task_package import PackageInvalid

# How many ignored tests to list by name before summarising the rest.
_LISTED_TESTS = 10

# Scratch space for checkouts and working copies. Under the current directory,
# not the system temp folder, because the container runner must be able to mount
# it and Docker Desktop only shares certain paths. `.factory/` is ignored by git.
_WORK_ROOT = Path(".factory") / "work"


def _choices(enum: type[TaskType] | type[TaskSize]):
    """A parser for a comma-separated list of an enum's values, in the
    enum's order, each once. An unknown name is refused before anything runs.
    """
    allowed = [member.value for member in enum]

    def parse(text: str) -> list:
        names = [name.strip() for name in text.split(",") if name.strip()]
        unknown = [name for name in names if name not in allowed]
        if not names or unknown:
            raise argparse.ArgumentTypeError(
                f"choose from {', '.join(allowed)}, separated by commas"
            )
        return [member for member in enum if member.value in names]

    return parse


def _add_repo_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("repo", help="Path or address of the git repository")
    parser.add_argument("--commit", help="Branch, tag or commit (default: the head)")
    _add_environment_options(parser)


def _add_environment_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--runner",
        choices=RUNNERS,
        default="docker",
        help="Where tests run. 'local' gives no isolation (default: docker)",
    )
    parser.add_argument("--python", help="Python version of the test container")
    parser.add_argument("--install-cmd", help="Install command, if detection is wrong")
    parser.add_argument("--test-cmd", help="Test command (default: python -m pytest)")
    parser.add_argument("--timeout", type=int, help="Seconds allowed per test run")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="task-factory",
        description="Turn a code repository into validated software development tasks.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Show progress")
    sub = parser.add_subparsers(dest="command", required=True)

    baseline = sub.add_parser(
        "baseline",
        help="Check that a repository installs and its own tests run",
        description=(
            "Clone the repository, detect how to install it, build its test "
            "environment, and run its tests to find the ones that pass reliably."
        ),
    )
    _add_repo_options(baseline)
    baseline.add_argument(
        "--runs", type=int, help="Times to run the tests (default: 2)"
    )
    baseline.add_argument(
        "--json", action="store_true", help="Print the result as JSON"
    )

    run = sub.add_parser(
        "run",
        help="Generate tasks for a repository and validate each one",
        description=(
            "Check the repository's environment, ask the task designer for "
            "proposals, have the task author write each one, and accept only "
            "those that pass every check. Writes a package per accepted task and "
            "a report. Uses the models configured in .env."
        ),
    )
    _add_repo_options(run)
    run.add_argument(
        "--tasks", type=int, default=3, help="Tasks to aim for (default: 3)"
    )
    run.add_argument(
        "--types",
        type=_choices(TaskType),
        help=(
            "Task types to propose, separated by commas: "
            + ", ".join(t.value for t in TaskType)
            + " (default: any)"
        ),
    )
    run.add_argument(
        "--sizes",
        type=_choices(TaskSize),
        help=(
            "Task sizes to propose, separated by commas: "
            + ", ".join(s.value for s in TaskSize)
            + " (default: any)"
        ),
    )
    run.add_argument("--max-repairs", type=int, help="Repair attempts per task")
    run.add_argument("--validation-runs", type=int, help="Test runs per candidate")
    run.add_argument(
        "--no-soft-checks",
        action="store_true",
        help=(
            "Skip the two advisory checks (blind solve, partial patch). The six "
            "hard checks always run"
        ),
    )
    run.add_argument(
        "--out",
        type=Path,
        help="Folder that receives one folder per run (default: runs)",
    )
    run.add_argument("--json", action="store_true", help="Print the run report as JSON")

    validate = sub.add_parser(
        "validate",
        help="Re-run the six checks on an existing task package",
        description=(
            "Check out the repository at the package's base commit, measure its "
            "baseline again, and put the package's patch and tests through the "
            "same six checks as a new task. Uses no model and trusts nothing in "
            "the package's evidence file. The install command, test command and "
            "Python version recorded in the package are used unless given here."
        ),
    )
    validate.add_argument("package", type=Path, help="A task package folder")
    validate.add_argument(
        "--repo",
        help="Path or address of the repository (default: the one in the package)",
    )
    _add_environment_options(validate)
    validate.add_argument(
        "--validation-runs", type=int, help="Test runs with the patch applied"
    )
    validate.add_argument(
        "--json", action="store_true", help="Print the result as JSON"
    )

    harbor_cmd = sub.add_parser(
        "harbor",
        help="Write accepted tasks as Harbor tasks",
        description=(
            "Write each task package of a run (or one package) as a Harbor "
            "task, the format the Innodata hackathon grades. Uses no model and "
            "no Docker. A bug-fix task, or one that cannot be written "
            "faithfully, is left out and listed in manifest.json with the reason."
        ),
    )
    harbor_cmd.add_argument(
        "source", type=Path, help="A run folder (runs/<run>) or one task package"
    )
    harbor_cmd.add_argument(
        "--out",
        type=Path,
        help="Folder for the Harbor tasks (default: harbor/<run or package>)",
    )
    harbor_cmd.add_argument(
        "--license",
        help=(
            "The repository's licence, as an SPDX identifier (for example "
            "BSD-3-Clause), written into each task as given. Never guessed: "
            "without it the tasks say 'not recorded'"
        ),
    )
    harbor_cmd.add_argument(
        "--json", action="store_true", help="Print the manifest as JSON"
    )

    models = sub.add_parser(
        "models",
        help="Check that the configured models answer",
        description=(
            "Send one tiny request for each model role (reasoning and "
            "non-reasoning) and report whether it returned a structured answer. "
            "The request contains no repository content."
        ),
    )
    models.add_argument("--json", action="store_true", help="Print the result as JSON")
    return parser


def _settings(args: argparse.Namespace) -> EngineSettings:
    """Settings from the environment, with command-line options on top."""
    overrides = {
        "python_version": args.python,
        "install_cmd": args.install_cmd,
        "test_cmd": args.test_cmd,
        "test_timeout_s": args.timeout,
        "baseline_runs": getattr(args, "runs", None),
        "max_repairs": getattr(args, "max_repairs", None),
        "validation_runs": getattr(args, "validation_runs", None),
        "out_dir": getattr(args, "out", None),
    }
    if getattr(args, "no_soft_checks", False):
        overrides["blind_solve"] = overrides["partial_patch"] = False
    return dataclasses.replace(
        EngineSettings.from_env(),
        **{name: value for name, value in overrides.items() if value is not None},
    )


def _print_baseline(env: RepoEnv) -> None:
    base = env.baseline
    print(f"Repository:  {env.source} at {env.commit[:12]}")
    print(f"Environment: {env.runner}, Python {env.python_version}, image {env.image}")
    print(f"Install:     {env.install_cmd}")
    print(f"Tests:       {env.test_cmd}, run {base.runs} times")
    print()
    print(f"  {len(base.stable_passing):>5}  reliably passing")
    print(f"  {len(base.failing):>5}  failing already (ignored when judging tasks)")
    print(f"  {len(base.flaky):>5}  flaky (ignored when judging tasks)")
    for label, tests in (("Failing", base.failing), ("Flaky", base.flaky)):
        if not tests:
            continue
        print(f"\n{label}:")
        for test in tests[:_LISTED_TESTS]:
            print(f"  {test}")
        if len(tests) > _LISTED_TESTS:
            print(f"  ... and {len(tests) - _LISTED_TESTS} more")


def _baseline(args: argparse.Namespace) -> int:
    settings = _settings(args)
    runner = make_runner(args.runner, settings)
    _WORK_ROOT.mkdir(parents=True, exist_ok=True)
    workroot = Path(tempfile.mkdtemp(prefix="baseline-", dir=_WORK_ROOT))
    try:
        env = prepare_environment(args.repo, args.commit, settings, runner, workroot)
    finally:
        shutil.rmtree(workroot, ignore_errors=True)

    if args.json:
        print(env.model_dump_json(indent=2))
    else:
        _print_baseline(env)
    return 0


def _print_checks(checks: list[CheckResult]) -> None:
    """One line per check. A soft check is marked as advisory either way, so a
    soft check that did not pass is not read as a failed task.
    """
    for check in checks:
        if check.hard:
            mark = "pass" if check.passed else "FAIL"
        else:
            mark = "advisory: pass" if check.passed else "advisory: not passed"
        print(f"  [{mark}] {check.name}: {check.detail}")


def _print_run(result: RunResult) -> None:
    accepted = [o for o in result.outcomes if o.accepted]
    print(f"Repository: {result.env.source} at {result.env.commit[:12]}")
    print(
        f"Proposed {result.proposed}; dropped {len(result.dropped_as_duplicate)} as "
        f"duplicates and {len(result.dropped_as_invalid)} as invalid; attempted "
        f"{len(result.outcomes)}; accepted {len(accepted)}."
    )
    for outcome in result.outcomes:
        spec = outcome.spec
        status = "ACCEPTED" if outcome.accepted else "REJECTED"
        print(f"\n{status}  {spec.title}")
        print(
            f"  {spec.type.value}, {spec.size.value}, {spec.area}; "
            f"{outcome.attempts} attempt(s); {outcome.files_changed} file(s), "
            f"{outcome.lines_changed} line(s) changed"
        )
        if outcome.validation:
            _print_checks(outcome.validation.checks)
        if not outcome.accepted:
            print(f"  reason: {outcome.reason}")
    for title in result.dropped_as_invalid:
        print(f"\nDROPPED (invalid)  {title}")
    for title in result.dropped_as_duplicate:
        print(f"\nDROPPED (duplicate)  {title}")


def _run(args: argparse.Namespace) -> int:
    settings = _settings(args)
    runner = make_runner(args.runner, settings)
    # Built before any work starts, so a missing model setting stops the run
    # before a container is built.
    designer = client_for_agent(DESIGNER)
    author = client_for_agent(AUTHOR)
    # Its own client, though it shares the author's settings, so its usage is
    # counted separately in the report.
    solver = client_for_agent(SOLVER) if settings.blind_solve else None
    _WORK_ROOT.mkdir(parents=True, exist_ok=True)
    workroot = Path(tempfile.mkdtemp(prefix="run-", dir=_WORK_ROOT))
    run_dir = new_run_dir(settings.out_dir)
    try:
        result = pipeline.run(
            args.repo,
            args.commit,
            args.tasks,
            settings,
            designer,
            author,
            runner,
            workroot,
            run_dir,
            solver,
            args.types,
            args.sizes,
        )
    except BaseException:
        # Nothing was produced (stage 1 or the proposals failed): do not leave
        # an empty run folder behind. A folder with packages in it is kept.
        if not any(run_dir.iterdir()):
            run_dir.rmdir()
        raise
    finally:
        shutil.rmtree(workroot, ignore_errors=True)

    if args.json:
        print((run_dir / REPORT_JSON).read_text(encoding="utf-8"), end="")
    else:
        _print_run(result)
        agents = (("designer", designer), ("author", author), ("solver", solver))
        for name, llm in agents:
            if llm is None:
                continue
            info = llm.describe()
            print(
                f"\n{name}: {info.get('model')}, {info.get('requests')} requests, "
                f"{info.get('input_tokens')} input and {info.get('output_tokens')} "
                "output tokens"
            )
        packages = sum(1 for o in result.outcomes if o.package)
        print(f"\nReport:   {run_dir / REPORT_MD}")
        print(f"Packages: {run_dir / TASKS_DIR} ({packages})")
    # Exit 0 only if at least one task was accepted: a run that produced
    # nothing usable should fail a script that depends on it.
    return 0 if any(o.accepted for o in result.outcomes) else 1


def _validate(args: argparse.Namespace) -> int:
    package = read_package(args.package)
    source = args.repo or package.source
    if not source:
        raise PackageError(
            f"{args.package} does not record a repository; give one with --repo"
        )
    # The package's own environment first, then anything given on the command
    # line: a package must be reproducible as recorded, but a user may need to
    # override, for example to use another Python version.
    settings = dataclasses.replace(
        EngineSettings.from_env(),
        python_version=package.python_version,
        install_cmd=package.install_cmd,
        test_cmd=package.test_cmd,
    )
    overrides = {
        "python_version": args.python,
        "install_cmd": args.install_cmd,
        "test_cmd": args.test_cmd,
        "test_timeout_s": args.timeout,
        "validation_runs": args.validation_runs,
    }
    settings = dataclasses.replace(
        settings, **{k: v for k, v in overrides.items() if v is not None}
    )
    runner = make_runner(args.runner, settings)
    _WORK_ROOT.mkdir(parents=True, exist_ok=True)
    workroot = Path(tempfile.mkdtemp(prefix="validate-", dir=_WORK_ROOT))
    try:
        env, result = pipeline.revalidate(package, source, settings, runner, workroot)
    finally:
        shutil.rmtree(workroot, ignore_errors=True)

    if args.json:
        print(
            json.dumps(
                {
                    "task_id": package.task_id,
                    "valid": result.accepted,
                    "base_commit": env.commit,
                    "checks": [c.model_dump() for c in result.checks],
                    "fail_to_pass": result.fail_to_pass,
                    "pass_to_pass": result.pass_to_pass,
                },
                indent=2,
            )
        )
    else:
        print(f"Package:    {package.task_id}: {package.title}")
        print(f"Repository: {env.source} at {env.commit[:12]}")
        _print_checks(result.checks)
        print(
            "\nVALID: every check passes."
            if result.accepted
            else "\nNOT VALID: at least one check does not pass."
        )
    return 0 if result.accepted else 1


def _harbor(args: argparse.Namespace) -> int:
    source: Path = args.source
    if (source / "task.toml").is_file():
        packages = [source]
    elif (source / TASKS_DIR).is_dir():
        packages = sorted(p for p in (source / TASKS_DIR).iterdir() if p.is_dir())
    else:
        raise PackageError(f"{source} is neither a run folder nor a task package")
    out = args.out or Path("harbor") / source.resolve().name
    try:
        manifest = harbor.export(packages, out, args.license)
    except (PackageInvalid, FileExistsError) as exc:
        raise PackageError(str(exc)) from exc

    if args.json:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))
    else:
        for task in manifest["tasks"]:
            print(f"WRITTEN   {out / task['task']}")
        for item in manifest["left_out"]:
            print(f"LEFT OUT  {item['package']}: {item['reason']}")
        print(
            f"\n{len(manifest['tasks'])} Harbor task(s) in {out}; "
            f"{len(manifest['left_out'])} left out. Licence: {manifest['license']}."
        )
    # Exit 0 only if something was written, as a run that accepts nothing.
    return 0 if manifest["tasks"] else 1


def _print_models(checks: list[ModelCheck]) -> None:
    for check in checks:
        status = "ok" if check.ok else "FAILED"
        print(f"{check.role}: {status}")
        if check.info:
            print(f"  endpoint: {check.info.get('endpoint')}")
            print(f"  model:    {check.info.get('model')}")
            print(f"  method:   {check.info.get('structured_output')}")
            print(f"  time:     {check.seconds} s")
        if check.error:
            print(f"  error:    {check.error}")


def _models(args: argparse.Namespace) -> int:
    checks = check_models()
    if args.json:
        print(json.dumps([dataclasses.asdict(c) for c in checks], indent=2))
    else:
        _print_models(checks)
    return 0 if all(c.ok for c in checks) else 1


def main(argv: list[str] | None = None) -> int:
    """Run the command line. Returns the process exit code."""
    # The .env in the folder the command is run from, and only that one. The
    # library's default is to search upwards from the calling source file, which
    # would pick up a .env the user is not standing in, and did so in tests.
    load_dotenv(Path.cwd() / ".env")
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(message)s",
    )
    try:
        if args.command == "baseline":
            return _baseline(args)
        if args.command == "models":
            return _models(args)
        if args.command == "run":
            return _run(args)
        if args.command == "validate":
            return _validate(args)
        if args.command == "harbor":
            return _harbor(args)
    except EngineError as exc:
        # An expected failure with a known cause: say what it is, without a
        # traceback. Anything else is a bug and should show one.
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}))
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
