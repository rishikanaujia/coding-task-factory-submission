"""Tests for the repository summary and for what an agent is shown of a file."""

from __future__ import annotations

from pathlib import Path

from task_factory.engine.stages.repomap import (
    build_repo_map,
    extract_definitions,
    outline,
    render_file,
    source_files,
)

MODULE = """\
import os


def top(a, b):
    return a + b


class Cart:
    def __init__(self):
        self.items = []

    @property
    def size(self):
        return len(self.items)

    def _private(self):
        return None

    def total(self):
        return sum(self.items)
"""


def test_outline_lists_functions_classes_and_public_methods():
    """Private methods are left out; __init__ is kept, with its parameters,
    because it shows what the class can already be given.
    """
    assert outline(MODULE) == ["def top(a, b)", "class Cart: __init__(), size, total"]


def test_outline_of_a_file_that_does_not_parse_says_so():
    """A syntax error in one file must not stop the map being built."""
    assert outline("def broken(:\n") == ["(could not be parsed)"]


def test_source_and_test_files_are_separated(shop_repo: Path):
    """Only tracked Python files, split by the path rules."""
    sources, tests = source_files(shop_repo)

    assert sources == ["src/shop/__init__.py", "src/shop/cart.py"]
    assert tests == ["tests/test_cart.py"]


def test_the_map_names_sources_with_outlines_and_lists_tests(shop_repo: Path):
    """What the task designer sees: README, each source file, existing tests."""
    text = build_repo_map(shop_repo)

    assert "A tiny shopping cart." in text
    assert "src/shop/cart.py (4 lines)\n    def total(prices)" in text
    assert "## Existing test files\ntests/test_cart.py" in text


def test_definitions_are_extracted_exactly_including_decorators():
    """The text must match the file character for character, because edits are
    matched against it.
    """
    found = dict(extract_definitions(MODULE, ["top", "Cart.size", "Cart.total"]))

    assert found["top"] == "def top(a, b):\n    return a + b\n"
    assert found["Cart.size"] == (
        "    @property\n    def size(self):\n        return len(self.items)\n"
    )
    assert found["Cart.total"] in MODULE
    assert all(text in MODULE for text in found.values())


def test_unknown_definitions_are_skipped():
    """The designer may name something that does not exist; that is not an error."""
    assert extract_definitions(MODULE, ["missing", "Cart.missing", "top.x"]) == []


def test_a_small_file_is_shown_whole(shop_repo: Path):
    """Under the limit, the author sees everything."""
    text = render_file(shop_repo, "src/shop/cart.py", [], limit=10_000)

    assert text.startswith("=== src/shop/cart.py ===\n")
    assert "return sum(prices)" in text


def test_a_large_file_is_shown_as_an_outline_plus_named_definitions(
    make_repo,
):
    """ENG-41: above the limit the author sees the outline and only the
    definitions named for the task, and is told the file is not shown in full.
    """
    repo = make_repo({"big.py": MODULE})

    text = render_file(repo, "big.py", ["Cart.total"], limit=50)

    assert "too large to show in full" in text
    assert "class Cart: __init__(), size, total" in text
    assert "--- Cart.total ---\n    def total(self):" in text
    assert "def _private" not in text
    assert "You may only edit text shown above" in text


def test_a_large_file_with_no_matching_definitions_says_so(make_repo):
    """Better to tell the author than to show an outline and nothing to edit."""
    repo = make_repo({"big.py": MODULE})

    text = render_file(repo, "big.py", ["nothing_here"], limit=50)

    assert "None of the definitions named for this task were found" in text


def test_outline_shows_what_functions_and_constructors_already_accept():
    """Seen on the first run against click: the designer proposed adding
    `case_sensitive` to a class whose constructor already takes it, because the
    map listed `__init__` without parameters. Every kind of parameter is shown;
    `self` is not.
    """
    source = (
        "class Choice:\n"
        "    def __init__(self, choices, case_sensitive=True, *, strict=0, **extra):\n"
        "        pass\n"
        "    def convert(self, value, param, ctx):\n"
        "        pass\n"
        "    @classmethod\n"
        "    def build(cls, raw):\n"
        "        pass\n"
        "def echo(message=None, /, file=None, *objects, nl=True):\n"
        "    pass\n"
    )

    assert outline(source) == [
        "class Choice: __init__(choices, case_sensitive, strict, **extra), convert, "
        "build",
        "def echo(message, file, *objects, nl)",
    ]


def test_outline_lists_an_overloaded_function_once():
    """Typing overloads repeat a signature several times; the map is paid for
    in tokens on every run.
    """
    source = (
        "from typing import overload\n"
        "@overload\n"
        "def convert(ty, default): ...\n"
        "@overload\n"
        "def convert(ty, default): ...\n"
        "def convert(ty, default):\n"
        "    return ty\n"
        "def other(): ...\n"
        "def convert(ty, default): ...\n"
    )

    assert outline(source) == [
        "def convert(ty, default)",
        "def other()",
        "def convert(ty, default)",
    ]
