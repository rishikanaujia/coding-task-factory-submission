"""Tests for downloading tasks as SWE-bench style records
(docs/PLATFORM_SLICES.md, P12): a frozen version, and one task.

What a record holds is tested with the code that builds it
(`utils/tests/test_swe_bench.py`). These are about the routes: what is
exported, what is refused, and who may.
"""

from __future__ import annotations

import io
import json
import zipfile

from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import ReviewStatus, Role, Task, TaskStatus
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_members import _fresh
from task_factory.server.tests.test_task_sets import _freeze, _made, _url
from task_factory.server.tests.test_tasks import _package, _run, _task
from task_factory.utils.tests.test_swe_bench import TOML

SWE = {"format": "swe-bench"}
BUG = {"setup/bug.diff": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"}


def _tasks(db: DbSession, owner, *packages: dict) -> list[Task]:
    """Approved tasks of one run, each with a package a record can be made
    from, changed as given.
    """
    run = _run(db, owner[1])
    return [
        _task(
            db,
            run,
            position,
            title=f"Task {position}",
            package=_package(**{"task.toml": TOML, **changes}),
        )
        for position, changes in enumerate(packages, start=1)
    ]


def _files(response) -> dict[str, str]:
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    return {name: archive.read(name).decode() for name in archive.namelist()}


def _version(client, owner, tasks) -> str:
    set_id = _made(client, owner, tasks)
    assert _freeze(client, owner, set_id).status_code == 201
    return f"{_url(owner)}/{set_id}/versions/1/download"


# --- a frozen version --------------------------------------------------------------


def test_a_version_downloads_as_one_record_for_each_task(signed_in, owner, db):
    """TSK-09. The frozen revisions, as records, with what the download was
    made from. Saved, never opened in place, and the same bytes each time.
    """
    tasks = _tasks(db, owner, {}, {})
    url = _version(signed_in, owner, tasks)

    response = signed_in.get(url, params=SWE)

    files = _files(response)
    records = [json.loads(line) for line in files["tasks.jsonl"].splitlines()]
    manifest = json.loads(files["manifest.json"])
    assert sorted(files) == ["README.md", "manifest.json", "tasks.jsonl"]
    assert [r["task_factory"]["task_id"] for r in records] == [str(t.id) for t in tasks]
    assert {r["repo"] for r in records} == {"acme/shop"}
    assert all(r["patch"] == _package()["solution/patch.diff"] for r in records)
    assert (manifest["task_set"], manifest["version"]) == ("Storefront benchmark", 1)
    assert [r["title"] for r in manifest["records"]] == ["Task 1", "Task 2"]
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        'filename="Storefront-benchmark-v1-swe-bench.zip"'
        in response.headers["content-disposition"]
    )
    assert signed_in.get(url, params=SWE).content == response.content


def test_the_records_are_of_the_revision_that_was_frozen(signed_in, owner, db):
    """A task edited after the freeze: version 1 still exports revision 1."""
    from task_factory.server.tests.test_task_sets import _edit

    (task,) = _tasks(db, owner, {})
    url = _version(signed_in, owner, [task])
    _edit(db, task)

    (line,) = _files(signed_in.get(url, params=SWE))["tasks.jsonl"].splitlines()

    made = json.loads(line)
    assert made["task_factory"]["revision"] == 1
    assert "Reworded" not in made["problem_statement"]
    assert made["instance_id"].endswith("-r1")


def test_a_bug_fix_task_is_left_out_of_a_version_and_the_download_says_so(
    signed_in, owner, db
):
    """The rest is exported; the manifest names what is missing and why."""
    tasks = _tasks(db, owner, {}, BUG)
    url = _version(signed_in, owner, tasks)

    files = _files(signed_in.get(url, params=SWE))

    manifest = json.loads(files["manifest.json"])
    assert len(files["tasks.jsonl"].splitlines()) == 1
    assert [
        (t["title"], "planted defect" in t["reason"]) for t in manifest["left_out"]
    ] == [("Task 2", True)]


def test_a_version_of_only_bug_fix_tasks_is_refused_saying_why(signed_in, owner, db):
    """Never an empty download."""
    url = _version(signed_in, owner, _tasks(db, owner, BUG))

    response = signed_in.get(url, params=SWE)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_exportable"
    assert "planted defect" in response.json()["error"]["message"]


