"""Tests for sandbox limits and export settings in the API
(docs/PLATFORM_SLICES.md, P16): saving them, who may, and how downloads and
starts follow them.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit
from task_factory.dal.models import (
    AuditEntry,
    Environment,
    ReviewStatus,
    Role,
    TaskStatus,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_members import _fresh
from task_factory.server.tests.test_runs import _repository
from task_factory.server.tests.test_runs import _start as _start_run
from task_factory.server.tests.test_swe_bench_export import _tasks
from task_factory.server.tests.test_task_sets import _freeze, _made
from task_factory.server.tests.test_tasks import _package, _run, _task
from task_factory.server.tests.test_tokens import _make as _make_token
from task_factory.server.tests.test_tokens import _script
from task_factory.utils import export_settings as exports
from task_factory.utils import sandbox_limits
from task_factory.utils.tests.test_swe_bench import TOML


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _limits(**changes) -> dict:
    return {**sandbox_limits.RECOMMENDED, **changes}


def _export(**changes) -> dict:
    return {**exports.RECOMMENDED, **changes}


def _said(db: DbSession) -> list[str]:
    db.expire_all()
    return [
        audit.describe(e.action, e.facts)
        for e in db.scalars(select(AuditEntry).order_by(AuditEntry.at, AuditEntry.id))
    ]


def _files(response) -> dict[str, str]:
    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    return {name: archive.read(name).decode() for name in archive.namelist()}


# --- sandbox limits ----------------------------------------------------------------


def test_sandbox_limits_start_as_the_recommended_ones_and_are_saved_and_reset(
    signed_in, owner, db
):
    """STG-08. With the server's ceilings and how many repositories use
    each Python version. Saving and resetting are in the audit log.
    """
    repository_id = _repository(signed_in, owner, db)
    db.scalars(select(Environment)).one().python_version = "3.12"
    db.flush()
    url = f"{_base(owner)}/sandbox-limits"

    before = signed_in.get(url).json()
    saved = signed_in.put(
        url, json=_limits(time_limit_minutes=30, memory_gb=8, python_versions=["3.12"])
    )
    reset = signed_in.delete(url).json()

    assert (before["is_custom"], before["unreadable"]) == (False, False)
    assert before["values"] == before["recommended"] == sandbox_limits.RECOMMENDED
    assert before["ceilings"] == {"time_limit_minutes": 60, "memory_gb": 16, "cpus": 8}
    uses = {v["version"]: v["repositories"] for v in before["versions"]}
    assert uses == {"3.9": 0, "3.10": 0, "3.11": 0, "3.12": 1, "3.13": 0}
    assert saved.status_code == 200, saved.text
    assert saved.json()["is_custom"] is True
    assert saved.json()["values"]["python_versions"] == ["3.12"]
    assert (reset["is_custom"], reset["values"]) == (False, sandbox_limits.RECOMMENDED)
    assert _said(db)[-2:] == [
        "Set the sandbox limits: 30 minutes, 8 GB, 2 cores, Python 3.12",
        "Reset the sandbox limits to the recommended ones",
    ]
    assert repository_id


@pytest.mark.parametrize(
    "changes",
    [
        {"memory_gb": 17},
        {"time_limit_minutes": 0},
        {"cpus": 1.5},
        {"python_versions": []},
        {"python_versions": ["2.7"]},
        {"extra": True},
    ],
)
def test_limits_that_make_no_sense_are_not_saved(signed_in, owner, db, changes):
    """Out of range, not whole, no version, an unknown version or name."""
    response = signed_in.put(f"{_base(owner)}/sandbox-limits", json=_limits(**changes))

    assert response.status_code == 422
    db.refresh(owner[1])
    assert owner[1].sandbox_limits is None


def test_a_limit_above_the_servers_ceiling_is_refused_saying_the_ceiling(
    signed_in, owner, db, settings
):
    """Whoever runs the server allows 8 GB at most. The page is told the
    ceiling, and more is not saved.
    """
    object.__setattr__(
        settings,
        "sandbox_ceilings",
        {"time_limit_minutes": 60, "memory_gb": 8, "cpus": 8},
    )
    url = f"{_base(owner)}/sandbox-limits"

    over = signed_in.put(url, json=_limits(memory_gb=12))
    at = signed_in.put(url, json=_limits(memory_gb=8))

    assert over.status_code == 422
    assert over.json()["error"]["code"] == "invalid_limits"
    assert "memory_gb must be from 1 to 8" in over.json()["error"]["message"]
    assert at.status_code == 200 and at.json()["ceilings"]["memory_gb"] == 8


def test_limits_that_can_no_longer_be_read_are_shown_as_such_and_stop_a_start(
    signed_in, owner, db
):
    """Fail closed. The page shows them as unreadable, with the recommended
    ones to start from; a run is refused until an owner saves again, and
    is not started on the recommended ones.
    """
    repository_id = _repository(signed_in, owner, db)
    owner[1].sandbox_limits = {"memory_gb": "plenty"}
    db.flush()

    shown = signed_in.get(f"{_base(owner)}/sandbox-limits").json()
    refused = _start_run(signed_in, owner, repository_id)
    signed_in.put(f"{_base(owner)}/sandbox-limits", json=_limits())
    started = _start_run(signed_in, owner, repository_id)

    assert (shown["unreadable"], shown["is_custom"]) == (True, True)
    assert shown["values"] == sandbox_limits.RECOMMENDED
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "limits_unreadable"
    assert started.status_code == 202, started.text


def test_a_run_records_the_limits_it_was_started_under(signed_in, owner, db):
    """Changing the workspace's limits afterwards does not change the
    run's.
    """
    from task_factory.dal.models import Run

    repository_id = _repository(signed_in, owner, db)
    signed_in.put(f"{_base(owner)}/sandbox-limits", json=_limits(time_limit_minutes=20))

    run_id = _start_run(signed_in, owner, repository_id).json()["id"]
    signed_in.put(f"{_base(owner)}/sandbox-limits", json=_limits(time_limit_minutes=50))

    db.expire_all()
    recorded = db.get(Run, uuid.UUID(run_id)).settings["sandbox"]
    assert recorded["time_limit_minutes"] == 20


# --- export settings ---------------------------------------------------------------


def test_export_settings_start_as_whole_packages_and_say_what_they_leave_out(
    signed_in, owner, db
):
    """STG-09. Saved as a whole; the answer says what a download made now
    leaves out; the audit log says which settings changed.
    """
    url = f"{_base(owner)}/export-settings"

    before = signed_in.get(url).json()
    saved = signed_in.put(
        url, json=_export(include_patch=False, default_format="swe-bench")
    ).json()
    signed_in.put(url, json=_export(include_patch=False, default_format="swe-bench"))
    reset = signed_in.delete(url).json()

    assert before["values"] == before["recommended"] == exports.RECOMMENDED
    assert (before["left_out"], before["is_custom"]) == ([], False)
    assert saved["left_out"] == ["reference patch", "validation evidence"]
    assert saved["values"]["default_format"] == "swe-bench"
    assert reset["values"] == exports.RECOMMENDED
    # Saving the same again is not an act.
    assert _said(db) == [
        "Changed the export settings: default_format, include_patch",
        "Reset the export settings to the recommended ones",
    ]


@pytest.mark.parametrize(
    "changes", [{"default_format": "pdf"}, {"include_patch": "no"}, {"bucket": "x"}]
)
def test_export_settings_that_make_no_sense_are_not_saved(
    signed_in, owner, db, changes
):
    """A format there is not, a switch that is not one, an unknown name."""
    response = signed_in.put(f"{_base(owner)}/export-settings", json=_export(**changes))

    assert response.status_code == 422
    db.refresh(owner[1])
    assert owner[1].export_settings is None


# --- downloads follow them ---------------------------------------------------------


def test_a_download_leaves_out_what_the_workspace_says_and_says_so(
    signed_in, owner, db
):
    """One task, a selection and a frozen version: none holds a patch or
    evidence; each holds the note; each is named as partial; and the audit
    log says what each left out.
    """
    one, two = _tasks(db, owner, {}, {})
    set_id = _made(signed_in, owner, [one, two])
    _freeze(signed_in, owner, set_id)
    signed_in.put(f"{_base(owner)}/export-settings", json=_export(include_patch=False))
    tasks = f"{_base(owner)}/tasks"

    single = signed_in.get(f"{tasks}/{one.id}/package")
    several = signed_in.post(
        f"{tasks}/export", json={"task_ids": [str(one.id), str(two.id)]}
    )
    version = signed_in.get(f"{_base(owner)}/task-sets/{set_id}/versions/1/download")

    for response in (single, several, version):
        files = _files(response)
        assert "LEFT-OUT.md" in files
        assert not any(n.endswith(("patch.diff", "evidence.json")) for n in files)
        assert any(n.endswith("instruction.md") for n in files)
        assert "-partial.zip" in response.headers["content-disposition"]
    assert json.loads(_files(version)["task-set.json"])["left_out"] == [
        "reference patch",
        "validation evidence",
    ]
    assert _said(db)[-3:] == [
        "Downloaded a task as task packages, without the reference patch and the "
        "validation evidence",
        "Downloaded 2 tasks as task packages, without the reference patch and the "
        "validation evidence",
        "Downloaded version 1 of a task set as task packages, without the reference "
        "patch and the validation evidence",
    ]


def test_records_downloaded_without_the_patch_have_an_empty_patch(signed_in, owner, db):
    """As SWE-bench style records: the patch field is empty, the manifest
    says so, and the audit log says the patch was left out.
    """
    (task,) = _tasks(db, owner, {})
    signed_in.put(f"{_base(owner)}/export-settings", json=_export(include_patch=False))

    files = _files(
        signed_in.get(
            f"{_base(owner)}/tasks/{task.id}/package", params={"format": "swe-bench"}
        )
    )

    (line,) = files["tasks.jsonl"].splitlines()
    assert json.loads(line)["patch"] == ""
    assert json.loads(line)["test_patch"]
    assert json.loads(files["manifest.json"])["reference_patch_included"] is False
    assert _said(db)[-1] == (
        "Downloaded a task as SWE-bench style records, without the reference patch"
    )


def test_with_nothing_left_out_a_download_is_what_it_was(signed_in, owner, db):
    """Settings saved with everything in: the same bytes as with none
    saved, the ordinary name, and no note.
    """
    (task,) = _tasks(db, owner, {})
    url = f"{_base(owner)}/tasks/{task.id}/package"
    before = signed_in.get(url)

    signed_in.put(f"{_base(owner)}/export-settings", json=_export())
    after = signed_in.get(url)

    assert after.content == before.content
    assert "partial" not in after.headers["content-disposition"]
    assert "LEFT-OUT.md" not in _files(after)


def test_a_task_awaiting_review_downloads_only_where_the_workspace_allows_it(
    signed_in, owner, db
):
    """TSK-08. With "only approved" off, an accepted task nobody has
    reviewed can be downloaded. One rejected in review never can, and one
    the checks rejected has nothing to download.
    """
    run = _run(db, owner[1])
    full = _package(**{"task.toml": TOML})
    waiting = _task(db, run, 1, package=full, review=ReviewStatus.AWAITING)
    rejected = _task(db, run, 2, package=full, review=ReviewStatus.REJECTED)
    failed = _task(db, run, 3, TaskStatus.REJECTED)
    tasks = f"{_base(owner)}/tasks"

    def codes() -> list[int]:
        return [
            signed_in.get(f"{tasks}/{t.id}/package").status_code
            for t in (waiting, rejected, failed)
        ]

    strict = codes()
    signed_in.put(f"{_base(owner)}/export-settings", json=_export(only_approved=False))
    relaxed = codes()
    both = signed_in.post(
        f"{tasks}/export", json={"task_ids": [str(waiting.id), str(rejected.id)]}
    )
    one = signed_in.post(f"{tasks}/export", json={"task_ids": [str(waiting.id)]})

    assert strict == [409, 409, 409]
    assert relaxed == [200, 409, 409]
    assert both.status_code == 422
    assert "rejected in review" in both.json()["error"]["message"]
    assert one.status_code == 200


def test_a_viewer_downloads_only_where_the_workspace_allows_it(
    signed_in, owner, client, db
):
    """Off: refused, as before. On: a viewer, and an API token with read
    access, download what they can already read. They still cannot change
    anything.
    """
    (task,) = _tasks(db, owner, {})
    set_id = _made(signed_in, owner, [task])
    _freeze(signed_in, owner, set_id)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    viewer = sign_in_as(_fresh(client), "vera@example.com")
    token = _script(
        signed_in, _make_token(signed_in, owner, level="read").json()["token"]
    )
    urls = [
        f"{_base(owner)}/tasks/{task.id}/package",
        f"{_base(owner)}/task-sets/{set_id}/versions/1/download",
    ]

    before = [who.get(url).status_code for who in (viewer, token) for url in urls]
    signed_in.put(
        f"{_base(owner)}/export-settings", json=_export(viewers_can_download=True)
    )
    after = [who.get(url).status_code for who in (viewer, token) for url in urls]
    selection = viewer.post(
        f"{_base(owner)}/tasks/export", json={"task_ids": [str(task.id)]}
    )

    assert before == [403] * 4
    assert after == [200] * 4
    assert selection.status_code == 200
    assert (
        viewer.post(
            f"{_base(owner)}/tasks/{task.id}/approve", json={"revision": 1}
        ).status_code
        == 403
    )
    assert (
        viewer.put(f"{_base(owner)}/export-settings", json=_export()).status_code == 403
    )


def test_export_settings_that_can_no_longer_be_read_stop_every_download(
    signed_in, owner, db
):
    """Fail closed: not the recommended settings in their place, which
    might hand out a patch the workspace meant to keep back.
    """
    (task,) = _tasks(db, owner, {})
    owner[1].export_settings = {"include_patch": "maybe"}
    db.flush()

    response = signed_in.get(f"{_base(owner)}/tasks/{task.id}/package")
    shown = signed_in.get(f"{_base(owner)}/export-settings").json()

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "export_settings_unreadable"
    assert shown["unreadable"] is True


# --- who may -----------------------------------------------------------------------

ROUTES = ("sandbox-limits", "export-settings")


def test_the_settings_need_a_session(client, owner):
    """Every route answers 401 without one."""
    for route in ROUTES:
        url = f"{_base(owner)}/{route}"
        assert client.get(url).status_code == 401
        assert client.put(url, json={}).status_code == 401
        assert client.delete(url).status_code == 401


def test_an_editor_reads_the_settings_and_cannot_change_them(
    signed_in, owner, client, db
):
    """A check and a download follow them, so an editor may see them. A
    viewer may not.
    """
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    editor = sign_in_as(_fresh(client), "edith@example.com")
    viewer = sign_in_as(_fresh(client), "vera@example.com")
    bodies = {"sandbox-limits": _limits(), "export-settings": _export()}

    for route in ROUTES:
        url = f"{_base(owner)}/{route}"
        assert editor.get(url).status_code == 200
        assert editor.put(url, json=bodies[route]).status_code == 403
        assert editor.delete(url).status_code == 403
        # A viewer's page must know whether it may offer a download.
        assert viewer.get(url).status_code == (
            200 if route == "export-settings" else 403
        )
    db.refresh(owner[1])
    assert owner[1].sandbox_limits is None and owner[1].export_settings is None


def test_another_workspaces_settings_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there."""
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    bob = sign_in_as(_fresh(client), "bob@example.com")

    for route in ROUTES:
        url = f"{_base(owner)}/{route}"
        assert bob.get(url).status_code == 404
        assert bob.put(url, json={}).status_code == 404
        assert bob.delete(url).status_code == 404
