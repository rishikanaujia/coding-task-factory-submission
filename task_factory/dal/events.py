"""Run events: what happened in a run, in order (docs/PLATFORM_SLICES.md, P3).

Both the worker (as a run progresses) and the API (when a queued run is
stopped) record events, so the one rule for numbering them lives here.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Run, RunEvent

# Kinds of event. Text, not an enum in the database: a new kind is then not a
# migration, and a page that does not know a kind still shows its message.
RUN_STARTED = "run_started"
STAGE_STARTED = "stage_started"
PROPOSALS_SELECTED = "proposals_selected"
TASK_STARTED = "task_started"
ATTEMPT_FINISHED = "attempt_finished"
TASK_ACCEPTED = "task_accepted"
TASK_REJECTED = "task_rejected"
STOP_REQUESTED = "stop_requested"
RUN_COMPLETED = "run_completed"
RUN_FAILED = "run_failed"
RUN_STOPPED = "run_stopped"


def add_event(
    db: DbSession,
    run: Run | tuple[uuid.UUID, uuid.UUID],
    kind: str,
    message: str,
    data: dict[str, Any] | None = None,
) -> RunEvent:
    """Record an event with the next number for its run. Does not commit.

    `run` is the run, or its (workspace id, run id).

    The caller must already hold the run's row in this transaction (it has
    updated or locked it), so two writers cannot take the same number. The
    unique (run, number) constraint is the backstop if one ever does not.
    """
    workspace_id, run_id = (run.workspace_id, run.id) if isinstance(run, Run) else run
    last = db.scalar(select(func.max(RunEvent.seq)).where(RunEvent.run_id == run_id))
    event = RunEvent(
        workspace_id=workspace_id,
        run_id=run_id,
        seq=(last or 0) + 1,
        kind=kind,
        message=message,
        data=data,
        # Set here: the database's default is the time the transaction began,
        # which would give several events of one transaction the same time.
        created_at=datetime.now(UTC),
    )
    db.add(event)
    db.flush()
    return event
