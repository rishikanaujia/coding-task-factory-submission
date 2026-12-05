"""Repositories and their environment checks.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "repositories",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("address", sa.String(length=500), nullable=False),
        sa.Column("ref", sa.String(length=200), nullable=True),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_repositories_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_repositories_created_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_repositories"),
        sa.UniqueConstraint(
            "workspace_id", "name", name="uq_repositories_workspace_id_name"
        ),
    )
    op.create_index("ix_repositories_workspace_id", "repositories", ["workspace_id"])

    op.create_table(
        "environments",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("repository_id", _UUID, nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "running",
                "ready",
                "failed",
                name="check_status",
                native_enum=False,
                length=20,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("requested_install_cmd", sa.Text(), nullable=True),
        sa.Column("requested_test_cmd", sa.Text(), nullable=True),
        sa.Column("requested_python_version", sa.String(length=20), nullable=True),
        sa.Column("commit", sa.String(length=64), nullable=True),
        sa.Column("install_cmd", sa.Text(), nullable=True),
        sa.Column("test_cmd", sa.Text(), nullable=True),
        sa.Column("python_version", sa.String(length=20), nullable=True),
        sa.Column("image", sa.String(length=300), nullable=True),
        sa.Column("passing_count", sa.Integer(), nullable=True),
        sa.Column("failing_count", sa.Integer(), nullable=True),
        sa.Column("flaky_count", sa.Integer(), nullable=True),
        sa.Column("failing_tests", postgresql.JSONB(), nullable=True),
        sa.Column("flaky_tests", postgresql.JSONB(), nullable=True),
        sa.Column("engine_env", postgresql.JSONB(), nullable=True),
        sa.Column("step", sa.String(length=20), nullable=True),
        sa.Column("failed_step", sa.String(length=20), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("log_tail", sa.Text(), nullable=True),
        sa.Column("worker", sa.String(length=200), nullable=True),
        sa.Column("heartbeat_at", _TIME, nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("requested_by", _UUID, nullable=True),
        sa.Column("queued_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_environments_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name="fk_environments_repository_id_repositories",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name="fk_environments_requested_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_environments"),
    )
    op.create_index("ix_environments_workspace_id", "environments", ["workspace_id"])
    op.create_index("ix_environments_repository_id", "environments", ["repository_id"])
    op.create_index("ix_environments_status", "environments", ["status"])


def downgrade() -> None:
    op.drop_table("environments")
    op.drop_table("repositories")
