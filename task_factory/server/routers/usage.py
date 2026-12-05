"""Usage and limits: what a workspace generated in a month, how much of it
passed, why the rest was rejected, and what it cost; and the monthly limit
on model spend (docs/PLATFORM_SLICES.md, P11).

Owners only. Everything here is read from stored facts: runs, tasks, and
the ledger of model work (`dal/usage.py`). Cost is the sum of what was
recorded when the work was done. Work that had no price is not in that sum,
and is reported beside it as tokens, never as nought.

The month is the calendar month in UTC.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import usage
from task_factory.dal.models import (
    Evaluation,
    Repository,
    Run,
    Task,
    TaskStatus,
    UsageLine,
)
from task_factory.server.auditing import log
from task_factory.server.deps import AppSettings, Db, OwnerAccess
from task_factory.server.errors import ApiError
from task_factory.server.schemas import (
    ErrorOut,
    SpendingLimitOut,
    SpendingLimitUpdate,
    UsageModel,
    UsageOut,
    UsageRejection,
    UsageRepository,
    UsageWeek,
)
from task_factory.utils.pricing import month_bounds, month_of

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["usage"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 422)}

_DECIDED = (TaskStatus.ACCEPTED, TaskStatus.REJECTED)


def _utc_month(column):
    return func.to_char(func.timezone("UTC", column), "YYYY-MM")


def _months(db: DbSession, workspace_id: uuid.UUID, present: str) -> list[str]:
    """The months there is anything to show for, newest first. Always the
    present one.
    """
    found = {present}
    for table, column in (
        (Run, Run.queued_at),
        (Evaluation, Evaluation.queued_at),
        (UsageLine, UsageLine.at),
    ):
        found.update(
            db.scalars(
                select(_utc_month(column))
                .where(table.workspace_id == workspace_id)
                .distinct()
            )
        )
    return sorted(found, reverse=True)


def _weeks(
    db: DbSession, workspace_id: uuid.UUID, start: datetime, end: datetime
) -> list[UsageWeek]:
    """Tasks decided in each week of the month. A week is Monday to Sunday,
    cut off at the month's first and last day.
    """
    day = func.date(func.timezone("UTC", Task.finished_at))
    by_day = db.execute(
        select(day, Task.status, func.count())
        .where(
            Task.workspace_id == workspace_id,
            Task.finished_at >= start,
            Task.finished_at < end,
            Task.status.in_(_DECIDED),
        )
        .group_by(day, Task.status)
    ).all()
    first, last = start.date(), (end - timedelta(days=1)).date()
    weeks: list[UsageWeek] = []
    cursor = first
    while cursor <= last:
        week_end = min(cursor + timedelta(days=6 - cursor.weekday()), last)
        weeks.append(UsageWeek(starts=cursor, ends=week_end, accepted=0, rejected=0))
        cursor = week_end + timedelta(days=1)
    for when, status, count in by_day:
        week = next(w for w in weeks if w.starts <= when <= w.ends)
        if status is TaskStatus.ACCEPTED:
            week.accepted += count
        else:
            week.rejected += count
    return weeks


def _rejections(
    db: DbSession, workspace_id: uuid.UUID, start: datetime, end: datetime
) -> list[UsageRejection]:
    """Tasks the checks rejected, by the first hard check that failed. A
    task rejected before any check could be made is counted under none.
    """
    counts: dict[str | None, int] = {}
    for checks in db.scalars(
        select(Task.checks).where(
            Task.workspace_id == workspace_id,
            Task.finished_at >= start,
            Task.finished_at < end,
            Task.status == TaskStatus.REJECTED,
        )
    ):
        failed = next(
            (
                str(check.get("name"))
                for check in checks or []
                if isinstance(check, dict)
                and check.get("hard")
                and check.get("passed") is False
            ),
            None,
        )
        counts[failed] = counts.get(failed, 0) + 1
    return [
        UsageRejection(check=check, count=count)
        # The most frequent first; the same order every time for a tie.
        for check, count in sorted(
            counts.items(), key=lambda item: (-item[1], item[0] or "")
        )
    ]


_UNCOUNTED = func.coalesce(
    func.sum(
        func.coalesce(UsageLine.input_tokens, 0)
        + func.coalesce(UsageLine.output_tokens, 0)
    ).filter(UsageLine.cost.is_(None)),
    0,
)


def _repositories(
    db: DbSession, workspace_id: uuid.UUID, start: datetime, end: datetime
) -> list[UsageRepository]:
    """Each repository that had a run, a decided task or model work in the
    month. One removed since is still here, under its name as it was, with
    what it spent: its runs and tasks went with it.
    """
    rows: dict[object, dict] = {}

    def row(key: object, repository_id: uuid.UUID | None, name: str) -> dict:
        return rows.setdefault(
            key,
            {
                "repository_id": repository_id,
                "name": name,
                "runs": 0,
                "accepted": 0,
                "rejected": 0,
                "spend": None,
                "uncounted_tokens": 0,
            },
        )

    for repository_id, name, count in db.execute(
        select(Repository.id, Repository.name, func.count())
        .join(Run, Run.repository_id == Repository.id)
        .where(
            Run.workspace_id == workspace_id,
            Run.queued_at >= start,
            Run.queued_at < end,
        )
        .group_by(Repository.id, Repository.name)
    ):
        row(repository_id, repository_id, name)["runs"] = count
    for repository_id, name, status, count in db.execute(
        select(Repository.id, Repository.name, Task.status, func.count())
        .join(Task, Task.repository_id == Repository.id)
        .where(
            Task.workspace_id == workspace_id,
            Task.finished_at >= start,
            Task.finished_at < end,
            Task.status.in_(_DECIDED),
        )
        .group_by(Repository.id, Repository.name, Task.status)
    ):
        key = "accepted" if status is TaskStatus.ACCEPTED else "rejected"
        row(repository_id, repository_id, name)[key] = count
    for repository_id, name, spend, uncounted in db.execute(
        select(
            UsageLine.repository_id,
            # The name it has now, if it is still there.
            func.coalesce(Repository.name, UsageLine.repository_name),
            func.sum(UsageLine.cost),
            _UNCOUNTED,
        )
        .outerjoin(Repository, Repository.id == UsageLine.repository_id)
        .where(
            UsageLine.workspace_id == workspace_id,
            UsageLine.at >= start,
            UsageLine.at < end,
        )
        .group_by(
            UsageLine.repository_id,
            func.coalesce(Repository.name, UsageLine.repository_name),
        )
    ):
        name = name or "A repository that is no longer known"
        entry = row(repository_id or f"removed:{name}", repository_id, name)
        entry["spend"] = spend
        entry["uncounted_tokens"] = int(uncounted)
    return [
        UsageRepository(**entry)
        for entry in sorted(
            rows.values(), key=lambda e: (e["repository_id"] is None, e["name"])
        )
    ]


def _models(
    db: DbSession, workspace_id: uuid.UUID, start: datetime, end: datetime
) -> list[UsageModel]:
    rows = db.execute(
        select(
            UsageLine.model,
            func.sum(UsageLine.requests),
            func.sum(UsageLine.input_tokens),
            func.sum(UsageLine.output_tokens),
            func.sum(UsageLine.cost),
            _UNCOUNTED,
        )
        .where(
            UsageLine.workspace_id == workspace_id,
            UsageLine.at >= start,
            UsageLine.at < end,
        )
        .group_by(UsageLine.model)
        .order_by(UsageLine.model)
    ).all()
    return [
        UsageModel(
            model=model,
            requests=requests,
            input_tokens=used_in,
            output_tokens=used_out,
            spend=spend,
            uncounted_tokens=int(uncounted),
        )
        for model, requests, used_in, used_out, spend, uncounted in rows
    ]


@router.get("/usage", response_model=UsageOut, responses=_ERRORS)
def read_usage(
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None,
) -> UsageOut:
    """A month's figures. Without `month`, the present one."""
    workspace = access.workspace
    present = month_of(datetime.now(UTC))
    month = month or present
    try:
        start, end = month_bounds(month)
    except ValueError:
        raise ApiError(422, "invalid_month", "That is not a month.") from None

    def count(table, column, *where) -> int:
        return (
            db.scalar(
                select(func.count())
                .select_from(table)
                .where(
                    table.workspace_id == workspace.id,
                    column >= start,
                    column < end,
                    *where,
                )
            )
            or 0
        )

    spent = usage.month_spend(db, workspace.id, month)
    return UsageOut(
        month=month,
        current=month == present,
        months=_months(db, workspace.id, present),
        currency=settings.currency,
        runs=count(Run, Run.queued_at),
        evaluations=count(Evaluation, Evaluation.queued_at),
        tasks_accepted=count(
            Task, Task.finished_at, Task.status == TaskStatus.ACCEPTED
        ),
        tasks_rejected=count(
            Task, Task.finished_at, Task.status == TaskStatus.REJECTED
        ),
        spend=spent.known,
        uncounted_tokens=spent.uncounted_tokens,
        limit=workspace.spending_limit,
        limit_stops=workspace.spending_limit_stops,
        weeks=_weeks(db, workspace.id, start, end),
        rejections=_rejections(db, workspace.id, start, end),
        repositories=_repositories(db, workspace.id, start, end),
        models=_models(db, workspace.id, start, end),
    )


