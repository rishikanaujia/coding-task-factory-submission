"""Stage 2: summarise the codebase, and show parts of it to the agents.

Two jobs:

- `build_repo_map` gives the task designer an overview: every source file with
  its functions and classes, and the existing test files.
- `render_file` decides how much of one file the task author sees. A file up to
  a size limit is shown whole; a larger one is shown as an outline plus the
  full text of the definitions named for the task (ENG-41).
"""

from __future__ import annotations

import ast
from pathlib import Path

from task_factory.engine import gitutil
from task_factory.engine.paths import is_test_path

# Past this many source files the map lists the rest by path only, to keep the
# designer's prompt a readable size on a large repository.
MAX_OUTLINED_FILES = 300

README_NAMES = ("README.md", "README.rst", "README.txt", "README")
# The start of a README says what the project is; the rest is usually install
# and contribution detail the designer does not need.
README_CHARS = 4000


def source_files(repo: Path) -> tuple[list[str], list[str]]:
    """Tracked Python files, split into (source, tests)."""
    python = [f for f in gitutil.tracked_files(repo) if f.endswith(".py")]
    return (
        [f for f in python if not is_test_path(f)],
        [f for f in python if is_test_path(f)],
    )


def _parameters(node: ast.FunctionDef | ast.AsyncFunctionDef, method: bool) -> str:
    """Parameter names of a function, in order, without `self` for a method."""
    args = node.args
    names = [a.arg for a in [*args.posonlyargs, *args.args]]
    if method and names and names[0] in ("self", "cls"):
        names = names[1:]
    if args.vararg:
        names.append(f"*{args.vararg.arg}")
    names += [a.arg for a in args.kwonlyargs]
    if args.kwarg:
        names.append(f"**{args.kwarg.arg}")
    return ", ".join(names)


def outline(source: str) -> list[str]:
    """Top-level functions and classes of a Python file, with public methods.

    Functions and constructors are shown with their parameter names. The task
    designer works from this outline alone, and without the parameters it
    cannot tell what already exists: on the first run against click it proposed
    adding `case_sensitive` to a class whose constructor already takes it.
    Other methods are listed by name only, to keep the map small.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ["(could not be parsed)"]
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            line = f"def {node.name}({_parameters(node, method=False)})"
        elif isinstance(node, ast.ClassDef):
            methods = [
                f"__init__({_parameters(n, method=True)})"
                if n.name == "__init__"
                else n.name
                for n in node.body
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
                and (not n.name.startswith("_") or n.name == "__init__")
            ]
            line = (
                f"class {node.name}: {', '.join(methods)}"
                if methods
                else f"class {node.name}"
            )
        else:
            continue
        # Typing overloads repeat one signature; once is enough.
        if not lines or lines[-1] != line:
            lines.append(line)
    return lines


def build_repo_map(repo: Path) -> str:
    """A text overview of the repository for the task designer."""
    sources, tests = source_files(repo)
    parts: list[str] = []

    for name in README_NAMES:
        readme = repo / name
        if readme.is_file():
            text = readme.read_text(encoding="utf-8", errors="replace")
            note = (
                ""
                if len(text) <= README_CHARS
                else f"\n(first {README_CHARS} characters of {len(text)} shown)"
            )
            parts.append(f"## {name}\n{text[:README_CHARS]}{note}")
            break

    parts.append("## Source files")
    for path in sources[:MAX_OUTLINED_FILES]:
        text = (repo / path).read_text(encoding="utf-8", errors="replace")
        body = "\n".join(f"    {line}" for line in outline(text))
        header = f"{path} ({text.count(chr(10)) + 1} lines)"
        parts.append(f"{header}\n{body}".rstrip())
    if len(sources) > MAX_OUTLINED_FILES:
        rest = sources[MAX_OUTLINED_FILES:]
        parts.append(f"{len(rest)} more source files, paths only:\n" + "\n".join(rest))

    parts.append("## Existing test files\n" + ("\n".join(tests) if tests else "(none)"))
    return "\n\n".join(parts)


def extract_definitions(source: str, names: list[str]) -> list[tuple[str, str]]:
    """The full text of each named function, class or `Class.method` in `source`.

    Returns (name, text) for the names found, in the order given. Text includes
    decorators, and is copied exactly, so an edit can match against it.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines(keepends=True)

    def text_of(node: ast.AST) -> str:
        decorators = getattr(node, "decorator_list", [])
        start = min([node.lineno, *(d.lineno for d in decorators)])  # type: ignore[attr-defined]
        return "".join(lines[start - 1 : node.end_lineno])  # type: ignore[attr-defined]

    definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    top = {n.name: n for n in tree.body if isinstance(n, definition)}
    found: list[tuple[str, str]] = []
    for name in names:
        head, _, member = name.partition(".")
        node = top.get(head)
        if node is None:
            continue
        if member:
            if not isinstance(node, ast.ClassDef):
                continue
            methods = {n.name: n for n in node.body if isinstance(n, definition)}
            node = methods.get(member)
            if node is None:
                continue
        found.append((name, text_of(node)))
    return found


def render_file(repo: Path, path: str, definitions: list[str], limit: int) -> str:
    """How one file is shown to the task author or solver.

    Up to `limit` bytes: the whole file. Above it: the outline, then the exact
    text of each named definition, with a note saying the file is not shown in
    full. Edits are matched against the whole file either way.
    """
    text = (repo / path).read_text(encoding="utf-8", errors="replace")
    if len(text.encode("utf-8")) <= limit:
        return f"=== {path} ===\n{text}"

    shown = extract_definitions(text, definitions)
    parts = [
        f"=== {path} (too large to show in full: {text.count(chr(10)) + 1} lines) ===",
        "Outline:",
        *(f"    {line}" for line in outline(text)),
    ]
    if shown:
        parts.append("\nThe definitions relevant to this task, copied exactly:")
        for name, body in shown:
            parts.append(f"\n--- {name} ---\n{body}")
    else:
        parts.append(
            "\nNone of the definitions named for this task were found in this file."
        )
    parts.append(
        "\nYou may only edit text shown above. An edit's old_text must still be "
        "unique in the whole file, so include enough surrounding lines."
    )
    return "\n".join(parts)
