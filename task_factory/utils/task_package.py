"""Reading and handing out a stored task package.

A package is kept as a mapping of path -> content: exactly the files the
engine writes to disk for an accepted task (docs/reference/task-package.md).
The platform stores that mapping, shows parts of it on a task's page, and
gives it out as a zip (docs/PLATFORM_SLICES.md, P4).

This module does not generate or validate a task. It checks that a stored
package has the shape of one, and that nothing in it could harm whoever
unpacks it, and it fails closed: a damaged package is an error, never a
partial page or a partial download.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

INSTRUCTION = "instruction.md"
TASK_TOML = "task.toml"
PATCH = "solution/patch.diff"
SETUP_PATCH = "setup/bug.diff"
EVIDENCE = "evidence.json"
TESTS_DIR = "tests/"

# Files every package has. `setup/bug.diff` is there only for a bug-fix task.
REQUIRED = (INSTRUCTION, TASK_TOML, PATCH, EVIDENCE)

# The time given to every file in a zip. Zip cannot hold a date before 1980.
# A fixed time, with a fixed order of files, is what makes the same package
# download as the same bytes every time.
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
# An ordinary file, readable by all and writable by its owner.
_ZIP_MODE = 0o100644 << 16
# Scripts a download holds that are run as they are (a Harbor task's
# solve.sh and test.sh).
_ZIP_EXECUTABLE_MODE = 0o100755 << 16


class PackageInvalid(ValueError):
    """The stored package is not a usable package. The message says what is
    wrong, without quoting any of the package's content.
    """


def safe_path(path: object) -> str:
    """`path` if it is safe to write under a folder, or `PackageInvalid`.

    Refused: anything that is not text, an empty path, a backslash or a
    control character, an absolute path, a drive letter, and any part that is
    empty, `.` or `..`. A zip holding such a path could write outside the
    folder it is unpacked in.
    """
    if not isinstance(path, str) or not path:
        raise PackageInvalid("a file in the package has no usable path")
    if "\\" in path or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
        raise PackageInvalid("a path in the package has characters that are refused")
    parts = PurePosixPath(path).parts
    if (
        path.startswith("/")
        or path.endswith("/")
        or "//" in path
        or ":" in parts[0]
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise PackageInvalid("a path in the package leads outside the package")
    return path


def check_files(files: object) -> dict[str, str]:
    """The package's files, if they make a package; otherwise `PackageInvalid`.

    Every path must be safe and every content text; the files every package
    has must be there, with a requirement and a patch that are not empty and
    evidence that can be read; and there must be at least one test file.

    The page and the download both go through here, so a package is never
    refused by one and handed out by the other.
    """
    if not isinstance(files, Mapping) or not files:
        raise PackageInvalid("the task has no stored package")
    checked: dict[str, str] = {}
    for path, content in files.items():
        if not isinstance(content, str):
            raise PackageInvalid("a file in the package is not text")
        checked[safe_path(path)] = content
    missing = [name for name in REQUIRED if name not in checked]
    if missing:
        raise PackageInvalid("the package is missing " + ", ".join(missing))
    if not checked[INSTRUCTION].strip() or not checked[PATCH].strip():
        raise PackageInvalid("the package's requirement or patch is empty")
    if not any(path.startswith(TESTS_DIR) for path in checked):
        raise PackageInvalid("the package has no test files")
    _evidence(checked)
    return checked


def _evidence(checked: Mapping[str, str]) -> dict[str, Any]:
    """The package's evidence as a record, or `PackageInvalid`."""
    try:
        evidence = json.loads(checked[EVIDENCE])
    except json.JSONDecodeError:
        raise PackageInvalid("the package's evidence cannot be read") from None
    if not isinstance(evidence, dict):
        raise PackageInvalid("the package's evidence is not a record")
    return evidence


@dataclass(frozen=True)
class PackageView:
    """The parts of a package a task's page shows."""

    instruction: str
    patch: str
    # Empty unless this is a bug-fix task.
    setup_patch: str
    # Repository-relative path -> content.
    tests: dict[str, str]
    # The recorded evidence, without the long lists of existing test names.
    evidence: dict[str, Any] = field(default_factory=dict)


def read(files: object) -> PackageView:
    """The package as its page shows it. Raises `PackageInvalid`."""
    checked = check_files(files)
    evidence = _evidence(checked)
    baseline = evidence.get("baseline")
    if isinstance(baseline, dict):
        # Thousands of names for a large repository. The page shows counts.
        evidence["baseline"] = {
            key: value for key, value in baseline.items() if not key.endswith("_tests")
        }
    return PackageView(
        instruction=checked[INSTRUCTION],
        patch=checked[PATCH],
        setup_patch=checked.get(SETUP_PATCH, ""),
        tests={
            path[len(TESTS_DIR) :]: content
            for path, content in sorted(checked.items())
            if path.startswith(TESTS_DIR)
        },
        evidence=evidence,
    )


