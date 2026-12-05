"""The audit log: reading it and downloading it
(docs/PLATFORM_SLICES.md, P14).

Owners only. These two routes read; nothing here, or anywhere in the API,
changes or removes an entry, and a test scans for that. Entries are written
by the routes that make each change (`server/auditing.py`).

An entry is shown as data. Its words are built by `dal/audit.describe` from
its stored facts; a name in it may be model-written (a task's title), so the
page shows it as text and the download writes it with `csv_cell`.
"""

from __future__ import annotations

import csv
import io
import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit
from task_factory.dal.models import (
    AuditEntry,
    Evaluation,
    Repository,
    Run,
    Schedule,
    Task,
    TaskSet,
)
from task_factory.server.auditing import log
from task_factory.server.deps import AppSettings, Db, OwnerAccess
from task_factory.server.errors import ApiError
from task_factory.server.routers.evaluations import csv_cell
from task_factory.server.schemas import (
    AuditEntryOut,
    AuditKind,
    AuditOut,
    AuditTarget,
    ErrorOut,
    UserRef,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["audit"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 422)}

# Entries on one page of the list.
PAGE = 50
# The most entries one download may hold. A log is filtered by period; a
# download of everything a busy workspace ever did is refused, saying so,
# rather than cut short without a word.
DOWNLOAD_MAX = 20000

# The things an entry can lead to, while they exist.
_LINKED = {
    "run": Run,
    "repository": Repository,
    "evaluation": Evaluation,
    "task": Task,
    "task_set": TaskSet,
    "schedule": Schedule,
}


def _matching(
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | None,
    tokens: bool,
    kind: str | None,
    since: date | None,
    until: date | None,
) -> list:
    """The conditions the filters stand for. Dates are whole days in UTC."""
    if since and until and until < since:
        raise ApiError(422, "invalid_period", "The period ends before it starts.")
    where = [AuditEntry.workspace_id == workspace_id]
    if user_id is not None:
        where.append(AuditEntry.user_id == user_id)
    if tokens:
        where.append(AuditEntry.token_name.is_not(None))
    if kind is not None:
        where.append(AuditEntry.kind == kind)
    if since is not None:
        where.append(AuditEntry.at >= datetime.combine(since, time.min, UTC))
    if until is not None:
        where.append(
            AuditEntry.at < datetime.combine(until, time.min, UTC) + timedelta(days=1)
        )
    return where


def _existing(db: DbSession, workspace_id: uuid.UUID, entries) -> set[uuid.UUID]:
    """The ids, among what these entries were done to, of things that are
    still there. An entry leads only to something that exists.
    """
    found: set[uuid.UUID] = set()
    for kind, model in _LINKED.items():
        ids = {e.target_id for e in entries if e.target_type == kind and e.target_id}
        if ids:
            found.update(
                db.scalars(
                    select(model.id).where(
                        model.id.in_(ids), model.workspace_id == workspace_id
                    )
                )
            )
    return found


def _out(entry: AuditEntry, existing: set[uuid.UUID]) -> AuditEntryOut:
    return AuditEntryOut(
        id=entry.id,
        at=entry.at,
        user=UserRef(id=entry.user_id, name=entry.user_name) if entry.user_id else None,
        user_name=entry.user_name,
        token_name=entry.token_name,
        schedule_name=entry.schedule_name,
        action=entry.action,
        kind=entry.kind,
        text=audit.describe(entry.action, entry.facts),
        target=(
            AuditTarget(
                type=entry.target_type,
                id=entry.target_id,
                name=entry.target_name,
                exists=entry.target_id in existing,
            )
            if entry.target_type
            else None
        ),
    )


