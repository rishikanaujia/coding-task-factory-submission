"""A workspace's sandbox limits and export settings.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("sandbox_limits", postgresql.JSONB()))
    op.add_column("workspaces", sa.Column("export_settings", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("workspaces", "export_settings")
    op.drop_column("workspaces", "sandbox_limits")
