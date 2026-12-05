"""Stage 6: write an accepted task to disk as a package.

A package is the deliverable: the requirement, the reference patch, the new
tests, how to run them, and the evidence that the task passed every check.
Layout and rules are in docs/reference/task-package.md.

This stage is plain code and decides nothing. It refuses to write a package for
a task that did not pass every hard check (fail closed), and it writes only
what validation used: the patch is the stored patch that built the after state,
never the model's raw answer (ENG-24), and no repository source is copied
beyond what that patch shows (ENG-32).

The writer is kept thin and separate from the pipeline so that a second output
format can be added beside it when the hackathon template is published.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import shutil
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import PackageError
from task_factory.engine.models import RepoEnv, TaskOutcome
from task_factory.engine.paths import is_test_path, normalise, write_files

logger = logging.getLogger(__name__)

# Bumped when the layout or the meaning of a field changes, so a reader can
# tell which rules a package was written under.
FORMAT_VERSION = 1

TASKS_DIR = "tasks"

# Where a bug-fix package keeps the patch that plants its defect.
SETUP_PATCH = "setup/bug.diff"

# Longest slug in a task id. Keeps folder names readable and well inside
# path-length limits on every platform.
_SLUG_CHARS = 48

# What a task id must look like to be used as a folder name. Checked before
# writing, so an id from anywhere else cannot name a path outside the run.
_TASK_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")

# Fields of a model's description that identify it. The endpoint is left out:
# packages are shared, and a gateway address is private to whoever ran the
# engine. Usage counters are left out because they cover the whole run, not one
# task; the run report has them.
_MODEL_IDENTITY = ("provider", "role", "model", "structured_output")

# Settings that do not affect what was generated or how it was validated.
_SETTINGS_NOT_RECORDED = ("out_dir",)


def task_id(index: int, title: str) -> str:
    """A folder-safe id: position in the run plus a slug of the title."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if len(slug) > _SLUG_CHARS:
        # Cut at a word boundary where there is one, so the id does not end in
        # half a word.
        cut = slug[: _SLUG_CHARS + 1]
        slug = cut.rsplit("-", 1)[0] if "-" in cut else slug[:_SLUG_CHARS]
    return f"{index:03d}-{slug}" if slug else f"{index:03d}"


def model_identity(info: dict[str, Any]) -> dict[str, Any]:
    """The part of `LLMClient.describe()` that is recorded in a package."""
    return {key: info[key] for key in _MODEL_IDENTITY if key in info}


def settings_record(settings: EngineSettings) -> dict[str, Any]:
    """The settings that shaped a run, as plain values."""
    return {
        name: str(value) if isinstance(value, Path) else value
        for name, value in dataclasses.asdict(settings).items()
        if name not in _SETTINGS_NOT_RECORDED
    }


def repository_record(env: RepoEnv) -> dict[str, str]:
    """Where the code comes from. `source` is the fetchable address if known."""
    return {
        "name": env.name,
        "source": env.origin or env.source,
        "base_commit": env.commit,
    }


# --- TOML --------------------------------------------------------------------
#
# The standard library reads TOML but does not write it, and the values here
# are only strings, numbers, booleans and lists of strings, so a writer is a
# few lines. Tests read every file back with `tomllib`.


def _toml_string(value: str) -> str:
    # A JSON string is a valid TOML basic string, with two exceptions handled
    # here: non-ASCII is written as itself (JSON's surrogate-pair escapes are
    # not valid TOML), and DEL must be escaped.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list | tuple):
        if not value:
            return "[]"
        items = "".join(f"    {_toml_value(item)},\n" for item in value)
        return f"[\n{items}]"
    raise PackageError(f"cannot write a {type(value).__name__} to task.toml")


def toml_text(tables: dict[str, dict[str, Any]]) -> str:
    """TOML for a mapping of table name to flat key-value pairs."""
    blocks = []
    for table, pairs in tables.items():
        lines = [f"[{table}]"]
        lines += [f"{key} = {_toml_value(value)}" for key, value in pairs.items()]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


# --- the package -------------------------------------------------------------


