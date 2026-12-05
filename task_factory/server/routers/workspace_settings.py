"""A workspace's sandbox limits and export settings
(docs/PLATFORM_SLICES.md, P16).

Two records an owner sets for the workspace: the limits a test run is held
to with the Python versions a repository may be built on, and what a
download contains with who may download. Owners change them. Editors read
the limits, because a check follows them; every member reads the export
settings, because a page must know whether it may offer a download.

Each record is checked by its own module in `utils/` when it is saved, by
the same rules that read it back, so nothing is stored that could not be
read. A record that can no longer be read is shown as such; nothing falls
back to the recommended values on its own.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Environment, Workspace
from task_factory.server.auditing import log
from task_factory.server.deps import (
    AppSettings,
    Db,
    EditorAccess,
    OwnerAccess,
    WorkspaceMember,
)
from task_factory.server.errors import ApiError
from task_factory.server.schemas import (
    ErrorOut,
    ExportSettings,
    ExportSettingsOut,
    PythonVersionUse,
    SandboxLimits,
    SandboxLimitsOut,
)
from task_factory.utils import export_settings as exports
from task_factory.utils import sandbox_limits as sandbox

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["workspace settings"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 422)}


def _versions(db: DbSession, workspace_id) -> list[PythonVersionUse]:
    """Each version the server can build on, with how many repositories'
    newest check was built on it.
    """
    newest = (
        select(
            Environment.repository_id,
            func.max(Environment.queued_at).label("queued_at"),
        )
        .where(Environment.workspace_id == workspace_id)
        .group_by(Environment.repository_id)
        .subquery()
    )
    counts = dict(
        db.execute(
            select(Environment.python_version, func.count())
            .join(
                newest,
                (newest.c.repository_id == Environment.repository_id)
                & (newest.c.queued_at == Environment.queued_at),
            )
            .group_by(Environment.python_version)
        ).all()
    )
    return [
        PythonVersionUse(version=version, repositories=counts.get(version, 0))
        for version in sandbox.PYTHON_VERSIONS
    ]


def _sandbox_out(db: DbSession, workspace: Workspace, settings) -> SandboxLimitsOut:
    stored = workspace.sandbox_limits
    recommended = SandboxLimits(**sandbox.RECOMMENDED)
    unreadable = False
    try:
        values = SandboxLimits(**sandbox.read(stored))
    except sandbox.LimitsInvalid as exc:
        # Shown as unreadable, with the recommended ones for the form to
        # start from. No test runs under them: every job reads the record
        # itself and refuses until an owner saves again.
        logger.warning(
            "the sandbox limits of workspace %s cannot be read: %s", workspace.id, exc
        )
        values, unreadable = recommended, True
    return SandboxLimitsOut(
        values=values,
        recommended=recommended,
        is_custom=stored is not None,
        unreadable=unreadable,
        ceilings=dict(settings.sandbox_ceilings),
        versions=_versions(db, workspace.id),
    )


@router.get("/sandbox-limits", response_model=SandboxLimitsOut, responses=_ERRORS)
def read_sandbox(
    access: EditorAccess, db: Db, settings: AppSettings
) -> SandboxLimitsOut:
    """The limits in force, the recommended ones, the server's ceilings and
    how many repositories use each Python version. Editors and owners.
    """
    return _sandbox_out(db, access.workspace, settings)


@router.put("/sandbox-limits", response_model=SandboxLimitsOut, responses=_ERRORS)
def save_sandbox(
    body: SandboxLimits, access: OwnerAccess, db: Db, settings: AppSettings
) -> SandboxLimitsOut:
    """Save the whole set. Checks and edits from now on run under it; a run
    or an evaluation that exists keeps the limits it recorded. A value
    above the server's ceiling is refused.
    """
    try:
        checked = sandbox.check(body.model_dump(mode="json"), settings.sandbox_ceilings)
    except sandbox.LimitsInvalid as exc:
        raise ApiError(422, "invalid_limits", f"Not saved: {exc}.") from None
    access.workspace.sandbox_limits = checked
    db.flush()
    log(db, access, "sandbox_limits.saved", **checked)
    return _sandbox_out(db, access.workspace, settings)


@router.delete("/sandbox-limits", response_model=SandboxLimitsOut, responses=_ERRORS)
def reset_sandbox(
    access: OwnerAccess, db: Db, settings: AppSettings
) -> SandboxLimitsOut:
    """Back to the recommended limits, by storing none."""
    access.workspace.sandbox_limits = None
    db.flush()
    log(db, access, "sandbox_limits.reset")
    return _sandbox_out(db, access.workspace, settings)


def _export_out(workspace: Workspace) -> ExportSettingsOut:
    stored = workspace.export_settings
    recommended = ExportSettings(**exports.RECOMMENDED)
    unreadable = False
    try:
        values = ExportSettings(**exports.read(stored))
    except exports.SettingsInvalid as exc:
        logger.warning(
            "the export settings of workspace %s cannot be read: %s", workspace.id, exc
        )
        values, unreadable = recommended, True
    return ExportSettingsOut(
        values=values,
        recommended=recommended,
        is_custom=stored is not None,
        unreadable=unreadable,
        left_out=exports.left_out(values.model_dump()),
    )


@router.get("/export-settings", response_model=ExportSettingsOut, responses=_ERRORS)
def read_export(access: WorkspaceMember) -> ExportSettingsOut:
    """The settings in force and what a download made now leaves out. Every
    member: a viewer's page must know whether it may offer a download.
    """
    return _export_out(access.workspace)


@router.put("/export-settings", response_model=ExportSettingsOut, responses=_ERRORS)
def save_export(body: ExportSettings, access: OwnerAccess, db: Db) -> ExportSettingsOut:
    """Save the whole set. Downloads from now on follow it; nothing stored
    is changed.
    """
    try:
        before = exports.read(access.workspace.export_settings)
    except exports.SettingsInvalid:
        before = {}
    checked = exports.check(body.model_dump(mode="json"))
    access.workspace.export_settings = checked
    db.flush()
    changed = [name for name, value in checked.items() if before.get(name) != value]
    if changed:
        log(db, access, "export_settings.saved", changed=changed)
    return _export_out(access.workspace)


@router.delete("/export-settings", response_model=ExportSettingsOut, responses=_ERRORS)
def reset_export(access: OwnerAccess, db: Db) -> ExportSettingsOut:
    """Back to the recommended settings, by storing none."""
    access.workspace.export_settings = None
    db.flush()
    log(db, access, "export_settings.reset")
    return _export_out(access.workspace)
