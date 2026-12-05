"""Usage and cost: a ledger of model work, prices, a monthly limit.

Usage recorded before this migration (on runs and on evaluation results) is
carried into the ledger with its tokens and no cost: no price was in force
when that work was done.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-29
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

_UUID = postgresql.UUID(as_uuid=True)
_TIME = sa.DateTime(timezone=True)
_PRICE = sa.Numeric(12, 6)
_COST = sa.Numeric(18, 6)


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("spending_limit", sa.Numeric(14, 2)))
    op.add_column(
        "workspaces",
        sa.Column(
            "spending_limit_stops",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
    )
    op.add_column("model_credentials", sa.Column("price_input", _PRICE))
    op.add_column("model_credentials", sa.Column("price_output", _PRICE))
    op.add_column("evaluation_results", sa.Column("cost", _COST))

    lines = op.create_table(
        "usage_lines",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("workspace_id", _UUID, nullable=False),
        sa.Column("at", _TIME, nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("run_id", _UUID, nullable=True),
        sa.Column("evaluation_id", _UUID, nullable=True),
        sa.Column("repository_id", _UUID, nullable=True),
        sa.Column("repository_name", sa.String(length=200), nullable=True),
        sa.Column("agent", sa.String(length=30), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("requests", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("price_input", _PRICE, nullable=True),
        sa.Column("price_output", _PRICE, nullable=True),
        sa.Column("cost", _COST, nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_usage_lines_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["runs.id"],
            name="fk_usage_lines_run_id_runs",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["evaluations.id"],
            name="fk_usage_lines_evaluation_id_evaluations",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name="fk_usage_lines_repository_id_repositories",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_usage_lines"),
    )
    op.create_index(
        "ix_usage_lines_workspace_id_at", "usage_lines", ["workspace_id", "at"]
    )
    op.create_index("ix_usage_lines_run_id", "usage_lines", ["run_id"])
    op.create_index("ix_usage_lines_evaluation_id", "usage_lines", ["evaluation_id"])

    carried = [*_from_runs(op.get_bind()), *_from_evaluations(op.get_bind())]
    if carried:
        op.bulk_insert(lines, carried)


def _line(**values) -> dict:
    return {
        "id": uuid.uuid4(),
        "run_id": None,
        "evaluation_id": None,
        "requests": None,
        # No price was in force, so there is no cost: unknown, not nought.
        "price_input": None,
        "price_output": None,
        "cost": None,
        **values,
    }


def _from_runs(bind) -> list[dict]:
    """One line for each agent of each run that recorded any usage."""
    rows = bind.execute(
        sa.text(
            "SELECT r.id, r.workspace_id, r.repository_id, p.name, r.models, "
            "COALESCE(r.finished_at, r.started_at, r.queued_at) "
            "FROM runs r JOIN repositories p ON p.id = r.repository_id "
            "WHERE r.models IS NOT NULL"
        )
    ).all()
    lines = []
    for run_id, workspace_id, repository_id, name, models, at in rows:
        for agent, entry in (models or {}).items():
            if not isinstance(entry, dict):
                continue
            used = [entry.get(k) for k in ("requests", "input_tokens", "output_tokens")]
            if not any(used):
                continue
            lines.append(
                _line(
                    workspace_id=workspace_id,
                    at=at,
                    kind="run",
                    run_id=run_id,
                    repository_id=repository_id,
                    repository_name=name,
                    agent=str(agent)[:30],
                    model=str(entry.get("model") or "unknown")[:200],
                    requests=used[0],
                    input_tokens=used[1],
                    output_tokens=used[2],
                )
            )
    return lines


def _from_evaluations(bind) -> list[dict]:
    """One line for each attempt whose model reported what it used."""
    rows = bind.execute(
        sa.text(
            "SELECT e.id, e.workspace_id, e.models, x.model_key, x.input_tokens, "
            "x.output_tokens, x.created_at, t.repository_id, p.name "
            "FROM evaluation_results x "
            "JOIN evaluations e ON e.id = x.evaluation_id "
            "JOIN tasks t ON t.id = x.task_id "
            "JOIN repositories p ON p.id = t.repository_id "
            "WHERE x.input_tokens IS NOT NULL OR x.output_tokens IS NOT NULL"
        )
    ).all()
    lines = []
    for row in rows:
        evaluation_id, workspace_id, models, key, used_in, used_out, at = row[:7]
        names = {
            str(m.get("key")): m.get("model")
            for m in (models or [])
            if isinstance(m, dict)
        }
        if not (used_in or used_out):
            continue
        lines.append(
            _line(
                workspace_id=workspace_id,
                at=at,
                kind="evaluation",
                evaluation_id=evaluation_id,
                repository_id=row[7],
                repository_name=row[8],
                agent="solver",
                model=str(names.get(key) or "unknown")[:200],
                input_tokens=used_in,
                output_tokens=used_out,
            )
        )
    return lines


def downgrade() -> None:
    op.drop_index("ix_usage_lines_evaluation_id", table_name="usage_lines")
    op.drop_index("ix_usage_lines_run_id", table_name="usage_lines")
    op.drop_index("ix_usage_lines_workspace_id_at", table_name="usage_lines")
    op.drop_table("usage_lines")
    op.drop_column("evaluation_results", "cost")
    op.drop_column("model_credentials", "price_output")
    op.drop_column("model_credentials", "price_input")
    op.drop_column("workspaces", "spending_limit_stops")
    op.drop_column("workspaces", "spending_limit")
