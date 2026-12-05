"""The audit log: entries that cannot be changed.

A trigger refuses every update and every delete of an entry, so a mistake
in the product, or a hand on the database through the product's own
account, cannot rewrite the record. The one exception is retention:
`dal/audit.delete_expired` says so for its own transaction, and may then
delete.

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "audit_entries",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", _UUID, nullable=True),
        sa.Column("user_name", sa.String(length=320), nullable=False),
        sa.Column("token_name", sa.String(length=100), nullable=True),
        sa.Column("schedule_name", sa.String(length=200), nullable=True),
        sa.Column("action", sa.String(length=60), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("target_type", sa.String(length=30), nullable=True),
        sa.Column("target_id", _UUID, nullable=True),
        sa.Column(
            "target_name", sa.String(length=500), server_default="", nullable=False
        ),
        sa.Column("facts", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_audit_entries_workspace_id_workspaces",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_entries"),
    )
    op.create_index(
        "ix_audit_entries_workspace_id_at", "audit_entries", ["workspace_id", "at"]
    )
    op.execute(
        """
        CREATE FUNCTION audit_entries_are_kept() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE'
               AND current_setting('task_factory.audit_retention', true) = 'on' THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'audit entries cannot be changed or removed';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_entries_are_kept
        BEFORE UPDATE OR DELETE ON audit_entries
        FOR EACH ROW EXECUTE FUNCTION audit_entries_are_kept()
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_entries_are_not_emptied
        BEFORE TRUNCATE ON audit_entries
        FOR EACH STATEMENT EXECUTE FUNCTION audit_entries_are_kept()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_entries_are_not_emptied ON audit_entries")
    op.execute("DROP TRIGGER audit_entries_are_kept ON audit_entries")
    op.execute("DROP FUNCTION audit_entries_are_kept()")
    op.drop_index("ix_audit_entries_workspace_id_at", table_name="audit_entries")
    op.drop_table("audit_entries")
