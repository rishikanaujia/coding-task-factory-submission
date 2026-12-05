"""Schedules that start when a repository's branch changes.

A schedule gains what starts it. One that watches a branch has no
timetable, so the timetable's columns may now be empty; every schedule that
exists keeps its timetable and is marked as having one.

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column(
        "schedules",
        sa.Column(
            "trigger", sa.String(length=10), server_default="timetable", nullable=False
        ),
    )
    op.add_column("schedules", sa.Column("repository_id", _UUID, nullable=True))
    op.add_column(
        "schedules", sa.Column("seen_commit", sa.String(length=64), nullable=True)
    )
    op.add_column("schedules", sa.Column("looked_at", _TIME, nullable=True))
    op.add_column("schedules", sa.Column("look_error", sa.Text(), nullable=True))
    op.add_column("schedules", sa.Column("waiting_check_id", _UUID, nullable=True))
    op.create_index("ix_schedules_repository_id", "schedules", ["repository_id"])
    op.create_foreign_key(
        "fk_schedules_repository_id_repositories",
        "schedules",
        "repositories",
        ["repository_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_schedules_waiting_check_id_environments",
        "schedules",
        "environments",
        ["waiting_check_id"],
        ["id"],
        ondelete="SET NULL",
    )
    for column, kind in (
        ("frequency", sa.String(length=10)),
        ("hour", sa.Integer()),
        ("minute", sa.Integer()),
    ):
        op.alter_column("schedules", column, existing_type=kind, nullable=True)


def downgrade() -> None:
    # A schedule that watches a branch has no timetable to go back to.
    op.execute("DELETE FROM schedules WHERE trigger = 'branch'")
    for column, kind in (
        ("minute", sa.Integer()),
        ("hour", sa.Integer()),
        ("frequency", sa.String(length=10)),
    ):
        op.alter_column("schedules", column, existing_type=kind, nullable=False)
    op.drop_constraint(
        "fk_schedules_waiting_check_id_environments", "schedules", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_schedules_repository_id_repositories", "schedules", type_="foreignkey"
    )
    op.drop_index("ix_schedules_repository_id", table_name="schedules")
    for column in (
        "waiting_check_id",
        "look_error",
        "looked_at",
        "seen_commit",
        "repository_id",
        "trigger",
    ):
        op.drop_column("schedules", column)
