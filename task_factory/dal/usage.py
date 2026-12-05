"""The ledger of model work, and the monthly spending limit
(docs/PLATFORM_SLICES.md, P11).

Every line of the ledger is written here, by `record`, inside the
transaction that stores the work it describes: an attempt's result, a run's
progress. It does not commit. A line is never changed afterwards.

The limit is read here too. `refusal` is what `dal/starting.py` asks before
it starts model work, so a person, a token and a schedule are refused by the
same rule in the same words. It fails closed: while a limit that stops work
is set, work whose cost could not be counted (a model with no price) is
refused as well.

The month is the calendar month in UTC.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import notifications
from task_factory.dal.models import UsageLine, Workspace
from task_factory.utils.pricing import Price, cost, month_bounds, month_of

RUN, EVALUATION = "run", "evaluation"

# Owners are told when the month's spend passes this share of the limit,
# and again when it reaches the limit.
NEAR_PERCENT = 80

LIMIT_REACHED = "spending_limit_reached"
NOT_PRICED = "model_not_priced"


@dataclass(frozen=True)
class Spend:
    """What a workspace spent in a month, as far as it is known."""

    # The cost of the work that had a price.
    known: Decimal
    # Tokens used by work with no known cost. Not counted in `known`.
    uncounted_tokens: int


def month_spend(db: DbSession, workspace_id: uuid.UUID, month: str) -> Spend:
    """The workspace's spend in a month written as "2026-11"."""
    start, end = month_bounds(month)
    unknown = UsageLine.cost.is_(None)
    known, uncounted = db.execute(
        select(
            func.coalesce(func.sum(UsageLine.cost), 0),
            func.coalesce(
                func.sum(
                    func.coalesce(UsageLine.input_tokens, 0)
                    + func.coalesce(UsageLine.output_tokens, 0)
                ).filter(unknown),
                0,
            ),
        ).where(
            UsageLine.workspace_id == workspace_id,
            UsageLine.at >= start,
            UsageLine.at < end,
        )
    ).one()
    return Spend(Decimal(known), int(uncounted))


def record(
    db: DbSession,
    workspace_id: uuid.UUID,
    kind: str,
    agent: str,
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    price: Price | None,
    *,
    requests: int | None = None,
    run_id: uuid.UUID | None = None,
    evaluation_id: uuid.UUID | None = None,
    repository_id: uuid.UUID | None = None,
    repository_name: str | None = None,
    at: datetime | None = None,
) -> Decimal | None:
    """Write one line: this much was used, by this model, for this. Returns
    its cost at `price`, or None if that cannot be known.

    Nothing is written for work that used nothing. Owners are told when
    this line takes the month's spend past a threshold of the limit. Does
    not commit.
    """
    if not (requests or input_tokens or output_tokens):
        return None
    at = at or datetime.now(UTC)
    spent = cost(input_tokens, output_tokens, price)
    db.add(
        UsageLine(
            workspace_id=workspace_id,
            at=at,
            kind=kind,
            run_id=run_id,
            evaluation_id=evaluation_id,
            repository_id=repository_id,
            repository_name=repository_name,
            agent=agent[:30],
            model=(model or "unknown")[:200],
            requests=requests,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            price_input=price.input if price else None,
            price_output=price.output if price else None,
            cost=spent,
        )
    )
    if spent:
        db.flush()
        _tell_owners(db, workspace_id, at)
    return spent


def _tell_owners(db: DbSession, workspace_id: uuid.UUID, at: datetime) -> None:
    """Tell the owners, once a month each, that spending is near the limit
    and that it has reached it.
    """
    limit = db.scalar(
        select(Workspace.spending_limit).where(Workspace.id == workspace_id)
    )
    if not limit:
        return
    month = month_of(at)
    spent = month_spend(db, workspace_id, month).known
    if spent >= limit:
        notifications.spend_at_limit(db, workspace_id, month, reached=True)
    elif spent * 100 >= limit * NEAR_PERCENT:
        notifications.spend_at_limit(db, workspace_id, month, reached=False)


def refusal(
    db: DbSession, workspace: Workspace, priced: bool, now: datetime | None = None
) -> tuple[str, str] | None:
    """Why model work may not start in this workspace now, as (code,
    message), or None if it may.

    `priced` says whether every model the work would use has a price. Only
    a limit that stops work refuses anything.
    """
    if workspace.spending_limit is None or not workspace.spending_limit_stops:
        return None
    if not priced:
        # Fail closed: its cost could not be counted against the limit.
        return (
            NOT_PRICED,
            "A model this would use has no price, so what it costs could not "
            "be counted against the workspace's monthly spending limit. An "
            "owner can give the model a price in Settings, or change the limit.",
        )
    spent = month_spend(db, workspace.id, month_of(now or datetime.now(UTC))).known
    if spent >= workspace.spending_limit:
        return (
            LIMIT_REACHED,
            "This month's model spend has reached the workspace's spending "
            "limit, so no new run or evaluation can start. An owner can "
            "change the limit in Settings.",
        )
    return None
