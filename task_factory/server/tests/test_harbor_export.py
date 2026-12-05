"""Tests for downloading tasks as Harbor tasks (docs/SRS.md, TSK-15): one
task, and a frozen version.

What a Harbor task holds is tested with the code that builds it
(`utils/tests/test_harbor.py`). These are about the routes: what is
exported, with which licence, what is refused, and who may.
"""

from __future__ import annotations

import io
import json
import stat
import tomllib
import zipfile

from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit
from task_factory.dal.models import AuditEntry, ReviewStatus, Role, Task, TaskStatus
from task_factory.server.tests.conftest import add_member, sign_in_as
from task_factory.server.tests.test_members import _fresh
from task_factory.server.tests.test_task_sets import _freeze, _made, _url
from task_factory.server.tests.test_tasks import _run, _task
from task_factory.utils import export_settings as exports
from task_factory.utils.tests.test_harbor import PATCH, TOML, package

HARBOR = {"format": "harbor"}
BUG = {"setup/bug.diff": PATCH}
FOLDER = "001-add-discounts"


def _tasks(db: DbSession, owner, *changes: dict, license: str | None = None):
    """Approved tasks of one run, each with a package a Harbor task can be
    made from, changed as given; their repository has `license`.
    """
    run = _run(db, owner[1])
    run.repository.license = license
    tasks = []
    for position, change in enumerate(changes, start=1):
        toml = TOML.replace("001-add-discounts", f"{position:03d}-add-discounts")
        tasks.append(
            _task(
                db,
                run,
                position,
                title=f"Task {position}",
                package=package(toml, **change),
            )
        )
    db.flush()
    return tasks


def _unzip(response) -> tuple[dict[str, str], dict[str, int]]:
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    return (
        {name: archive.read(name).decode() for name in archive.namelist()},
        {info.filename: info.external_attr >> 16 for info in archive.infolist()},
    )


def _one(owner, task: Task) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/tasks/{task.id}/package"


# --- one task ----------------------------------------------------------------------


def test_one_approved_task_downloads_as_a_harbor_task_with_its_licence(
    signed_in, owner, db
):
    """TSK-15. The task's folder, runnable as it is, the repository's
    licence in its metadata, and a manifest. The same bytes each time.
    """
    (task,) = _tasks(db, owner, {}, license="BSD-3-Clause")

    response = signed_in.get(_one(owner, task), params=HARBOR)

    files, modes = _unzip(response)
    meta = tomllib.loads(files[f"{FOLDER}/task.toml"])["metadata"]
    manifest = json.loads(files["manifest.json"])
    assert meta["license"] == "BSD-3-Clause"
    assert files[f"{FOLDER}/solution/patch.diff"] == PATCH
    assert modes[f"{FOLDER}/solution/solve.sh"] & stat.S_IXUSR
    assert modes[f"{FOLDER}/tests/test.sh"] & stat.S_IXUSR
    assert manifest["task_id"] == str(task.id)
    assert [t["folder"] for t in manifest["tasks"]] == [FOLDER]
    assert (
        'filename="001-add-discounts-harbor.zip"'
        in (response.headers["content-disposition"])
    )
    assert signed_in.get(_one(owner, task), params=HARBOR).content == response.content


def test_without_a_recorded_licence_the_task_says_so(signed_in, owner, db):
    (task,) = _tasks(db, owner, {})

    files, _ = _unzip(signed_in.get(_one(owner, task), params=HARBOR))

    meta = tomllib.loads(files[f"{FOLDER}/task.toml"])["metadata"]
    assert meta["license"] == "not recorded"


def test_a_task_that_is_not_approved_or_does_not_fit_is_not_exported(
    signed_in, owner, db
):
    """Awaiting review: refused as its package is. A bug-fix task: refused,
    saying why. Rejected by the checks: nothing to export.
    """
    run = _run(db, owner[1])
    waiting = _task(db, run, 1, package=package(), review=ReviewStatus.AWAITING)
    bug = _task(db, run, 2, package=package(**BUG))
    rejected = _task(db, run, 3, TaskStatus.REJECTED)

    answers = {
        name: signed_in.get(_one(owner, task), params=HARBOR)
        for name, task in (("waiting", waiting), ("bug", bug), ("rejected", rejected))
    }

    assert {n: r.status_code for n, r in answers.items()} == {
        "waiting": 409,
        "bug": 409,
        "rejected": 409,
    }
    assert answers["waiting"].json()["error"]["code"] == "not_approved"
    assert answers["bug"].json()["error"]["code"] == "not_exportable"
    assert "bug-fix" in answers["bug"].json()["error"]["message"]
    assert answers["rejected"].json()["error"]["code"] == "no_package"


