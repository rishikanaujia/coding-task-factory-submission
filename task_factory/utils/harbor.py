"""Tasks as Harbor tasks (docs/reference/task-package.md, "As a Harbor task";
docs/SRS.md, TSK-14).

Harbor (https://pypi.org/project/harbor/, version 0.25) runs an agent on a
task inside a container and scores the result. It is the format the Innodata
hackathon grades: `harbor run -a nop` must score 0 and `harbor run -a oracle`
must score 1.

One Harbor task is built from one stored package, and from nothing else: the
requirement unchanged, the validated patch byte for byte, the new tests, and
test names as they were validated. The container clones the repository at the
base commit, because a package never holds the repository's code. Grading is
done by `utils/harbor_grade.py`, whose text is copied into the task.

A task that cannot be written faithfully is left out with the reason, never
bent to fit: a bug-fix task, a task whose patch changes a file the grader
puts back, and a task whose repository the container could not clone.

Plain code: no model, no network, and nothing here knows about users,
workspaces or the database.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import tempfile
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from task_factory.utils import harbor_grade, task_package
from task_factory.utils.task_package import PackageInvalid

HARBOR_VERSION = "0.25"
# The download format's name, as the API and the export settings write it.
FORMAT = "harbor"
NO_LICENSE = "not recorded"

# Where things are inside the task's container.
APP_DIR = "/app"
STATE_DIR = "/opt/task"
AGENT_USER = "agent"

# Paths inside a Harbor task folder.
INSTRUCTION = "instruction.md"
TASK_TOML = "task.toml"
DOCKERFILE = "environment/Dockerfile"
ENV_GRADER = "environment/grade.py"
PATCH = "solution/patch.diff"
SOLVE = "solution/solve.sh"
TEST_SH = "tests/test.sh"
GRADER = "tests/grade.py"
FAIL_TO_PASS = "tests/fail_to_pass.json"
PASS_TO_PASS = "tests/pass_to_pass.json"
NEW_TESTS_DIR = "tests/files/"
MANIFEST = "manifest.json"

# Scripts Harbor runs; written executable.
EXECUTABLE = frozenset({SOLVE, TEST_SH})

# Long enough to build a repository's dependencies, including ones that
# compile C extensions (the engine's own image allows the same packages).
BUILD_TIMEOUT_S = 1800.0
# One full run of the suite; the slowest repository in the yield experiment
# took about 40 minutes for three tasks, several runs each.
VERIFIER_TIMEOUT_S = 1800.0
AGENT_TIMEOUT_S = 3600.0

BUG_FIX_LEFT_OUT = (
    "A bug-fix task starts from the base commit with a planted defect, and "
    "Harbor's task starts from the base commit itself. The hackathon also "
    "accepts only feature work."
)
TOUCHES_TESTS_LEFT_OUT = (
    "Its reference patch changes a file the grader puts back as it was at the "
    "base commit (a test file, a file in a tests folder, or conftest.py), so "
    "the reference solution would not be graded as it was validated."
)
PATCH_LEFT_OUT = (
    "This workspace's export settings leave out the reference patch, and a "
    "Harbor task without its solution cannot be checked with Harbor's oracle "
    "agent. An owner can change this in Settings, Export formats."
)
NOT_CLONABLE_LEFT_OUT = (
    "Its repository is not recorded as an http or https address, so the "
    "task's container could not clone it."
)

# The engine's test image (task_factory/engine/runner/docker.py), with the
# repository cloned instead of copied, the grader's snapshot taken before
# anyone touches it, and an ordinary user for the agent. A test in
# task_factory/tests holds the shared lines to the engine's.
_DOCKERFILE = """\
FROM python:{python_version}-slim
# git: many projects compute their version from it, and some tests call it.
# build-essential: needed by dependencies that compile C extensions.
# less: the pager some test suites page output through (click's does).
RUN apt-get update \\
    && apt-get install -y --no-install-recommends git build-essential less \\
    && rm -rf /var/lib/apt/lists/* \\
    && git config --system --add safe.directory '*'
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PIP_ROOT_USER_ACTION=ignore \\
    PYTHONDONTWRITEBYTECODE=1
# {repository} at {base_commit}.
RUN git clone --quiet {source} {app} \\
    && git -C {app} checkout --quiet --detach {base_commit}
WORKDIR {app}
RUN {install_cmd}
# What the grader needs from the untouched repository, where the agent
# cannot change it.
COPY grade.py {state}/grade.py
RUN python {state}/grade.py snapshot --repo {app} --out {state} \\
    && chmod -R go-w {state}
RUN useradd --create-home {user} && chown -R {user}:{user} {app}
"""

_SOLVE = """\
#!/bin/bash
# The reference solution: the validated patch, applied as it is.
set -euo pipefail
cd {app}
git apply --verbose "$(dirname "$0")/patch.diff"
"""

_TEST_SH = """\
#!/bin/bash
# Grades the repository in {app}; writes /logs/verifier/reward.txt.
# Reward: 0 if any test that passed at baseline fails, otherwise the share of
# the new tests that pass. If grading cannot finish, no reward is written.
set -uo pipefail
mkdir -p /logs/verifier
exec python /tests/grade.py grade \\
    --repo {app} \\
    --state {state} \\
    --new-tests /tests/files \\
    --fail-to-pass /tests/fail_to_pass.json \\
    --pass-to-pass /tests/pass_to_pass.json \\
    --test-cmd {test_cmd} \\
    --report /tmp/task-grade/junit.xml \\
    --details /logs/verifier/results.json \\
    --reward /logs/verifier/reward.txt
"""

# The paths a unified diff names: both sides of a `diff --git` line (a rename
# names two), the `---` and `+++` lines, and Git's rename and copy lines.
_DIFF_PATHS = (
    re.compile(r"^diff --git a/(\S+) b/(\S+)", re.MULTILINE),
    re.compile(r"^(?:--- a/|\+\+\+ b/)(\S+)", re.MULTILINE),
    re.compile(r"^(?:rename|copy) (?:from|to) (\S+)", re.MULTILINE),
)


class LeftOut(Exception):
    """The task cannot be written as a Harbor task. The message says why, and
    is written to be shown.
    """


def _table(toml: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = toml.get(name)
    return value if isinstance(value, dict) else {}


def _text(table: Mapping[str, Any], key: str, what: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackageInvalid(f"the package does not say its {what}")
    return value


def _names(value: object, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise PackageInvalid(f"the package's {what} cannot be read")
    return list(value)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "task"


def patched_paths(patch: str) -> set[str]:
    """Every repository path a patch names, before or after the change."""
    return {
        path
        for pattern in _DIFF_PATHS
        for match in pattern.finditer(patch)
        for path in match.groups()
    }


def public_address(source: str) -> str:
    """The address the task's container clones, with anything before an `@`
    dropped, so a credential never reaches a task. Raises `LeftOut` for an
    address that is not http or https: a local path, or one that would need
    a key.
    """
    parts = urlsplit(source)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LeftOut(NOT_CLONABLE_LEFT_OUT)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path}"


def _toml_string(value: str) -> str:
    # JSON string escaping is valid TOML basic-string escaping.
    return json.dumps(value, ensure_ascii=False)


def _task_toml(
    name: str,
    title: str,
    metadata: Mapping[str, str],
) -> str:
    lines = [
        'schema_version = "1.4"',
        "",
        "[task]",
        f"name = {_toml_string(name)}",
        'version = "1.0.0"',
        f"description = {_toml_string(title)}",
        "",
        "[metadata]",
        *(f"{key} = {_toml_string(value)}" for key, value in metadata.items()),
        "",
        "[verifier]",
        f"timeout_sec = {VERIFIER_TIMEOUT_S}",
        # Grading runs in the agent's container, as root, after the agent:
        # a second container would have to install the repository again.
        # test.sh puts back everything the agent could use to steer it.
        'environment_mode = "shared"',
        "",
        "[agent]",
        f"timeout_sec = {AGENT_TIMEOUT_S}",
        f"user = {_toml_string(AGENT_USER)}",
        "",
        "[environment]",
        f"build_timeout_sec = {BUILD_TIMEOUT_S}",
        'os = "linux"',
        "",
    ]
    return "\n".join(lines)


def task_files(files: object, license: str | None = None) -> tuple[str, dict[str, str]]:
    """(folder name, path -> content) of the Harbor task for a stored package.

    Raises `PackageInvalid` if the package cannot be used, and `LeftOut` if
    it cannot be written as a Harbor task.
    """
    checked = task_package.check_files(files)
    if task_package.SETUP_PATCH in checked:
        raise LeftOut(BUG_FIX_LEFT_OUT)
    try:
        toml = tomllib.loads(checked[task_package.TASK_TOML])
        evidence = json.loads(checked[task_package.EVIDENCE])
    except (tomllib.TOMLDecodeError, json.JSONDecodeError):
        raise PackageInvalid("the package's task file cannot be read") from None
    task = _table(toml, "task")
    repository = _table(toml, "repository")
    environment = _table(toml, "environment")
    tests = _table(toml, "tests")
    if task.get("type") == "bug_fix":
        raise LeftOut(BUG_FIX_LEFT_OUT)
    baseline = evidence.get("baseline") if isinstance(evidence, dict) else None
    if not isinstance(baseline, dict):
        raise PackageInvalid("the package's evidence has no baseline")

    patch = checked[task_package.PATCH]
    if any(harbor_grade.is_protected(path) for path in patched_paths(patch)):
        raise LeftOut(TOUCHES_TESTS_LEFT_OUT)
    source = public_address(_text(repository, "source", "repository"))

    task_id = _text(task, "id", "task id")
    base_commit = _text(repository, "base_commit", "base commit")
    if not re.fullmatch(r"[0-9a-f]{40}", base_commit):
        raise PackageInvalid("the package's base commit is not a full commit hash")
    python_version = _text(environment, "python_version", "Python version")
    if not re.fullmatch(r"\d+(\.\d+){0,2}", python_version):
        raise PackageInvalid("the package's Python version cannot be used")
    install_cmd = _text(environment, "install_cmd", "install command")
    test_cmd = _text(environment, "test_cmd", "test command")

    fail_to_pass = _names(tests.get("fail_to_pass"), "fail-to-pass tests")
    if not fail_to_pass:
        raise PackageInvalid("the package names no test that must start to pass")
    # As the SWE-bench export: the existing tests that passed reliably at
    # baseline, and new tests that pass either way. Each once, in order.
    pass_to_pass = sorted(
        {
            *_names(tests.get("pass_to_pass", []), "pass-to-pass tests"),
            *_names(baseline.get("reliably_passing_tests", []), "baseline tests"),
        }
        - set(fail_to_pass)
    )

    repo_name = str(repository.get("name") or "") or urlsplit(source).path.rstrip(
        "/"
    ).rsplit("/", 1)[-1].removesuffix(".git")
    folder = _slug(task_id)
    metadata = {
        "repository": source,
        "base_commit": base_commit,
        "license": license.strip() if license and license.strip() else NO_LICENSE,
        "task_id": task_id,
        "title": str(task.get("title") or ""),
        "type": str(task.get("type") or ""),
        "size": str(task.get("size") or ""),
        "area": str(task.get("area") or ""),
        "language": "python",
        "test_runner": "pytest",
        "test_cmd": test_cmd,
        "test_id_format": "junit: <classname>::<name>",
        "made_by": "Task Factory",
    }
    out = {
        INSTRUCTION: checked[task_package.INSTRUCTION],
        TASK_TOML: _task_toml(
            f"task-factory/{_slug(repo_name)}-{folder}",
            str(task.get("title") or task_id),
            metadata,
        ),
        DOCKERFILE: _DOCKERFILE.format(
            python_version=python_version,
            repository=_slug(repo_name),
            source=shlex.quote(source),
            base_commit=base_commit,
            app=APP_DIR,
            install_cmd=install_cmd,
            state=STATE_DIR,
            user=AGENT_USER,
        ),
        ENV_GRADER: grader_text(),
        PATCH: patch,
        SOLVE: _SOLVE.format(app=APP_DIR),
        TEST_SH: _TEST_SH.format(
            app=APP_DIR, state=STATE_DIR, test_cmd=shlex.quote(test_cmd)
        ),
        GRADER: grader_text(),
        FAIL_TO_PASS: json.dumps(fail_to_pass, indent=1, ensure_ascii=False) + "\n",
        PASS_TO_PASS: json.dumps(pass_to_pass, indent=1, ensure_ascii=False) + "\n",
    }
    for path, content in checked.items():
        if path.startswith(task_package.TESTS_DIR):
            out[NEW_TESTS_DIR + path[len(task_package.TESTS_DIR) :]] = content
    return folder, out


def grader_text() -> str:
    """The grader's source, as copied into every task."""
    return Path(harbor_grade.__file__).read_text(encoding="utf-8")


def write_task(out_dir: Path, folder: str, files: Mapping[str, str]) -> Path:
    """Write one task under `out_dir`. Refuses to overwrite: an existing folder
    raises `FileExistsError`. Written to a temporary folder and renamed, so a
    task folder is always complete.
    """
    final = out_dir / task_package.safe_path(folder)
    if final.exists():
        raise FileExistsError(f"{final} already exists")
    out_dir.mkdir(parents=True, exist_ok=True)
    partial = Path(tempfile.mkdtemp(prefix=f".{folder}-", dir=out_dir))
    try:
        for path, content in files.items():
            target = partial / task_package.safe_path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="")
            target.chmod(0o755 if path in EXECUTABLE else 0o644)
        partial.chmod(0o755)
        partial.rename(final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return final


def read_folder(folder: Path) -> dict[str, str]:
    """A package folder on disk as path -> content. Raises `PackageInvalid` if
    a file is not text, or is a link (which could lead outside the folder).
    """
    files: dict[str, str] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise PackageInvalid("the package holds a link")
        if not path.is_file():
            continue
        try:
            files[path.relative_to(folder).as_posix()] = path.read_text(
                encoding="utf-8"
            )
        except (OSError, UnicodeDecodeError):
            raise PackageInvalid("a file in the package cannot be read") from None
    return files


def export(
    packages: Iterable[Path], out_dir: Path, license: str | None = None
) -> dict[str, Any]:
    """Write a Harbor task for each package folder, and a manifest.

    Returns the manifest. A package that cannot be written as a Harbor task
    is listed with the reason; a package that cannot be read at all raises
    `PackageInvalid` before anything is written, so an export is never
    silently partial.
    """
    built: list[tuple[Path, str, dict[str, str]]] = []
    left_out: list[dict[str, str]] = []
    for package in packages:
        try:
            folder, files = task_files(read_folder(package), license)
        except LeftOut as reason:
            left_out.append({"package": package.name, "reason": str(reason)})
            continue
        except PackageInvalid as exc:
            raise PackageInvalid(f"{package}: {exc}") from None
        built.append((package, folder, files))
    folders = [folder for _, folder, _ in built]
    if len(set(folders)) != len(folders):
        raise PackageInvalid("two packages would be written to the same folder")
    # Checked before anything is written, so a refused export leaves nothing.
    for existing in [MANIFEST, *folders]:
        if (out_dir / existing).exists():
            raise FileExistsError(f"{out_dir / existing} already exists")
    written = []
    for package, folder, files in built:
        write_task(out_dir, folder, files)
        written.append({"package": package.name, "task": folder})
    manifest = {
        "format": f"Harbor {HARBOR_VERSION} tasks",
        "license": license.strip() if license and license.strip() else NO_LICENSE,
        "tasks": written,
        "left_out": left_out,
    }
    # Also when every task was left out: the manifest is what says why.
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / MANIFEST).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return manifest


@dataclass(frozen=True)
class Item:
    """One task to download as a Harbor task: its stored package, and the
    licence its repository is recorded with (None if none is).
    """

    task_id: str
    title: str
    files: object
    license: str | None = None


def zip_tasks(items: Iterable[Item], about: Mapping[str, Any]) -> bytes:
    """A zip of a Harbor task folder for each item, and a manifest: what
    `export` writes to disk, as one download. Each task is built by
    `task_files`, the function the command line uses, so the two give the
    same files.

    `about` is put in the manifest as it is. A task that cannot be written as
    a Harbor task is left out and listed with the reason. Fails closed:
    raises `PackageInvalid`, producing nothing, if any package cannot be
    read, and `LeftOut` if every task was left out, so a download is never
    silently partial and never empty.
    """
    entries: dict[str, str] = {}
    executable: list[str] = []
    written: list[dict[str, str]] = []
    left_out: list[dict[str, str]] = []
    for item in items:
        try:
            folder, files = task_files(item.files, item.license)
        except LeftOut as reason:
            left_out.append(
                {"task_id": item.task_id, "title": item.title, "reason": str(reason)}
            )
            continue
        if any(entry["folder"] == folder for entry in written):
            raise PackageInvalid("two tasks would be written to the same folder")
        for path, content in files.items():
            entries[f"{folder}/{path}"] = content
            if path in EXECUTABLE:
                executable.append(f"{folder}/{path}")
        written.append(
            {
                "folder": folder,
                "task_id": item.task_id,
                "title": item.title,
                "license": (item.license or "").strip() or NO_LICENSE,
            }
        )
    if not written:
        raise LeftOut(left_out[0]["reason"] if left_out else "there are no tasks")
    manifest = {
        **about,
        "format": f"Harbor {HARBOR_VERSION} tasks",
        "tasks": written,
        "left_out": left_out,
    }
    entries[MANIFEST] = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    return task_package.zip_files(entries, executable)
