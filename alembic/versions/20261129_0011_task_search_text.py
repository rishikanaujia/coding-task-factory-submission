"""What search finds a task by.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-29
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# The rules for what is searched, as they were when this migration was
# written. A migration must keep working whatever the application's code
# becomes, so they are repeated here and not imported
# (`utils/task_package.search_parts`).
_TEST_NAME = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+(test\w*)", re.MULTILINE)


def _parts(files: object) -> tuple[str, str]:
    if not isinstance(files, dict):
        return "", ""
    requirement = files.get("instruction.md")
    names: list[str] = []
    for path in sorted(key for key in files if isinstance(key, str)):
        content = files[path]
        if path.startswith("tests/") and isinstance(content, str):
            names.append(path.removeprefix("tests/"))
            names.extend(_TEST_NAME.findall(content))
    return (requirement if isinstance(requirement, str) else ""), "\n".join(names)


def upgrade() -> None:
    for column in ("search_requirement", "search_tests"):
        op.add_column(
            "tasks", sa.Column(column, sa.Text(), server_default="", nullable=False)
        )
    # Tasks that exist already are found by their current revision, like the
    # ones made from now on.
    connection = op.get_bind()
    rows = connection.execute(
        sa.text(
            "SELECT t.id, r.package FROM tasks t JOIN task_revisions r "
            "ON r.task_id = t.id AND r.number = t.current_revision"
        )
    ).all()
    for task_id, package in rows:
        requirement, tests = _parts(package)
        connection.execute(
            sa.text(
                "UPDATE tasks SET search_requirement = :requirement, "
                "search_tests = :tests WHERE id = :id"
            ),
            {"requirement": requirement, "tests": tests, "id": task_id},
        )


def downgrade() -> None:
    op.drop_column("tasks", "search_tests")
    op.drop_column("tasks", "search_requirement")
