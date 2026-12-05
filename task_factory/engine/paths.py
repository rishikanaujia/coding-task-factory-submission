"""Path rules shared by the stages: what counts as a test file, and safe writes.

Every path that comes from a model passes through `normalise` before it is
read, written or compared. A model's output is data to be checked.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from task_factory.engine.errors import UnsafePathError

# Folder names that mark everything beneath them as test code.
TEST_DIR_NAMES = frozenset({"test", "tests", "testing"})


def is_test_path(path: str) -> bool:
    """Whether a repository-relative path is test code, by pytest's conventions."""
    p = PurePosixPath(path)
    name = p.name
    if name == "conftest.py" or name.startswith("test_") or name.endswith("_test.py"):
        return True
    return any(part in TEST_DIR_NAMES for part in p.parts[:-1])


def normalise(path: str) -> str:
    """A clean repository-relative path.

    Raises `UnsafePathError` for an empty path, an absolute one, one that climbs
    out with `..`, or one inside `.git`. Backslashes are treated as separators so
    a Windows-style path cannot slip through as a single odd file name.
    """
    p = PurePosixPath(path.replace("\\", "/"))
    parts = [part for part in p.parts if part != "."]
    if not parts or p.is_absolute() or ".." in parts or parts[0] == ".git":
        raise UnsafePathError(f"path is not inside the repository: {path!r}")
    return str(PurePosixPath(*parts))


def write_files(root: Path, files: dict[str, str]) -> None:
    """Write `files` (repository-relative path to content) under `root`.

    Each path is normalised first, so nothing can be written outside `root`.
    """
    for rel, content in files.items():
        target = root / normalise(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
