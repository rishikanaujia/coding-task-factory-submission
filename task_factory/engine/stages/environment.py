"""Stage 1: get the repository, work out how to install and test it, record a baseline.

Nothing here is specific to one repository. The install command is built from
the packaging files the repository has, and can be overridden by a setting.

The stage fails closed. If the environment cannot be built, or the repository's
own tests yield nothing that passes reliably, it raises `RunnerError`: no task
could be validated against such a repository, so there is no point continuing.
"""

from __future__ import annotations

import hashlib
import logging
import re
import tomllib
from collections.abc import Callable
from pathlib import Path

from task_factory.engine import gitutil
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import RunnerError
from task_factory.engine.models import Baseline, RepoEnv, TestRun
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.runner.docker import dockerfile_text

logger = logging.getLogger(__name__)

# The steps of the environment check, in order, as reported to `on_step`.
STEP_CLONE = "clone"
STEP_DETECT = "detect"
STEP_BUILD = "build"
STEP_BASELINE = "baseline"
STEPS = (STEP_CLONE, STEP_DETECT, STEP_BUILD, STEP_BASELINE)


# Names projects give the extras or dependency groups their tests need, in two
# tiers. A test-specific name is preferred; "dev" is used only when there is
# none, because a dev group usually also pulls in linters and release tools.
_TEST_NAMES = ("test", "tests", "testing")
_DEV_NAMES = ("dev", "develop")

# requirements files worth installing: the plain one, and test or dev variants.
# Others (docs, typing, release) are skipped; they slow the build and can fail
# for reasons that have nothing to do with running tests.
_REQUIREMENTS = re.compile(
    r"^requirements([-_.](test|tests|testing|dev))?\.txt$"
    r"|^requirements/(test|tests|testing|dev)\.txt$"
)


def repo_name(source: str) -> str:
    """A short, safe name for a repository, from its path or address."""
    name = source.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    return re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-") or "repo"


def checkout_repo(source: str, ref: str | None, dest: Path) -> tuple[Path, str]:
    """Clone `source` (a local path or an address) into `dest`.

    Returns the checkout and the full hash of the commit it is pinned to: `ref`
    if given (a branch, tag or commit), otherwise the source's current head.
    """
    local = Path(source).expanduser()
    origin: Path | str = local.resolve() if local.exists() else source
    gitutil.clone_at(origin, dest)
    if ref is None:
        return dest, gitutil.head_commit(dest)
    commit = gitutil.resolve_commit(dest, ref)
    gitutil.git(
        ["-c", "advice.detachedHead=false", "checkout", "--quiet", "--detach", commit],
        dest,
    )
    return dest, commit


def _pick(names: list[str]) -> list[str]:
    """Test-specific names if any exist, otherwise dev names (see `_TEST_NAMES`)."""
    test = [n for n in names if n.lower() in _TEST_NAMES]
    return test or [n for n in names if n.lower() in _DEV_NAMES]


def detect_install_cmd(repo: Path) -> str:
    """Build an install command from the packaging files the repository has (ENG-02).

    The steps, each included only when it applies:

    1. Upgrade pip. Installing a dependency group needs pip 25.1 or later.
    2. Install plain, test and dev requirements files.
    3. Install the project itself in editable mode, with its test extras. The
       test runner relies on the editable install pointing at the working copy.
    4. Install the test dependency groups (PEP 735).
    5. Install pytest, in case nothing above brought it in.
    """
    steps = ["python -m pip install --quiet --upgrade pip"]

    tracked = gitutil.tracked_files(repo)
    for req in sorted(f for f in tracked if _REQUIREMENTS.match(f)):
        steps.append(f"python -m pip install --quiet -r {req}")

    pyproject: dict = {}
    if (repo / "pyproject.toml").is_file():
        try:
            pyproject = tomllib.loads(
                (repo / "pyproject.toml").read_text(encoding="utf-8")
            )
        except tomllib.TOMLDecodeError:
            # An unreadable pyproject.toml is not fatal here: the install either
            # works without it or fails with pip's own, more useful, message.
            logger.warning("%s/pyproject.toml could not be parsed", repo)

    installable = (
        "project" in pyproject
        or "build-system" in pyproject
        or (repo / "setup.py").is_file()
        or (repo / "setup.cfg").is_file()
    )
    if installable:
        extras = _pick(
            list(pyproject.get("project", {}).get("optional-dependencies", {}))
        )
        target = f'".[{",".join(extras)}]"' if extras else "."
        steps.append(f"python -m pip install --quiet -e {target}")

    for group in _pick(list(pyproject.get("dependency-groups", {}))):
        steps.append(f"python -m pip install --quiet --group {group}")

    steps.append("python -m pip install --quiet pytest")
    return " && ".join(steps)


