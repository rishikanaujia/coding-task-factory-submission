"""A workspace's generation defaults (docs/PLATFORM_SLICES.md, P6c2): what a
new run starts from, and the two values a run has no field for.

An owner changes them. An editor reads them, because the new-run form starts
from them. The whole set is saved together and checked together; what the
values may be is said once, in `utils/generation_defaults.py`.

Nothing here can switch off a check that decides: there is no such value.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter

from task_factory.dal.models import Workspace
from task_factory.server.auditing import log
from task_factory.server.deps import Db, EditorAccess, OwnerAccess
from task_factory.server.schemas import (
    ErrorOut,
    GenerationDefaults,
    GenerationDefaultsOut,
)
from task_factory.utils import generation_defaults as defaults

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["generation defaults"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 422)}


def _out(workspace: Workspace) -> GenerationDefaultsOut:
    stored = workspace.generation_defaults
    recommended = GenerationDefaults(**defaults.RECOMMENDED)
    try:
        values = GenerationDefaults(**defaults.read(stored))
    except defaults.DefaultsInvalid as exc:
        # Shown as unreadable, with the recommended values for the form to
        # start from. No run starts on them: starting one reads the record
        # itself and is refused until an owner saves again.
        logger.warning(
            "the generation defaults of workspace %s cannot be read: %s",
            workspace.id,
            exc,
        )
        return GenerationDefaultsOut(
            values=recommended, recommended=recommended, is_custom=True, unreadable=True
        )
    return GenerationDefaultsOut(
        values=values,
        recommended=recommended,
        is_custom=stored is not None,
        unreadable=False,
    )


@router.get(
    "/generation-defaults", response_model=GenerationDefaultsOut, responses=_ERRORS
)
def read_defaults(access: EditorAccess) -> GenerationDefaultsOut:
    """The values in force, the recommended ones, and whether the workspace
    has set its own. Editors and owners.
    """
    return _out(access.workspace)


@router.put(
    "/generation-defaults", response_model=GenerationDefaultsOut, responses=_ERRORS
)
def save_defaults(
    body: GenerationDefaults, access: OwnerAccess, db: Db
) -> GenerationDefaultsOut:
    """Save the whole set. Runs and checks started from now on use it; a run
    that exists keeps the values it recorded.
    """
    # Checked a second time by the same rules that read it back, so nothing
    # is stored that could not be read.
    access.workspace.generation_defaults = defaults.check(body.model_dump(mode="json"))
    db.flush()
    log(db, access, "defaults.saved")
    return _out(access.workspace)


@router.delete(
    "/generation-defaults", response_model=GenerationDefaultsOut, responses=_ERRORS
)
def reset_defaults(access: OwnerAccess, db: Db) -> GenerationDefaultsOut:
    """Back to the recommended values, by storing none."""
    access.workspace.generation_defaults = None
    db.flush()
    log(db, access, "defaults.reset")
    return _out(access.workspace)
