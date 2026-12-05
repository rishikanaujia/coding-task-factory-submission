"""The home page (docs/PLATFORM_SLICES.md, P6d): what needs someone, what is
running, and the month's figures.

Everything here is read from records that already exist, at the moment it
is asked for. Nothing is stored, and nothing is estimated: a figure with
nothing behind it is reported as none.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    ModelCredential,
    ModelTest,
    Repository,
    ReviewDecision,
    ReviewStatus,
    Role,
    Run,
    RunStatus,
    Task,
    TaskReview,
    TaskStatus,
    UsageLine,
)
from task_factory.server.deps import AppSettings, Db, WorkspaceMember
from task_factory.server.routers.runs import ACTIVE, _summary
from task_factory.server.schemas import (
    AttentionItem,
    ErrorOut,
    HomeOut,
    MonthFigures,
)
from task_factory.utils import generation_defaults

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["home"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 404)}

# A failed run is news for this long. After that it is history, on the runs
# page.
RUN_FAILED_DAYS = 7
_RANK = {Role.OWNER: 3, Role.EDITOR: 2, Role.VIEWER: 1}


def _one(count: int, rows: list) -> tuple[str | None, str | None]:
    """(name, detail) when there is exactly one to name; otherwise neither."""
    return (rows[0][0], rows[0][1]) if count == 1 and rows else (None, None)


def _attention(
    db: DbSession, workspace_id: uuid.UUID, stored_defaults: object, role: Role
) -> list[AttentionItem]:
    items: list[AttentionItem] = []
    now = datetime.now(UTC)

    waiting = db.scalar(
        select(func.count())
        .select_from(Task)
        .where(
            Task.workspace_id == workspace_id,
            Task.status == TaskStatus.ACCEPTED,
            Task.review_status == ReviewStatus.AWAITING,
        )
    )
    if waiting:
        items.append(
            AttentionItem(
                kind="review_waiting",
                count=waiting,
                name=None,
                detail=None,
                link="/review",
            )
        )

    # Each repository's newest check, where that check failed.
    newest = (
        select(
            Environment.repository_id,
            func.max(Environment.queued_at).label("queued_at"),
        )
        .where(Environment.workspace_id == workspace_id)
        .group_by(Environment.repository_id)
        .subquery()
    )
    failed_checks = db.execute(
        select(Repository.name, Environment.error, Repository.id)
        .join(Environment, Environment.repository_id == Repository.id)
        .join(
            newest,
            (newest.c.repository_id == Environment.repository_id)
            & (newest.c.queued_at == Environment.queued_at),
        )
        .where(
            Repository.workspace_id == workspace_id,
            Environment.status == CheckStatus.FAILED,
        )
        .order_by(Repository.name)
    ).all()
    if failed_checks:
        name, detail = _one(len(failed_checks), failed_checks)
        items.append(
            AttentionItem(
                kind="check_failed",
                count=len(failed_checks),
                name=name,
                detail=detail,
                link=(
                    f"/repositories/{failed_checks[0][2]}"
                    if len(failed_checks) == 1
                    else "/repositories"
                ),
            )
        )

    # A run that failed lately, on a repository with no run since.
    later = Run.__table__.alias("later")
    failed_runs = db.execute(
        select(Repository.name, Run.error, Run.id)
        .join(Repository, Repository.id == Run.repository_id)
        .where(
            Run.workspace_id == workspace_id,
            Run.status == RunStatus.FAILED,
            Run.finished_at >= now - timedelta(days=RUN_FAILED_DAYS),
            ~select(later.c.id)
            .where(
                later.c.repository_id == Run.repository_id,
                later.c.queued_at > Run.queued_at,
            )
            .exists(),
        )
        .order_by(Run.finished_at.desc())
    ).all()
    if failed_runs:
        name, detail = _one(len(failed_runs), failed_runs)
        items.append(
            AttentionItem(
                kind="run_failed",
                count=len(failed_runs),
                name=name,
                detail=detail,
                link=(
                    f"/runs/{failed_runs[0][2]}"
                    if len(failed_runs) == 1
                    else "/runs?status=failed"
                ),
            )
        )

    if role is Role.OWNER:
        # Settings are the owner's, so what is wrong with them is too.
        failing = db.execute(
            select(ModelCredential.name, ModelCredential.test_message)
            .where(
                ModelCredential.workspace_id == workspace_id,
                ModelCredential.test_status == ModelTest.FAILED,
                ModelCredential.default_for_author.is_(True)
                | ModelCredential.default_for_designer.is_(True),
            )
            .order_by(ModelCredential.name)
        ).all()
        if failing:
            name, _ = _one(len(failing), failing)
            items.append(
                AttentionItem(
                    kind="model_failing",
                    count=len(failing),
                    name=name,
                    # A provider's refusal is not repeated here; the models
                    # page shows it.
                    detail=None,
                    link="/settings/models",
                )
            )
        try:
            generation_defaults.read(stored_defaults)
        except generation_defaults.DefaultsInvalid:
            items.append(
                AttentionItem(
                    kind="defaults_unreadable",
                    count=1,
                    name=None,
                    detail=None,
                    link="/settings/defaults",
                )
            )

    if _RANK[role] >= _RANK[Role.EDITOR]:
        has_repository = db.scalar(
            select(Repository.id)
            .where(Repository.workspace_id == workspace_id)
            .limit(1)
        )
        if has_repository is None:
            items.append(
                AttentionItem(
                    kind="no_repository",
                    count=1,
                    name=None,
                    detail=None,
                    link="/repositories/new",
                )
            )
    return items


def _running(db: DbSession, workspace_id: uuid.UUID):
    runs = db.scalars(
        select(Run)
        .where(Run.workspace_id == workspace_id, Run.status.in_(ACTIVE))
        .order_by(Run.queued_at.desc(), Run.id)
    ).all()
    by_run: dict[uuid.UUID, dict[TaskStatus, int]] = {}
    if runs:
        rows = db.execute(
            select(Task.run_id, Task.status, func.count())
            .where(Task.run_id.in_([run.id for run in runs]))
            .group_by(Task.run_id, Task.status)
        )
        for run_id, status, count in rows:
            by_run.setdefault(run_id, {})[status] = count
    return [_summary(run, by_run.get(run.id, {})) for run in runs]


def _tokens(recorded: object) -> int | None:
    """Tokens one run reported, or None if it reported none."""
    if not isinstance(recorded, dict):
        return None
    counts = [
        entry.get(name)
        for entry in recorded.values()
        if isinstance(entry, dict)
        for name in ("input_tokens", "output_tokens")
    ]
    known = [n for n in counts if isinstance(n, int) and not isinstance(n, bool)]
    return sum(known) if known else None


def _month(db: DbSession, workspace_id: uuid.UUID, currency: str) -> MonthFigures:
    now = datetime.now(UTC)
    since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    runs = db.execute(
        select(Run.id, Run.models).where(
            Run.workspace_id == workspace_id, Run.queued_at >= since
        )
    ).all()
    decided = dict(
        db.execute(
            select(Task.status, func.count())
            .where(
                Task.workspace_id == workspace_id,
                Task.finished_at >= since,
                Task.status.in_((TaskStatus.ACCEPTED, TaskStatus.REJECTED)),
            )
            .group_by(Task.status)
        ).all()
    )
    approved = db.scalar(
        select(func.count(func.distinct(TaskReview.task_id)))
        .join(Task, Task.id == TaskReview.task_id)
        .where(
            TaskReview.workspace_id == workspace_id,
            TaskReview.decision == ReviewDecision.APPROVED,
            TaskReview.created_at >= since,
            # Still approved now: a later rejection, or an edit, undoes it.
            Task.review_status == ReviewStatus.APPROVED,
        )
    )
    tokens = [n for n in (_tokens(models) for _, models in runs) if n is not None]
    return MonthFigures(
        since=since,
        runs_started=len(runs),
        tasks_accepted=decided.get(TaskStatus.ACCEPTED, 0),
        tasks_rejected=decided.get(TaskStatus.REJECTED, 0),
        tasks_approved=approved or 0,
        model_tokens=sum(tokens) if tokens else None,
        model_spend=db.scalar(
            # The sum of nothing is NULL: no work with a known cost.
            select(func.sum(UsageLine.cost)).where(
                UsageLine.workspace_id == workspace_id, UsageLine.at >= since
            )
        ),
        currency=currency,
    )


@router.get("/home", response_model=HomeOut, responses=_ERRORS)
def home(access: WorkspaceMember, db: Db, settings: AppSettings) -> HomeOut:
    """What needs someone, what is running, and this month's figures."""
    workspace = access.workspace
    return HomeOut(
        attention=_attention(
            db, workspace.id, workspace.generation_defaults, access.role
        ),
        running=_running(db, workspace.id),
        month=_month(db, workspace.id, settings.currency),
    )