def _limit(db: DbSession, access, currency: str) -> SpendingLimitOut:
    workspace = access.workspace
    month = month_of(datetime.now(UTC))
    spent = usage.month_spend(db, workspace.id, month)
    return SpendingLimitOut(
        limit=workspace.spending_limit,
        stops=workspace.spending_limit_stops,
        currency=currency,
        month=month,
        spent=spent.known,
        uncounted_tokens=spent.uncounted_tokens,
    )


@router.get("/spending-limit", response_model=SpendingLimitOut, responses=_ERRORS)
def read_limit(access: OwnerAccess, db: Db, settings: AppSettings) -> SpendingLimitOut:
    """The workspace's monthly limit on model spend, and this month's spend."""
    return _limit(db, access, settings.currency)


@router.put("/spending-limit", response_model=SpendingLimitOut, responses=_ERRORS)
def set_limit(
    body: SpendingLimitUpdate, access: OwnerAccess, db: Db, settings: AppSettings
) -> SpendingLimitOut:
    """Set the limit, or clear it, and whether reaching it refuses new runs
    and evaluations. Work already going is never stopped by it.
    """
    if body.limit is None and body.stops:
        raise ApiError(
            422,
            "limit_required",
            "Set a limit before choosing that reaching it stops new work.",
        )
    workspace = access.workspace
    workspace.spending_limit = (
        None if body.limit is None else Decimal(body.limit).quantize(Decimal("0.01"))
    )
    workspace.spending_limit_stops = body.stops
    db.flush()
    log(
        db,
        access,
        "spending_limit.changed",
        limit=workspace.spending_limit,
        stops=body.stops,
    )
    logger.info("workspace %s: spending limit changed", workspace.id)
    return _limit(db, access, settings.currency)
