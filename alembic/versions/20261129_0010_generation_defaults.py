"""A workspace's generation defaults.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nothing stored means the recommended values, so existing workspaces
    # need no value written for them.
    op.add_column(
        "workspaces",
        sa.Column("generation_defaults", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("workspaces", "generation_defaults")
