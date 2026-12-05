"""A repository's licence, written into its tasks' Harbor download.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("repositories", sa.Column("license", sa.String(100)))


def downgrade() -> None:
    op.drop_column("repositories", "license")
