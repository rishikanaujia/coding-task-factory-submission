"""The engine must import nothing from the rest of `task_factory`.

This is a design rule (docs/TDD.md, section 3.4), enforced here so it cannot
erode one convenient import at a time. It is what keeps the engine runnable
from the command line alone and extractable as its own package.
"""

from __future__ import annotations

import ast
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]

# Packages the engine may never depend on. `utils` is allowed.
FORBIDDEN = ("task_factory.server", "task_factory.dal", "task_factory.workers")


def _imported_modules(source: str) -> list[str]:
    """Every module name an `import` or `from ... import` statement refers to."""
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
            # `from task_factory import server` names the package in the alias.
            names += [f"{node.module}.{alias.name}" for alias in node.names]
    return names


def _is_forbidden(module: str) -> bool:
    return any(module == f or module.startswith(f + ".") for f in FORBIDDEN)


def test_engine_modules_do_not_import_the_platform():
    """Scan every engine module, tests included, for a forbidden import."""
    offenders = []
    for path in sorted(ENGINE.rglob("*.py")):
        for module in _imported_modules(path.read_text(encoding="utf-8")):
            if _is_forbidden(module):
                offenders.append(f"{path.relative_to(ENGINE)} imports {module}")

    assert offenders == []


def test_the_scan_recognises_each_import_form():
    """Guard the guard: if the scanner missed a form of import, the rule above
    would pass while being broken.
    """
    source = (
        "import task_factory.server.routers\n"
        "from task_factory.dal import schema\n"
        "from task_factory import workers\n"
        "from task_factory.engine import models\n"
        "import os\n"
    )

    flagged = sorted({m for m in _imported_modules(source) if _is_forbidden(m)})

    assert flagged == [
        "task_factory.dal",
        "task_factory.dal.schema",
        "task_factory.server.routers",
        "task_factory.workers",
    ]
