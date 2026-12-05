"""Runs, their tasks and their events.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)
_JSON = postgresql.JSONB()


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=f"fk_{table}_{column}_{target}",
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.create_table(
        "runs",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("repository_id", _UUID, nullable=False),
        sa.Column("environment_id", _UUID, nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "running",
                "stopping",
                "completed",
                "failed",
                "stopped",
                name="run_status",
                native_enum=False,
                length=20,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("stage", sa.String(length=20), nullable=True),
        sa.Column("settings", _JSON, nullable=False),
        sa.Column("proposed", sa.Integer(), nullable=True),
        sa.Column("dropped_as_duplicate", _JSON, nullable=True),
        sa.Column("dropped_as_invalid", _JSON, nullable=True),
        sa.Column("models", _JSON, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("failed_stage", sa.String(length=20), nullable=True),
        sa.Column("worker", sa.String(length=200), nullable=True),
        sa.Column("heartbeat_at", _TIME, nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("started_by", _UUID, nullable=True),
        sa.Column("stop_requested_by", _UUID, nullable=True),
        sa.Column("stop_requested_at", _TIME, nullable=True),
        sa.Column("queued_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        _fk("runs", "workspace_id", "workspaces", "CASCADE"),
        _fk("runs", "repository_id", "repositories", "CASCADE"),
        _fk("runs", "environment_id", "environments", "CASCADE"),
        _fk("runs", "started_by", "users", "SET NULL"),
        _fk("runs", "stop_requested_by", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_runs"),
    )
    op.create_index("ix_runs_workspace_id", "runs", ["workspace_id"])
    op.create_index("ix_runs_repository_id", "runs", ["repository_id"])
    op.create_index("ix_runs_status", "runs", ["status"])

    op.create_table(
        "tasks",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("run_id", _UUID, nullable=False),
        sa.Column("repository_id", _UUID, nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("type", sa.String(length=30), nullable=False),
        sa.Column("size", sa.String(length=30), nullable=False),
        sa.Column("area", sa.String(length=500), nullable=False),
        sa.Column("spec", _JSON, nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "building",
                "accepted",
                "rejected",
                "skipped",
                name="task_status",
                native_enum=False,
                length=20,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempt_failures", _JSON, nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("checks", _JSON, nullable=True),
        sa.Column("files_changed", sa.Integer(), nullable=True),
        sa.Column("lines_changed", sa.Integer(), nullable=True),
        sa.Column("max_similarity", sa.Float(), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("package", _JSON, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", _TIME, nullable=True),
        _fk("tasks", "workspace_id", "workspaces", "CASCADE"),
        _fk("tasks", "run_id", "runs", "CASCADE"),
        _fk("tasks", "repository_id", "repositories", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_tasks"),
        sa.UniqueConstraint("run_id", "position", name="uq_tasks_run_id_position"),
    )
    op.create_index("ix_tasks_workspace_id", "tasks", ["workspace_id"])
    op.create_index("ix_tasks_run_id", "tasks", ["run_id"])
    op.create_index("ix_tasks_repository_id", "tasks", ["repository_id"])
    op.create_index("ix_tasks_status", "tasks", ["status"])

    op.create_table(
        "run_events",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("run_id", _UUID, nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("data", _JSON, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        _fk("run_events", "workspace_id", "workspaces", "CASCADE"),
        _fk("run_events", "run_id", "runs", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_run_events"),
        sa.UniqueConstraint("run_id", "seq", name="uq_run_events_run_id_seq"),
    )
    op.create_index("ix_run_events_workspace_id", "run_events", ["workspace_id"])
    op.create_index("ix_run_events_run_id", "run_events", ["run_id"])


def downgrade() -> None:
    op.drop_table("run_events")
    op.drop_table("tasks")
    op.drop_table("runs")
