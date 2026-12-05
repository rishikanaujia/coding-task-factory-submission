"""Evaluations and their results.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)
_STATUSES = ("queued", "running", "stopping", "completed", "failed", "stopped")


def upgrade() -> None:
    op.create_table(
        "evaluations",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("version_id", _UUID, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                *_STATUSES,
                name="evaluation_status",
                native_enum=False,
                length=20,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("settings", postgresql.JSONB(), nullable=False),
        sa.Column("models", postgresql.JSONB(), nullable=False),
        sa.Column("started_by", _UUID, nullable=True),
        sa.Column("queued_at", _TIME, nullable=False),
        sa.Column("started_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.Column("stop_requested_at", _TIME, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("worker", sa.String(length=200), nullable=True),
        sa.Column("heartbeat_at", _TIME, nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_evaluations_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["task_set_versions.id"],
            name="fk_evaluations_version_id_task_set_versions",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["started_by"],
            ["users.id"],
            name="fk_evaluations_started_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_evaluations"),
    )
    for column in ("workspace_id", "version_id", "status", "queued_at"):
        op.create_index(f"ix_evaluations_{column}", "evaluations", [column])
    op.create_table(
        "evaluation_results",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("evaluation_id", _UUID, nullable=False),
        sa.Column("task_id", _UUID, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("model_key", sa.String(length=64), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=30), nullable=False),
        sa.Column("detail", sa.Text(), server_default="", nullable=False),
        sa.Column("new_tests", sa.Integer(), server_default="0", nullable=False),
        sa.Column("new_tests_not_passing", postgresql.JSONB(), nullable=False),
        sa.Column("existing_tests_broken", postgresql.JSONB(), nullable=False),
        sa.Column("files_changed", postgresql.JSONB(), nullable=False),
        sa.Column("patch", sa.Text(), server_default="", nullable=False),
        sa.Column("seconds", sa.Float(), server_default="0", nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", _TIME, nullable=False),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["evaluations.id"],
            name="fk_evaluation_results_evaluation_id_evaluations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "revision"],
            ["task_revisions.task_id", "task_revisions.number"],
            name="fk_evaluation_results_task_id_task_revisions",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_evaluation_results"),
        sa.UniqueConstraint(
            "evaluation_id",
            "task_id",
            "model_key",
            "attempt",
            name="uq_evaluation_results_evaluation_id_task_id_model_key_attempt",
        ),
    )
    op.create_index(
        "ix_evaluation_results_evaluation_id", "evaluation_results", ["evaluation_id"]
    )


def downgrade() -> None:
    op.drop_index(
        "ix_evaluation_results_evaluation_id", table_name="evaluation_results"
    )
    op.drop_table("evaluation_results")
    for column in ("queued_at", "status", "version_id", "workspace_id"):
        op.drop_index(f"ix_evaluations_{column}", table_name="evaluations")
    op.drop_table("evaluations")
