"""Task revisions and review decisions; the package moves to the revision.

Every accepted task that exists is carried over: its package becomes its
revision 1, and it awaits review.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)
_JSON = postgresql.JSONB()


def _text_enum(name: str, *values: str) -> sa.Enum:
    return sa.Enum(
        *values, name=name, native_enum=False, length=20, create_constraint=True
    )


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=f"fk_{table}_{column}_{target}",
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.create_table(
        "task_revisions",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column(
            "origin",
            _text_enum("revision_origin", "generated", "edit", "restore"),
            nullable=False,
        ),
        sa.Column("package", _JSON, nullable=False),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        _fk("task_revisions", "workspace_id", "workspaces", "CASCADE"),
        _fk("task_revisions", "task_id", "tasks", "CASCADE"),
        _fk("task_revisions", "created_by", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_task_revisions"),
        sa.UniqueConstraint(
            "task_id", "number", name="uq_task_revisions_task_id_number"
        ),
    )
    op.create_index(
        "ix_task_revisions_workspace_id", "task_revisions", ["workspace_id"]
    )
    op.create_index("ix_task_revisions_task_id", "task_revisions", ["task_id"])

    op.create_table(
        "task_reviews",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "decision",
            _text_enum("review_decision", "approved", "rejected"),
            nullable=False,
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("user_id", _UUID, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        _fk("task_reviews", "workspace_id", "workspaces", "CASCADE"),
        _fk("task_reviews", "task_id", "tasks", "CASCADE"),
        _fk("task_reviews", "user_id", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_task_reviews"),
    )
    op.create_index("ix_task_reviews_workspace_id", "task_reviews", ["workspace_id"])
    op.create_index("ix_task_reviews_task_id", "task_reviews", ["task_id"])

    op.add_column("tasks", sa.Column("current_revision", sa.Integer(), nullable=True))
    op.add_column(
        "tasks",
        sa.Column(
            "review_status",
            _text_enum("review_status", "awaiting", "approved", "rejected"),
            nullable=True,
        ),
    )
    op.create_index("ix_tasks_review_status", "tasks", ["review_status"])

    # Carry over what exists: an accepted task's package is its revision 1,
    # dated when the task was accepted, and the task awaits review. A task
    # without a package (rejected, skipped, undecided) gets neither.
    op.execute(
        """
        INSERT INTO task_revisions
            (id, workspace_id, task_id, number, origin, package, created_at)
        SELECT gen_random_uuid(), workspace_id, id, 1, 'generated', package,
               COALESCE(finished_at, created_at)
        FROM tasks
        WHERE status = 'accepted' AND package IS NOT NULL
        """
    )
    op.execute(
        """
        UPDATE tasks SET current_revision = 1, review_status = 'awaiting'
        WHERE status = 'accepted' AND package IS NOT NULL
        """
    )
    op.drop_column("tasks", "package")


def downgrade() -> None:
    op.add_column("tasks", sa.Column("package", _JSON, nullable=True))
    # The current revision's package goes back on the task. Earlier revisions
    # and every review decision are lost: the older schema has no place for
    # them.
    op.execute(
        """
        UPDATE tasks SET package = r.package
        FROM task_revisions r
        WHERE r.task_id = tasks.id AND r.number = tasks.current_revision
        """
    )
    op.drop_index("ix_tasks_review_status", table_name="tasks")
    op.drop_column("tasks", "review_status")
    op.drop_column("tasks", "current_revision")
    op.drop_table("task_reviews")
    op.drop_table("task_revisions")