@router.get("/audit", response_model=AuditOut, responses=_ERRORS)
def read_audit(
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    user_id: Annotated[uuid.UUID | None, Query()] = None,
    tokens: Annotated[bool, Query()] = False,
    kind: Annotated[AuditKind | None, Query()] = None,
    since: Annotated[date | None, Query()] = None,
    until: Annotated[date | None, Query()] = None,
    before: Annotated[uuid.UUID | None, Query()] = None,
) -> AuditOut:
    """A page of entries, newest first. `before` is the id of the last entry
    of the page before, for the next one.
    """
    workspace_id = access.workspace.id
    where = _matching(workspace_id, user_id, tokens, kind, since, until)
    total = db.scalar(select(func.count()).select_from(AuditEntry).where(*where)) or 0
    page = list(where)
    if before is not None:
        last = db.execute(
            select(AuditEntry.at, AuditEntry.id).where(
                AuditEntry.id == before, AuditEntry.workspace_id == workspace_id
            )
        ).first()
        if last is None:
            raise ApiError(422, "invalid_page", "That page does not exist.")
        # Two entries can share a moment: the id decides between them.
        page.append(
            (AuditEntry.at < last.at)
            | ((AuditEntry.at == last.at) & (AuditEntry.id < last.id))
        )
    entries = db.scalars(
        select(AuditEntry)
        .where(*page)
        .order_by(AuditEntry.at.desc(), AuditEntry.id.desc())
        .limit(PAGE + 1)
    ).all()
    shown = entries[:PAGE]
    existing = _existing(db, workspace_id, shown)
    # Everyone who appears in the log, to filter by: also people who have
    # since left, under their name as it was.
    people = db.execute(
        select(AuditEntry.user_id, func.max(AuditEntry.user_name))
        .where(AuditEntry.workspace_id == workspace_id, AuditEntry.user_id.is_not(None))
        .group_by(AuditEntry.user_id)
        .order_by(func.max(AuditEntry.user_name))
    ).all()
    return AuditOut(
        entries=[_out(entry, existing) for entry in shown],
        total=total,
        more=len(entries) > PAGE,
        people=[UserRef(id=user, name=name) for user, name in people],
        first_at=db.scalar(
            select(func.min(AuditEntry.at)).where(
                AuditEntry.workspace_id == workspace_id
            )
        ),
        retention_days=settings.audit_retention_days,
    )


@router.get(
    "/audit/download",
    response_class=Response,
    responses={**_ERRORS, 200: {"content": {"text/csv": {}}}},
)
def download_audit(
    access: OwnerAccess,
    db: Db,
    user_id: Annotated[uuid.UUID | None, Query()] = None,
    tokens: Annotated[bool, Query()] = False,
    kind: Annotated[AuditKind | None, Query()] = None,
    since: Annotated[date | None, Query()] = None,
    until: Annotated[date | None, Query()] = None,
) -> Response:
    """The entries that match the filters, as a CSV, newest first. The
    download is itself recorded.
    """
    workspace_id = access.workspace.id
    where = _matching(workspace_id, user_id, tokens, kind, since, until)
    total = db.scalar(select(func.count()).select_from(AuditEntry).where(*where)) or 0
    if total > DOWNLOAD_MAX:
        raise ApiError(
            422,
            "too_many_entries",
            f"That is {total} entries. One download can hold {DOWNLOAD_MAX}: "
            "choose a shorter period.",
        )
    entries = db.scalars(
        select(AuditEntry)
        .where(*where)
        .order_by(AuditEntry.at.desc(), AuditEntry.id.desc())
    ).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["When (UTC)", "Who", "Through", "Kind", "Action", "On"])
    for entry in entries:
        through = (
            f"API token: {entry.token_name}"
            if entry.token_name
            else f"Schedule: {entry.schedule_name}"
            if entry.schedule_name
            else ""
        )
        writer.writerow(
            [
                entry.at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                csv_cell(entry.user_name),
                csv_cell(through),
                entry.kind,
                csv_cell(audit.describe(entry.action, entry.facts)),
                csv_cell(entry.target_name),
            ]
        )
    log(db, access, "export.audit_log", entries=len(entries))
    logger.info(
        "user %s downloaded %d audit entries of workspace %s",
        access.user_id,
        len(entries),
        workspace_id,
    )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="audit-log.csv"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
