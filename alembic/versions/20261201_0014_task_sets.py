"""Task sets: a working list, and frozen versions that never change.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def _user(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ["users.id"], name=f"fk_{table}_{column}_users", ondelete="SET NULL"
    )


def upgrade() -> None:
    op.create_table(
        "task_sets",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TIME, nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_task_sets_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        _user("task_sets", "created_by"),
        sa.PrimaryKeyConstraint("id", name="pk_task_sets"),
        sa.UniqueConstraint(
            "workspace_id", "name", name="uq_task_sets_workspace_id_name"
        ),
    )
    op.create_index("ix_task_sets_workspace_id", "task_sets", ["workspace_id"])
    op.create_table(
        "task_set_tasks",
        sa.Column("task_set_id", _UUID, nullable=False),
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("added_by", _UUID, nullable=True),
        sa.Column("added_at", _TIME, nullable=False),
        sa.ForeignKeyConstraint(
            ["task_set_id"],
            ["task_sets.id"],
            name="fk_task_set_tasks_task_set_id_task_sets",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_task_set_tasks_task_id_tasks",
            ondelete="CASCADE",
        ),
        _user("task_set_tasks", "added_by"),
        sa.PrimaryKeyConstraint("task_set_id", "task_id", name="pk_task_set_tasks"),
    )
    op.create_index("ix_task_set_tasks_task_id", "task_set_tasks", ["task_id"])
    op.create_table(
        "task_set_versions",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("task_set_id", _UUID, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), server_default="", nullable=False),
        sa.Column("added", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("changed", sa.Integer(), nullable=False),
        sa.Column("frozen_by", _UUID, nullable=True),
        sa.Column("frozen_at", _TIME, nullable=False),
        sa.ForeignKeyConstraint(
            ["task_set_id"],
            ["task_sets.id"],
            name="fk_task_set_versions_task_set_id_task_sets",
            ondelete="RESTRICT",
        ),
        _user("task_set_versions", "frozen_by"),
        sa.PrimaryKeyConstraint("id", name="pk_task_set_versions"),
        sa.UniqueConstraint(
            "task_set_id", "number", name="uq_task_set_versions_task_set_id_number"
        ),
    )
    op.create_index(
        "ix_task_set_versions_task_set_id", "task_set_versions", ["task_set_id"]
    )
    op.create_table(
        "task_set_version_items",
        sa.Column("version_id", _UUID, nullable=False),
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["task_set_versions.id"],
            name="fk_task_set_version_items_version_id_task_set_versions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "revision"],
            ["task_revisions.task_id", "task_revisions.number"],
            name="fk_task_set_version_items_task_id_task_revisions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "version_id", "task_id", name="pk_task_set_version_items"
        ),
    )


def downgrade() -> None:
    op.drop_table("task_set_version_items")
    op.drop_index("ix_task_set_versions_task_set_id", table_name="task_set_versions")
    op.drop_table("task_set_versions")
    op.drop_index("ix_task_set_tasks_task_id", table_name="task_set_tasks")
    op.drop_table("task_set_tasks")
    op.drop_index("ix_task_sets_workspace_id", table_name="task_sets")
    op.drop_table("task_sets")
