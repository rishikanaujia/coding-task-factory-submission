"""Recording what a request did in the audit log
(docs/PLATFORM_SLICES.md, P14).

A route calls `log` after it has made its change and before it returns, in
the same transaction: the change and its entry are stored together or not
at all. Who did it, and whether an API token acted for them, come from the
request's access and from nowhere else.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit
from task_factory.server.identity import WorkspaceAccess

# (type, id, name as it is now): what something was done to.
Target = tuple[str, uuid.UUID | None, str]


def log(
    db: DbSession,
    access: WorkspaceAccess,
    action: str,
    target: Target | None = None,
    **facts: Any,
) -> None:
    """Write the entry for what this request did. Does not commit."""
    audit.record(
        db,
        access.workspace.id,
        access.user_id,
        action,
        target,
        token_name=access.token_name,
        **facts,
    )