def image_tag(name: str, commit: str, install_cmd: str, python_version: str) -> str:
    """An image name that changes whenever anything baked into the image changes.

    The image holds the repository's dependencies for one commit, built from
    one Dockerfile, so the commit and the whole Dockerfile are part of the tag
    (ENG-04). The Dockerfile holds the install command and the Python version,
    and also the system packages: a change to those gives a new image rather
    than reusing one built without it.
    """
    recipe = hashlib.sha256(
        dockerfile_text(python_version, install_cmd).encode()
    ).hexdigest()
    return f"task-factory/{name}:{commit[:12]}-{recipe[:8]}"


def build_baseline(runs: list[TestRun]) -> Baseline:
    """Sort every test seen across `runs` into one of three groups (ENG-05).

    - reliably passing: passed in every run
    - flaky: its outcome differed between runs, or it was missing from one
    - failing: the same non-passing outcome every time

    Skipped tests are in none of them: they say nothing either way.
    """
    all_tests: set[str] = set().union(*(r.outcomes.keys() for r in runs))
    stable_passing = set.intersection(*(r.passed for r in runs)) if runs else set()
    flaky = {t for t in all_tests if len({r.outcomes.get(t) for r in runs}) > 1}
    failing = {
        t for t in all_tests - flaky if runs[0].outcomes.get(t) in ("failed", "error")
    }
    return Baseline(
        runs=len(runs),
        command=runs[0].command if runs else "",
        stable_passing=sorted(stable_passing),
        failing=sorted(failing),
        flaky=sorted(flaky),
    )


def prepare_environment(
    source: str,
    ref: str | None,
    settings: EngineSettings,
    runner: TestRunner,
    workroot: Path,
    on_step: Callable[[str], None] | None = None,
) -> RepoEnv:
    """Check out the repository, build its test environment and record a baseline.

    `workroot` receives the checkout (`base/`) and one working copy per baseline
    run. Raises `RunnerError` if the environment cannot be built (ENG-07) or no
    test passes reliably (ENG-06).

    `on_step` is called with the name of each step in `STEPS` as it starts, so
    a caller can show progress and, if this raises, knows which step failed:
    the last one reported. The engine itself does nothing with it.
    """

    def step(name: str) -> None:
        if on_step is not None:
            on_step(name)

    name = repo_name(source)
    step(STEP_CLONE)
    checkout, commit = checkout_repo(source, ref, workroot / "base")
    local = Path(source).expanduser()
    origin = (
        gitutil.origin_url(local)
        if local.exists()
        else gitutil.strip_credentials(source)
    )
    step(STEP_DETECT)
    install_cmd = settings.install_cmd or detect_install_cmd(checkout)
    tag = image_tag(name, commit, install_cmd, settings.python_version)
    step(STEP_BUILD)
    logger.info("building test environment %s", tag)
    image = runner.prepare(checkout, install_cmd, settings.python_version, tag)

    step(STEP_BASELINE)
    runs: list[TestRun] = []
    for i in range(settings.baseline_runs):
        # A fresh working copy each time, so one run cannot leave something
        # behind that changes the next.
        workdir = gitutil.clone_at(checkout, workroot / f"baseline-{i}", commit)
        logger.info("baseline run %d of %d", i + 1, settings.baseline_runs)
        runs.append(
            runner.run_tests(
                workdir, image, settings.test_cmd, timeout_s=settings.test_timeout_s
            )
        )

    baseline = build_baseline(runs)
    if not baseline.stable_passing:
        last = runs[-1] if runs else None
        raise RunnerError(
            "The repository's own tests produced no reliably passing test, so no "
            "task could be validated against it.\n"
            f"Install command: {install_cmd}\n"
            f"Test command:    {settings.test_cmd}\n"
            f"End of the test output:\n{last.output_tail if last else '(no run)'}"
        )

    return RepoEnv(
        name=name,
        source=gitutil.strip_credentials(source),
        origin=origin,
        commit=commit,
        runner=runner.name,
        image=image,
        python_version=settings.python_version,
        install_cmd=install_cmd,
        test_cmd=settings.test_cmd,
        baseline=baseline,
    )


def restore_environment(
    source: str, env: RepoEnv, runner: TestRunner, workroot: Path
) -> Path:
    """Make a recorded environment usable again, without measuring it again.

    Checks out `env.commit` into `workroot/base` and makes sure the test
    environment exists (a container runner reuses the image if it is still
    there and builds it if not). Returns the checkout.

    The baseline is not run again: `env` already holds the tests that passed
    reliably, and tasks built now must be judged against that same list, not a
    second measurement that might differ from it.

    Fails closed: raises `RunnerError` if the environment cannot be built, or
    if what was built is not the one the record names.
    """
    checkout, commit = checkout_repo(source, env.commit, workroot / "base")
    if commit != env.commit:
        raise RunnerError(
            f"The repository's commit {commit} is not the recorded {env.commit}."
        )
    image = runner.prepare(checkout, env.install_cmd, env.python_version, env.image)
    if image != env.image:
        raise RunnerError(
            f"The test environment built is {image}, not the recorded {env.image}. "
            "Check the repository again."
        )
    return checkout
