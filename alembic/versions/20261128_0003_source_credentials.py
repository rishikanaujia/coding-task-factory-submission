"""Source credentials, and the credential a repository is cloned with.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "source_credentials",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("username", sa.String(length=200), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False),
        sa.Column("created_by", _UUID, nullable=True),
        sa.Column("created_at", _TIME, server_default=sa.func.now(), nullable=False),
        sa.Column(
            "secret_changed_at", _TIME, server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_used_at", _TIME, nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_source_credentials_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_source_credentials_created_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_source_credentials"),
        sa.UniqueConstraint(
            "workspace_id", "name", name="uq_source_credentials_workspace_id_name"
        ),
    )
    op.create_index(
        "ix_source_credentials_workspace_id", "source_credentials", ["workspace_id"]
    )

    op.add_column("repositories", sa.Column("credential_id", _UUID, nullable=True))
    op.create_foreign_key(
        "fk_repositories_credential_id_source_credentials",
        "repositories",
        "source_credentials",
        ["credential_id"],
        ["id"],
    )
    op.create_index("ix_repositories_credential_id", "repositories", ["credential_id"])


def downgrade() -> None:
    op.drop_index("ix_repositories_credential_id", table_name="repositories")
    op.drop_constraint(
        "fk_repositories_credential_id_source_credentials",
        "repositories",
        type_="foreignkey",
    )
    op.drop_column("repositories", "credential_id")
    op.drop_table("source_credentials")