def test_a_workspace_that_leaves_out_the_patch_gets_no_harbor_task(
    signed_in, owner, db
):
    """A Harbor task without its solution cannot be checked with the oracle
    agent: refused, saying why, never written without it.
    """
    (task,) = _tasks(db, owner, {})
    settings = f"/api/v1/workspaces/{owner[1].id}/export-settings"
    signed_in.put(settings, json={**exports.RECOMMENDED, "include_patch": False})

    response = signed_in.get(_one(owner, task), params=HARBOR)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_exportable"
    assert "oracle" in response.json()["error"]["message"]


def test_harbor_can_be_the_format_offered_first(signed_in, owner):
    settings = f"/api/v1/workspaces/{owner[1].id}/export-settings"

    saved = signed_in.put(
        settings, json={**exports.RECOMMENDED, "default_format": "harbor"}
    )

    assert saved.status_code == 200, saved.text
    assert saved.json()["values"]["default_format"] == "harbor"


def test_the_download_is_in_the_audit_log(signed_in, owner, db):
    (task,) = _tasks(db, owner, {})

    signed_in.get(_one(owner, task), params=HARBOR)

    db.expire_all()
    said = [
        audit.describe(e.action, e.facts)
        for e in db.scalars(
            select(AuditEntry).where(AuditEntry.action == "export.task")
        )
    ]
    assert said == ["Downloaded a task as Harbor tasks"]


# --- a frozen version --------------------------------------------------------------


def _version(client, owner, tasks) -> str:
    set_id = _made(client, owner, tasks)
    assert _freeze(client, owner, set_id).status_code == 201
    return f"{_url(owner)}/{set_id}/versions/1/download"


def test_a_version_downloads_as_a_harbor_task_for_each_task(signed_in, owner, db):
    """Each task's folder, and a bug-fix task listed as left out with why."""
    tasks = _tasks(db, owner, {}, {}, BUG, license="MIT")
    url = _version(signed_in, owner, tasks)

    response = signed_in.get(url, params=HARBOR)

    files, _ = _unzip(response)
    manifest = json.loads(files["manifest.json"])
    assert [t["folder"] for t in manifest["tasks"]] == [
        "001-add-discounts",
        "002-add-discounts",
    ]
    assert {t["license"] for t in manifest["tasks"]} == {"MIT"}
    assert [t["title"] for t in manifest["left_out"]] == ["Task 3"]
    assert (manifest["task_set"], manifest["version"]) == ("Storefront benchmark", 1)
    assert "-v1-harbor.zip" in response.headers["content-disposition"]


def test_a_version_of_only_bug_fix_tasks_is_refused_saying_why(signed_in, owner, db):
    url = _version(signed_in, owner, _tasks(db, owner, BUG))

    response = signed_in.get(url, params=HARBOR)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_exportable"


# --- who may -----------------------------------------------------------------------


def test_the_export_needs_a_session_and_an_editor(signed_in, owner, client, db):
    """No session: 401. A viewer: 403, as for packages."""
    (task,) = _tasks(db, owner, {})
    version = _version(signed_in, owner, [task])
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)

    stranger = _fresh(client)
    assert stranger.get(_one(owner, task), params=HARBOR).status_code == 401
    assert stranger.get(version, params=HARBOR).status_code == 401
    viewer = sign_in_as(_fresh(client), "vera@example.com")
    assert viewer.get(_one(owner, task), params=HARBOR).status_code == 403
    assert viewer.get(version, params=HARBOR).status_code == 403


# --- the repository's licence ------------------------------------------------------


def test_an_editor_records_a_repositorys_licence_and_can_clear_it(signed_in, owner, db):
    """Saved as typed, trimmed; empty clears it."""
    run = _run(db, owner[1])
    url = f"/api/v1/workspaces/{owner[1].id}/repositories/{run.repository_id}"

    saved = signed_in.patch(url, json={"license": "  Apache-2.0 "})
    cleared = signed_in.patch(url, json={"license": ""})

    assert saved.status_code == 200, saved.text
    assert saved.json()["license"] == "Apache-2.0"
    assert cleared.json()["license"] is None
    assert signed_in.get(url).json()["license"] is None