def _write(
    archive: zipfile.ZipFile, name: str, content: str, executable: bool = False
) -> None:
    info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = _ZIP_EXECUTABLE_MODE if executable else _ZIP_MODE
    archive.writestr(info, content.encode("utf-8"))


# A file at the top of a download that left parts out, saying so.
NOTE_FILE = "LEFT-OUT.md"


def without(files: Mapping[str, str], settings: Mapping[str, Any]) -> dict[str, str]:
    """A checked package with the parts a workspace's export settings leave
    out (docs/PLATFORM_SLICES.md, P16). What is stored is not changed: this
    is done when a download is built.

    The evidence goes whenever the reference patch does, because it can show
    a solver's patch and how the reference change was judged. A bug-fix
    task keeps its setup patch: the task cannot be started without it.
    """
    kept = dict(files)
    if not settings["include_patch"]:
        kept.pop(PATCH, None)
    if not settings["include_patch"] or not settings["include_evidence"]:
        kept.pop(EVIDENCE, None)
    elif not settings["include_models"]:
        evidence = _evidence(files)
        evidence.pop("models", None)
        evidence.pop("settings", None)
        kept[EVIDENCE] = json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    return kept


def left_out_note(parts: Iterable[str]) -> str:
    """What the note in a download that left parts out says."""
    listed = "\n".join(f"- the {part}" for part in parts)
    return (
        "# Parts were left out of this download\n\n"
        "By this workspace's export settings, each task here is without:\n\n"
        f"{listed}\n\n"
        "What is here is therefore not a whole task package: "
        "`task-factory validate` needs the reference patch and the evidence. "
        "The tasks themselves are stored whole.\n"
    )


def zip_packages(
    packages: Iterable[tuple[str, object]],
    extra: Mapping[str, str] | None = None,
    settings: Mapping[str, Any] | None = None,
    parts: Iterable[str] = (),
) -> bytes:
    """A zip of several packages, each in its own folder.

    `packages` is (folder, files). A folder is a safe relative path; an empty
    one puts the files at the top, for a single package. Two packages may not
    share a folder. Files are written unchanged and in a fixed order with a
    fixed time, so the same input always gives the same bytes.

    Raises `PackageInvalid`, producing nothing, if any package is not usable.
    """
    entries: dict[str, str] = {}
    folders: set[str] = set()
    for folder, files in packages:
        if folder:
            safe_path(folder)
        if folder in folders:
            raise PackageInvalid("two tasks would be written to the same folder")
        folders.add(folder)
        # Checked whole first: a package that cannot be read is refused
        # whatever would have been left out of it.
        checked = check_files(files)
        if settings is not None:
            checked = without(checked, settings)
        for path, content in checked.items():
            entries[f"{folder}/{path}" if folder else path] = content
    if not entries:
        raise PackageInvalid("there is nothing to download")
    parts = list(parts)
    if parts:
        entries[NOTE_FILE] = left_out_note(parts)
    # Files that are about the download as a whole, at the top: a list of
    # what is in it, say. They may not take a package's place.
    for path, content in (extra or {}).items():
        if safe_path(path) in entries or "/" in path:
            raise PackageInvalid("a file about the download has a package's path")
        entries[path] = content

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(entries):
            _write(archive, name, entries[name])
    return buffer.getvalue()


def zip_files(entries: Mapping[str, str], executable: Iterable[str] = ()) -> bytes:
    """A zip of these files, written as every download here is: in a fixed
    order with a fixed time, so the same input always gives the same bytes.
    The files named in `executable` are marked as programs.
    """
    run = set(executable)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(entries):
            _write(archive, safe_path(name), entries[name], name in run)
    return buffer.getvalue()


def zip_package(
    files: object,
    settings: Mapping[str, Any] | None = None,
    parts: Iterable[str] = (),
) -> bytes:
    """A zip of one package, its files at the top."""
    return zip_packages([("", files)], settings=settings, parts=parts)


# A test's name, as it is written in a test file.
_TEST_NAME = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test\w*)", re.MULTILINE)


def search_parts(files: object) -> tuple[str, str]:
    """What search looks for in a package: (the requirement, the names of
    its tests one to a line). The names are the test files' paths and the
    test functions in them.

    Never raises: a package that is not the expected shape has nothing to
    find, and that must not stop a task from being stored.
    """
    if not isinstance(files, Mapping):
        return "", ""
    requirement = files.get(INSTRUCTION)
    names: list[str] = []
    for path in sorted(key for key in files if isinstance(key, str)):
        content = files[path]
        if path.startswith(TESTS_DIR) and isinstance(content, str):
            names.append(path.removeprefix(TESTS_DIR))
            names.extend(_TEST_NAME.findall(content))
    return (requirement if isinstance(requirement, str) else ""), "\n".join(names)
