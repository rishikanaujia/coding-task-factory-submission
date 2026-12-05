"""Workspaces. Every other resource lives under one."""

from __future__ import annotations

from fastapi import APIRouter

from task_factory.server.deps import WorkspaceMember
from task_factory.server.schemas import ErrorOut, WorkspaceOut

router = APIRouter(tags=["workspaces"])


@router.get(
    "/workspaces/{workspace_id}",
    response_model=WorkspaceOut,
    responses={401: {"model": ErrorOut}, 404: {"model": ErrorOut}},
)
def get_workspace(access: WorkspaceMember) -> WorkspaceOut:
    workspace = access.workspace
    return WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        slug=workspace.slug,
        role=access.role.value,
    )
