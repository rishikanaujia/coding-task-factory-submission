"""Tests for the path rules every model-supplied path goes through."""

from __future__ import annotations

from pathlib import Path

import pytest

from task_factory.engine.errors import UnsafePathError
from task_factory.engine.paths import is_test_path, normalise, write_files


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_cart.py",
        "tests/helpers.py",
        "tests/test_itsdangerous/test_signer.py",
        "src/pkg/test_thing.py",
        "src/pkg/thing_test.py",
        "conftest.py",
        "testing/util.py",
    ],
)
def test_test_code_is_recognised(path: str):
    """By name (test_*, *_test, conftest) or by sitting under a tests folder."""
    assert is_test_path(path)


@pytest.mark.parametrize(
    "path", ["src/shop/cart.py", "shop/testing.py", "latest.py", "src/contest.py"]
)
def test_source_code_is_not_mistaken_for_tests(path: str):
    """A name that merely contains "test" is not a test file."""
    assert not is_test_path(path)


@pytest.mark.parametrize(
    ("given", "clean"),
    [
        ("src/shop/cart.py", "src/shop/cart.py"),
        ("./src/shop/cart.py", "src/shop/cart.py"),
        ("src\\shop\\cart.py", "src/shop/cart.py"),
        ("src//shop/./cart.py", "src/shop/cart.py"),
    ],
)
def test_normalise_cleans_a_relative_path(given: str, clean: str):
    """Harmless variations of the same path come out identical."""
    assert normalise(given) == clean


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "../outside.py",
        "src/../../outside.py",
        "..\\outside.py",
        ".git/config",
        "",
        ".",
    ],
)
def test_normalise_refuses_a_path_that_leaves_the_repository(path: str):
    """A model's path is data: absolute, climbing out, or inside .git is refused."""
    with pytest.raises(UnsafePathError):
        normalise(path)


def test_write_files_creates_folders_and_writes_content(tmp_path: Path):
    """New files may sit in folders that do not exist yet."""
    write_files(tmp_path, {"a/b/c.py": "x = 1\n", "top.py": "y = 2\n"})

    assert (tmp_path / "a/b/c.py").read_text() == "x = 1\n"
    assert (tmp_path / "top.py").read_text() == "y = 2\n"


def test_write_files_refuses_to_write_outside_the_root(tmp_path: Path):
    """The last line of defence: nothing is written for an unsafe path."""
    root = tmp_path / "repo"
    root.mkdir()

    with pytest.raises(UnsafePathError):
        write_files(root, {"../escaped.py": "x = 1\n"})

    assert not (tmp_path / "escaped.py").exists()