def _task_toml(outcome: TaskOutcome, env: RepoEnv, tests: dict[str, str]) -> str:
    spec, validation = outcome.spec, outcome.validation
    assert validation is not None
    return toml_text(
        {
            "task": {
                "format_version": FORMAT_VERSION,
                "id": outcome.task_id,
                "title": spec.title,
                "type": spec.type.value,
                "size": spec.size.value,
                "area": spec.area,
                "summary": spec.summary,
            },
            "repository": {
                **repository_record(env),
                # A bug-fix task starts from the base commit with this patch
                # applied; the solution patch applies to that state.
                **({"setup_patch": SETUP_PATCH} if validation.setup_patch else {}),
            },
            "environment": {
                "runner": env.runner,
                "image": env.image,
                "python_version": env.python_version,
                "install_cmd": env.install_cmd,
                "test_cmd": env.test_cmd,
            },
            "tests": {
                # Where each file under tests/ goes in the repository.
                "files": sorted(tests),
                # New tests that fail on the base commit and pass with the patch.
                "fail_to_pass": validation.fail_to_pass,
                # New tests that pass either way.
                "pass_to_pass": validation.pass_to_pass,
                # Existing tests that passed reliably before and must still
                # pass. The names are in evidence.json.
                "existing_count": len(env.baseline.stable_passing),
            },
        }
    )


