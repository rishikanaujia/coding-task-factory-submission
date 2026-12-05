"""Which package may import which (docs/TDD.md, section 3).

    engine   -> utils
    dal      -> utils
    server   -> dal, utils
    workers  -> engine, dal, utils
    utils    -> nothing else in task_factory

The engine's own, stricter test is in `engine/tests/test_isolation.py`. This
one covers the platform packages, so that the layering cannot erode one
convenient import at a time: the API must never run the engine in a request,
and the data layer must never know about HTTP.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

ALLOWED = {
    "utils": set(),
    "dal": {"utils"},
    "server": {"dal", "utils"},
    "workers": {"engine", "dal", "utils"},
}


def _task_factory_imports(source: str) -> set[str]:
    """The `task_factory` subpackages a module imports."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        for name in names:
            parts = name.split(".")
            if parts[0] == "task_factory" and len(parts) > 1:
                found.add(parts[1])
    return found


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_a_package_imports_only_what_it_is_allowed_to(package: str):
    """Every module of the package, tests included."""
    folder = ROOT / package
    offenders = []
    for path in sorted(folder.rglob("*.py")) if folder.is_dir() else []:
        imported = _task_factory_imports(path.read_text(encoding="utf-8"))
        for other in sorted(imported - ALLOWED[package] - {package}):
            offenders.append(f"{path.relative_to(ROOT)} imports task_factory.{other}")

    assert offenders == []


def test_the_scan_sees_each_form_of_import():
    """Guard the guard: a form of import the scan missed would let the rule
    pass while being broken.
    """
    source = (
        "import task_factory.engine.pipeline\n"
        "from task_factory.dal import models\n"
        "from task_factory import workers\n"
        "import os\n"
    )

    assert _task_factory_imports(source) == {"engine", "dal", "workers"}