def test_a_version_with_a_package_that_cannot_be_made_a_record_downloads_nothing(
    signed_in, owner, db
):
    """Fail closed, as for packages: one task whose package does not say
    what a record needs, and the whole download is refused, also when the
    only other task is one that would have been left out.
    """
    tasks = _tasks(db, owner, {}, {"task.toml": '[task]\nid = "x"\n'}, BUG)
    url = _version(signed_in, owner, tasks)

    response = signed_in.get(url, params=SWE)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "package_unreadable"
    # As packages, the same version still downloads: those need less.
    assert signed_in.get(url).status_code == 200


def test_without_a_format_a_version_downloads_as_packages_as_before(
    signed_in, owner, db
):
    """The default is unchanged, and a format that does not exist is
    refused.
    """
    url = _version(signed_in, owner, _tasks(db, owner, {}))

    assert "task-set.json" in _files(signed_in.get(url))
    assert "task-set.json" in _files(signed_in.get(url, params={"format": "packages"}))
    assert signed_in.get(url, params={"format": "hf"}).status_code == 422


# --- one task ----------------------------------------------------------------------


def test_one_approved_task_downloads_as_one_record(signed_in, owner, db):
    """By the rules its package download has."""
    (task,) = _tasks(db, owner, {})
    url = f"/api/v1/workspaces/{owner[1].id}/tasks/{task.id}/package"

    response = signed_in.get(url, params=SWE)

    files = _files(response)
    (line,) = files["tasks.jsonl"].splitlines()
    assert json.loads(line)["task_factory"]["title"] == "Task 1"
    assert json.loads(files["manifest.json"])["task_id"] == str(task.id)
    assert "swe-bench.zip" in response.headers["content-disposition"]
    assert sorted(_files(signed_in.get(url))) != sorted(files)


def test_a_task_that_is_not_approved_or_does_not_fit_is_not_exported(
    signed_in, owner, db
):
    """Awaiting review: refused as its package is. A bug-fix task: refused,
    saying why. Rejected by the checks: nothing to export.
    """
    run = _run(db, owner[1])
    full = _package(**{"task.toml": TOML})
    waiting = _task(db, run, 1, package=full, review=ReviewStatus.AWAITING)
    bug = _task(db, run, 2, package={**full, **BUG})
    rejected = _task(db, run, 3, TaskStatus.REJECTED)
    base = f"/api/v1/workspaces/{owner[1].id}/tasks"

    answers = {
        name: signed_in.get(f"{base}/{task.id}/package", params=SWE)
        for name, task in (("waiting", waiting), ("bug", bug), ("rejected", rejected))
    }

    assert {n: r.status_code for n, r in answers.items()} == {
        "waiting": 409,
        "bug": 409,
        "rejected": 409,
    }
    assert answers["waiting"].json()["error"]["code"] == "not_approved"
    assert answers["bug"].json()["error"]["code"] == "not_exportable"
    assert "planted defect" in answers["bug"].json()["error"]["message"]
    assert answers["rejected"].json()["error"]["code"] == "no_package"


# --- who may -----------------------------------------------------------------------


def test_the_export_needs_a_session_and_an_editor(signed_in, owner, client, db):
    """No session: 401. A viewer: 403, as for packages."""
    (task,) = _tasks(db, owner, {})
    version = _version(signed_in, owner, [task])
    one = f"/api/v1/workspaces/{owner[1].id}/tasks/{task.id}/package"
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)

    stranger = _fresh(client)
    assert stranger.get(version, params=SWE).status_code == 401
    assert stranger.get(one, params=SWE).status_code == 401
    viewer = sign_in_as(_fresh(client), "vera@example.com")
    assert viewer.get(version, params=SWE).status_code == 403
    assert viewer.get(one, params=SWE).status_code == 403


def test_another_workspaces_tasks_are_not_exported(signed_in, owner, client, db):
    """The same 404 as something that does not exist."""
    (task,) = _tasks(db, owner, {})
    version = _version(signed_in, owner, [task])
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    bob = sign_in_as(_fresh(client), "bob@example.com")
    mine = f"/api/v1/workspaces/{other[1].id}"

    assert bob.get(version, params=SWE).status_code == 404
    assert (
        bob.get(
            version.replace(str(owner[1].id), str(other[1].id)), params=SWE
        ).status_code
        == 404
    )
    assert bob.get(f"{mine}/tasks/{task.id}/package", params=SWE).status_code == 404