def evidence(
    outcome: TaskOutcome,
    env: RepoEnv,
    settings: EngineSettings,
    models: dict[str, dict[str, Any]],
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Everything that shows why the task was accepted (ENG-31).

    `provenance` says where a package came from when it was not written by a
    run's author: an edit of an earlier package, say. It is recorded as given,
    under its own key, and is absent for a generated task. The caller must
    put nothing private in it: a package is shared.
    """
    validation = outcome.validation
    assert validation is not None
    baseline = env.baseline
    return {
        **({"provenance": provenance} if provenance else {}),
        "format_version": FORMAT_VERSION,
        "task_id": outcome.task_id,
        "accepted": validation.accepted,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "repository": repository_record(env),
        "environment": {
            "runner": env.runner,
            "image": env.image,
            "python_version": env.python_version,
            "install_cmd": env.install_cmd,
            "test_cmd": env.test_cmd,
        },
        "checks": [check.model_dump() for check in validation.checks],
        "commands": validation.commands,
        # How many times each state was tested.
        "repetitions": {
            "original_code_with_new_tests": 1,
            "patched_code_whole_suite": settings.validation_runs,
        },
        "tests": {
            "fail_to_pass": validation.fail_to_pass,
            "pass_to_pass": validation.pass_to_pass,
        },
        "baseline": {
            "runs": baseline.runs,
            "command": baseline.command,
            "reliably_passing": len(baseline.stable_passing),
            "failing": len(baseline.failing),
            "flaky": len(baseline.flaky),
            "reliably_passing_tests": baseline.stable_passing,
            "failing_tests": baseline.failing,
            "flaky_tests": baseline.flaky,
        },
        "attempts": outcome.attempts,
        "attempt_failures": outcome.attempt_failures,
        "change": {
            "files_changed": outcome.files_changed,
            "lines_changed": outcome.lines_changed,
            "max_similarity_to_another_task": outcome.max_similarity,
        },
        "models": {name: model_identity(info) for name, info in models.items()},
        "settings": settings_record(settings),
    }


def package_files(
    outcome: TaskOutcome,
    env: RepoEnv,
    settings: EngineSettings,
    models: dict[str, dict[str, Any]],
    provenance: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The package for an accepted task, as path within the package -> content.

    This is the package. `write_package` puts exactly these files on disk, and
    a caller that keeps packages somewhere else (a database) stores exactly
    these, so the two can never differ.

    Fails closed: raises `PackageError` unless the task was accepted and its
    recorded checks all passed, it has an id, a non-empty patch and at least
    one test file, and every test path is a test path inside the repository.
    """
    impl, validation = outcome.implementation, outcome.validation
    if not outcome.accepted or impl is None or validation is None:
        raise PackageError(f"{outcome.spec.title!r} was not accepted; nothing to write")
    if not validation.accepted:
        raise PackageError(
            f"{outcome.spec.title!r} is marked accepted but its checks did not all pass"
        )
    if not _TASK_ID.fullmatch(outcome.task_id):
        raise PackageError(f"task id {outcome.task_id!r} is not usable as a folder")
    if not validation.patch.strip():
        raise PackageError(f"{outcome.spec.title!r} has no reference patch")

    # Paths were normalised when the answer was planned; normalising again here
    # means this function is safe whatever it is handed.
    tests = {normalise(f.path): f.content for f in impl.test_files}
    not_tests = sorted(path for path in tests if not is_test_path(path))
    if not tests or not_tests:
        raise PackageError(
            f"{outcome.spec.title!r} has no test files"
            if not tests
            else f"not test files: {', '.join(not_tests)}"
        )

    files = {
        "instruction.md": impl.instruction.rstrip("\n") + "\n",
        "task.toml": _task_toml(outcome, env, tests),
        # Byte for byte the patch that built the validated after state.
        "solution/patch.diff": validation.patch,
        "evidence.json": json.dumps(
            evidence(outcome, env, settings, models, provenance), indent=2
        )
        + "\n",
    }
    if validation.setup_patch:
        # Byte for byte the patch that built the validated starting state.
        files[SETUP_PATCH] = validation.setup_patch
    for path, content in tests.items():
        files[f"tests/{path}"] = content
    return files


def write_package(
    run_dir: Path,
    outcome: TaskOutcome,
    env: RepoEnv,
    settings: EngineSettings,
    models: dict[str, dict[str, Any]],
) -> Path:
    """Write the package for an accepted task and return its folder.

    Fails closed as `package_files` does, writing nothing. The package is
    built in a temporary folder and renamed into place, so a half-written
    package is never left where a reader would take it for a finished one.
    """
    files = package_files(outcome, env, settings, models)

    final = run_dir / TASKS_DIR / outcome.task_id
    if final.exists():
        raise PackageError(f"a package already exists at {final}")
    partial = run_dir / TASKS_DIR / f".{outcome.task_id}.partial"
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir(parents=True)
    # Every path is one this module made, or a test path that was normalised
    # and checked when the files were put together.
    write_files(partial, files)

    partial.rename(final)
    logger.info("wrote %s", final)
    return final


# --- reading a package back ---------------------------------------------------


@dataclass(frozen=True)
class PackagedTask:
    """What re-validation needs from a package on disk."""

    task_id: str
    title: str
    # The repository address recorded in the package. May be empty.
    source: str
    base_commit: str
    python_version: str
    install_cmd: str
    test_cmd: str
    instruction: str
    patch: str
    # Repository-relative path -> content, for the task's test files.
    tests: dict[str, str]
    # The patch that makes the starting state from the base commit. Empty
    # unless this is a bug-fix task.
    setup_patch: str = ""


def read_package(folder: Path) -> PackagedTask:
    """Read a package written by `write_package`.

    Fails closed: raises `PackageError` if a file is missing or unreadable, a
    required field is absent or of the wrong type, a listed test file is not
    there, or a test path is unsafe or not a test path. A package is input
    from disk and is checked like any other data; its evidence file is not
    read at all, because re-validation must not rely on it.
    """
    try:
        task = tomllib.loads((folder / "task.toml").read_text(encoding="utf-8"))
        instruction = (folder / "instruction.md").read_text(encoding="utf-8")
        patch = (folder / "solution" / "patch.diff").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackageError(f"{folder} is not a readable task package: {exc}") from exc

    def text(table: str, key: str, required: bool = True) -> str:
        value = (
            task.get(table, {}).get(key) if isinstance(task.get(table), dict) else None
        )
        if isinstance(value, str) and (value.strip() or not required):
            return value
        if value is None and not required:
            return ""
        raise PackageError(
            f"{folder}/task.toml: [{table}] {key} is missing or not text"
        )

    # Only the documented location is accepted, so a package cannot name some
    # other file on disk as its setup patch.
    setup_name = text("repository", "setup_patch", required=False)
    if setup_name and setup_name != SETUP_PATCH:
        raise PackageError(
            f"{folder}/task.toml: setup_patch must be {SETUP_PATCH!r} if present"
        )
    setup_patch = ""
    if setup_name:
        try:
            setup_patch = (folder / SETUP_PATCH).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PackageError(
                f"{folder}: {SETUP_PATCH} cannot be read: {exc}"
            ) from exc
        if not setup_patch.strip():
            raise PackageError(f"{folder}: {SETUP_PATCH} is empty")

    files = (
        task.get("tests", {}).get("files")
        if isinstance(task.get("tests"), dict)
        else None
    )
    if (
        not isinstance(files, list)
        or not files
        or not all(isinstance(f, str) for f in files)
    ):
        raise PackageError(
            f"{folder}/task.toml: [tests] files must list the test files"
        )
    tests: dict[str, str] = {}
    for raw in files:
        path = normalise(raw)
        if not is_test_path(path):
            raise PackageError(f"{folder}/task.toml: {raw!r} is not a test file path")
        try:
            tests[path] = (folder / "tests" / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PackageError(
                f"{folder}: test file {path} cannot be read: {exc}"
            ) from exc

    return PackagedTask(
        task_id=text("task", "id"),
        title=text("task", "title"),
        source=text("repository", "source", required=False),
        base_commit=text("repository", "base_commit"),
        python_version=text("environment", "python_version"),
        install_cmd=text("environment", "install_cmd"),
        test_cmd=text("environment", "test_cmd"),
        instruction=instruction,
        patch=patch,
        tests=tests,
        setup_patch=setup_patch,
    )
