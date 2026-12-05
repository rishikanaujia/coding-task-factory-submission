"""A task's revisions: how one is added, and how a task comes to point at it.

Used by the worker, when a run accepts a task, and by the tests. A member's
edit will go through here too (slice P5b), so the rule for numbering revisions
and for what a new one does to the task's review is in one place.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    ReviewStatus,
    RevisionOrigin,
    Task,
    TaskRevision,
)
from task_factory.utils.task_package import search_parts


def add_revision(
    db: DbSession,
    task_id: uuid.UUID,
    workspace_id: uuid.UUID,
    package: dict[str, str],
    origin: RevisionOrigin = RevisionOrigin.GENERATED,
    created_by: uuid.UUID | None = None,
) -> TaskRevision:
    """Add the next revision of a task and make it the current one. Does not
    commit.

    The task then awaits review, whatever was decided about the revision
    before: a decision is about what was read, and this is something else.

    The caller must hold the task's row in this transaction (it has updated
    or locked it, or has just created it), so two writers cannot take the
    same number. The unique (task, number) constraint is the backstop.
    """
    last = db.scalar(
        select(func.max(TaskRevision.number)).where(TaskRevision.task_id == task_id)
    )
    revision = TaskRevision(
        workspace_id=workspace_id,
        task_id=task_id,
        number=(last or 0) + 1,
        origin=origin,
        package=package,
        created_by=created_by,
        created_at=datetime.now(UTC),
    )
    db.add(revision)
    db.flush()
    # What search finds the task by is what its current revision says.
    requirement, tests = search_parts(package)
    db.execute(
        update(Task)
        .where(Task.id == task_id)
        .values(
            current_revision=revision.number,
            review_status=ReviewStatus.AWAITING,
            search_requirement=requirement,
            search_tests=tests,
        )
    )
    return revision
