"""Fixtures for the workers' tests: a database, and a repository to check."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import CheckStatus, Environment, Repository, Workspace
from task_factory.dal.testing import db, engine, session_factory  # noqa: F401
from task_factory.engine.tests.conftest import (  # noqa: F401
    commit_files,
    make_repo,
    shop_repo,
)

ADDRESS = "https://github.com/acme/shop"


@pytest.fixture
def queued(db: DbSession) -> Environment:
    """A repository in a workspace, with one queued check."""
    workspace = Workspace(name="Acme", slug="acme")
    db.add(workspace)
    db.flush()
    repository = Repository(workspace_id=workspace.id, name="shop", address=ADDRESS)
    db.add(repository)
    db.flush()
    check = Environment(
        workspace_id=workspace.id,
        repository_id=repository.id,
        status=CheckStatus.QUEUED,
    )
    db.add(check)
    db.commit()
    return check


@pytest.fixture
def ready_run(db: DbSession, shop_repo, tmp_path):
    """A queued run on a repository whose environment check is ready.

    The check's record is made by the real engine, with the local runner, on
    the small `shop` repository, so a run restores a real environment.
    """
    from task_factory.dal.models import Run, RunStatus
    from task_factory.engine.config import EngineSettings
    from task_factory.engine.runner import LocalRunner
    from task_factory.engine.stages.environment import prepare_environment

    env = prepare_environment(
        str(shop_repo), None, EngineSettings(), LocalRunner(), tmp_path / "check"
    )
    workspace = Workspace(name="Acme", slug="acme")
    db.add(workspace)
    db.flush()
    repository = Repository(workspace_id=workspace.id, name="shop", address=ADDRESS)
    db.add(repository)
    db.flush()
    check = Environment(
        workspace_id=workspace.id,
        repository_id=repository.id,
        status=CheckStatus.READY,
        commit=env.commit,
        engine_env=env.model_dump(mode="json"),
    )
    db.add(check)
    db.flush()
    run = Run(
        workspace_id=workspace.id,
        repository_id=repository.id,
        environment_id=check.id,
        status=RunStatus.QUEUED,
        settings={
            "task_count": 2,
            "types": ["feature", "behaviour_change", "bug_fix"],
            "sizes": ["small", "medium", "large"],
            "max_repairs": 0,
            "validation_runs": 1,
            "blind_solve": False,
            "partial_patch": False,
        },
    )
    db.add(run)
    db.commit()
    return run
