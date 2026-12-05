"""API tokens, as the scheduler needs them (docs/PLATFORM_SLICES.md, P6f).

Making a token and deciding what one may do belong to the API
(`server/tokens.py`). This is the one thing done on a timer, by a worker,
which may not import the API.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import ApiToken, Workspace

# A token nobody has used for this long is revoked, if the workspace says so.
# Long enough for a monthly job; short enough that a forgotten token does
# not stay usable until it expires.
UNUSED_DAYS = 60


def revoke_unused(db: DbSession, now: datetime | None = None) -> int:
    """Revoke tokens nobody has used for `UNUSED_DAYS`, in workspaces whose
    owners asked for that. A token never used counts from when it was made.
    Returns how many. Commits.
    """
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=UNUSED_DAYS)
    workspaces = select(Workspace.id).where(Workspace.revoke_unused_tokens.is_(True))
    revoked = db.execute(
        update(ApiToken)
        .where(
            ApiToken.revoked_at.is_(None),
            ApiToken.workspace_id.in_(workspaces),
            func.coalesce(ApiToken.last_used_at, ApiToken.created_at) < cutoff,
        )
        .values(revoked_at=now)
        .returning(ApiToken.id)
    ).all()
    db.commit()
    return len(revoked)
