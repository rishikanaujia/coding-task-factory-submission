"""Models a workspace has saved.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "model_credentials",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("endpoint", sa.String(length=500), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column(
            "default_for_author", sa.Boolean(), server_default="false", nullable=False
        ),
        sa.Column(
            "default_for_designer",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column(
            "test_status",
            sa.Enum(
                "untested",
                "testing",
                "ok",
                "failed",
                name="model_test",
                native_enum=False,
                length=20,
                create_constraint=True,
            ),
            server_default="untested",
            nullable=False,
        ),
        sa.Column("test_message", sa.Text(), nullable=True),
        sa.Column("test_seconds", sa.Float(), nullable=True),
        sa.Column("test_requested_at", _TIME, nullable=True),
        sa.Column("tested_at", _TIME, nullable=True),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.Column(
            "secret_changed_at", _TIME, server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_model_credentials_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_model_credentials_created_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_model_credentials"),
        sa.UniqueConstraint(
            "workspace_id", "name", name="uq_model_credentials_workspace_id_name"
        ),
    )
    op.create_index(
        "ix_model_credentials_workspace_id", "model_credentials", ["workspace_id"]
    )


def downgrade() -> None:
    op.drop_table("model_credentials")
