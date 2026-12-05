"""Tests for the task library, the task page's data, and downloads.

Tasks are written here as a worker would have stored them. That a download is
a package the engine accepts is tested where the engine may be imported, in
`workers/tests/test_runs.py`.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Repository,
    ReviewStatus,
    Role,
    Run,
    RunStatus,
    Task,
    TaskStatus,
)
from task_factory.dal.revisions import add_revision
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as

COMMIT = "672971d66a2ef9f85151e53283113f33d642dabd"
PATCH = "--- a/src/shop/cart.py\n+++ b/src/shop/cart.py\n@@ -1 +1,2 @@\n a\n+b\n"
CHECKS = [
    {"name": "patch_applies", "passed": True, "hard": True, "detail": "Applies."},
    {
        "name": "blind_solve",
        "passed": False,
        "hard": False,
        "detail": "The solver's change failed 1 new test.",
        "data": {"solver_patch": "SOLVER-PATCH-CONTENT"},
    },
]


def _evidence(**changes) -> str:
    evidence = {
        "accepted": True,
        "task_id": "001-add-discounts",
        "environment": {
            "runner": "docker",
            "image": "task-factory/shop:6729",
            "python_version": "3.12",
            "install_cmd": "pip install -e .",
            "test_cmd": "python -m pytest",
        },
        "checks": CHECKS,
        "commands": ["git apply solution/patch.diff", "python -m pytest"],
        "tests": {"fail_to_pass": ["t.test_discount::test_a"], "pass_to_pass": []},
        "baseline": {
            "reliably_passing": 297,
            "reliably_passing_tests": ["x::one"],
        },
        "models": {
            "author": {
                "provider": "openai-compatible",
                "model": "some-model",
                "endpoint": "https://gateway.invalid/v1",
            }
        },
        "settings": {"max_repairs": 2},
    }
    return json.dumps({**evidence, **changes})


def _package(**changes) -> dict:
    files = {
        "instruction.md": "# Add discounts\n\nReduce an amount by a percentage.\n",
        "task.toml": '[task]\nid = "001-add-discounts"\n',
        "solution/patch.diff": PATCH,
        "evidence.json": _evidence(),
        "tests/tests/test_discount.py": "def test_a():\n    assert True\n",
    }
    files.update(changes)
    return {k: v for k, v in files.items() if v is not None}


def _base(workspace) -> str:
    return f"/api/v1/workspaces/{workspace.id}/tasks"


def _run(db: DbSession, workspace, name: str = "shop", minutes_ago: int = 0) -> Run:
    """A completed run on a repository of its own."""
    repository = Repository(
        workspace_id=workspace.id,
        name=name,
        address=f"https://github.com/acme/{name}",
    )
    db.add(repository)
    db.flush()
    check = Environment(
        workspace_id=workspace.id,
        repository_id=repository.id,
        status=CheckStatus.READY,
        commit=COMMIT,
    )
    db.add(check)
    db.flush()
    run = Run(
        workspace_id=workspace.id,
        repository_id=repository.id,
        environment_id=check.id,
        status=RunStatus.COMPLETED,
        settings={"task_count": 3},
        queued_at=datetime(2026, 11, 28, 10, 15, 0, tzinfo=UTC)
        - timedelta(minutes=minutes_ago),
    )
    db.add(run)
    db.flush()
    return run


def _task(
    db: DbSession,
    run: Run,
    position: int = 1,
    status: TaskStatus = TaskStatus.ACCEPTED,
    title: str = "Add percentage discounts",
    package: dict | None = None,
    review: ReviewStatus = ReviewStatus.APPROVED,
    **values,
) -> Task:
    """A task as a worker stores it. An accepted one gets its package as
    revision 1; it is approved unless `review` says otherwise, because most
    of these tests are about reading and downloading, which need that.
    """
    defaults = {
        "type": "feature",
        "size": "small",
        "area": "src/shop/cart.py",
        "attempts": 1,
        "checks": CHECKS,
        "files_changed": 1,
        "lines_changed": 2,
        "finished_at": run.queued_at + timedelta(minutes=position),
    }
    task = Task(
        workspace_id=run.workspace_id,
        run_id=run.id,
        repository_id=run.repository_id,
        position=position,
        slug=f"{position:03d}-add-discounts",
        title=title,
        spec={"summary": "Reduce an amount.", "target_files": ["src/shop/cart.py"]},
        status=status,
        **{**defaults, **values},
    )
    db.add(task)
    db.flush()
    if status is TaskStatus.ACCEPTED:
        add_revision(db, task.id, task.workspace_id, package or _package())
        task.review_status = review
        db.flush()
        db.refresh(task)
    return task


def _titles(response) -> list[str]:
    return [t["title"] for t in response.json()["tasks"]]


# --- the library ---------------------------------------------------------------------


def test_the_library_lists_accepted_tasks_newest_first(signed_in, owner, db):
    """TSK-07: every accepted task, across runs and repositories. Rejected,
    waiting and unreached tasks belong to their run, not to the library.
    """
    older = _run(db, owner[1], "shop", minutes_ago=60)
    newer = _run(db, owner[1], "click")
    _task(db, older, 1, title="Older task")
    _task(db, newer, 1, title="Newer task")
    _task(db, newer, 2, TaskStatus.REJECTED, title="Rejected task")
    _task(db, newer, 3, TaskStatus.PENDING, title="Waiting task")
    _task(db, newer, 4, TaskStatus.SKIPPED, title="Unreached task")

    response = signed_in.get(_base(owner[1]))

    body = response.json()
    assert response.status_code == 200
    assert _titles(response) == ["Newer task", "Older task"]
    assert body["total"] == 2
    first = body["tasks"][0]
    assert first["repository"]["name"] == "click"
    assert first["run"]["id"] == str(newer.id)
    assert (first["type"], first["size"], first["status"]) == (
        "feature",
        "small",
        "accepted",
    )


def test_a_list_never_carries_a_package(signed_in, owner, db):
    """The list is titles and facts. The patch is for the task's own page."""
    _task(db, _run(db, owner[1]))

    response = signed_in.get(_base(owner[1]))

    assert "package" not in response.json()["tasks"][0]
    assert "cart.py\n" not in response.text and "instruction" not in response.text


def test_the_library_filters_by_repository_run_type_and_size(signed_in, owner, db):
    """TSK-07. Each filter narrows; together they all apply."""
    shop, click = _run(db, owner[1], "shop"), _run(db, owner[1], "click")
    _task(db, shop, 1, title="Shop feature")
    _task(db, shop, 2, title="Shop bug", type="bug_fix", size="medium")
    _task(db, click, 1, title="Click feature", size="large")
    base = _base(owner[1])

    def get(query: str) -> list[str]:
        return sorted(_titles(signed_in.get(f"{base}?{query}")))

    assert get(f"repository_id={shop.repository_id}") == ["Shop bug", "Shop feature"]
    assert get(f"run_id={click.id}") == ["Click feature"]
    assert get("type=bug_fix") == ["Shop bug"]
    assert get("size=large") == ["Click feature"]
    assert get(f"repository_id={shop.repository_id}&type=feature") == ["Shop feature"]
    assert get("type=feature&size=medium") == []
    assert signed_in.get(f"{base}?type=refactor").status_code == 422


def test_rejected_tasks_are_listed_only_when_asked_for(signed_in, owner, db):
    """A status that is not "decided" is refused, not treated as "all"."""
    run = _run(db, owner[1])
    _task(db, run, 1, title="Kept")
    _task(db, run, 2, TaskStatus.REJECTED, title="Refused", reason="Failed a check.")
    base = _base(owner[1])

    assert _titles(signed_in.get(f"{base}?status=rejected")) == ["Refused"]
    assert _titles(signed_in.get(f"{base}?status=accepted")) == ["Kept"]
    assert signed_in.get(f"{base}?status=pending").status_code == 422


def test_search_matches_every_word_in_the_title_whatever_its_case(signed_in, owner, db):
    """Words in any order; `%` and `_` typed by a user match themselves."""
    run = _run(db, owner[1])
    _task(db, run, 1, title="Add percentage discounts")
    _task(db, run, 2, title="Add a 100% discount code")
    _task(db, run, 3, title="Count the items in a cart")
    base = _base(owner[1])

    def get(q: str) -> list[str]:
        return sorted(_titles(signed_in.get(base, params={"q": q})))

    assert get("DISCOUNT") == ["Add a 100% discount code", "Add percentage discounts"]
    assert get("discounts add") == ["Add percentage discounts"]
    assert get("100%") == ["Add a 100% discount code"]
    assert get("%") == ["Add a 100% discount code"]
    assert get("_") == []
    assert get("nothing-like-this") == []
    assert len(get("  ")) == 3


def test_the_library_is_paged_and_says_how_many_there_are(signed_in, owner, db):
    """A page of results, and the total on every page together."""
    run = _run(db, owner[1])
    for position in range(1, 6):
        _task(db, run, position, title=f"Task {position}")
    base = _base(owner[1])

    first = signed_in.get(f"{base}?limit=2")
    last = signed_in.get(f"{base}?limit=2&offset=4")

    assert (_titles(first), first.json()["total"]) == (["Task 5", "Task 4"], 5)
    assert (_titles(last), last.json()["total"]) == (["Task 1"], 5)
    assert signed_in.get(f"{base}?limit=101").status_code == 422
    assert signed_in.get(f"{base}?limit=0").status_code == 422


# --- one task in full ----------------------------------------------------------------


def test_an_accepted_task_shows_everything_in_its_package(signed_in, owner, db):
    """TSK-01: the requirement, the patch, the tests, each check with its
    result and detail, the attempts, and how to reproduce it.
    """
    run = _run(db, owner[1])
    task = _task(
        db, run, attempts=2, attempt_failures=[["new_tests_fail_without_patch"]]
    )

    response = signed_in.get(f"{_base(owner[1])}/{task.id}")

    body = response.json()
    package = body["package"]
    assert response.status_code == 200, response.text
    assert (body["title"], body["slug"]) == (
        "Add percentage discounts",
        "001-add-discounts",
    )
    assert (body["commit"], body["position"]) == (COMMIT, 1)
    assert body["summary"] == "Reduce an amount."
    assert body["target_files"] == ["src/shop/cart.py"]
    assert body["attempt_failures"] == [["new_tests_fail_without_patch"]]
    assert body["reason"] is None and body["log_tail"] is None
    assert package["instruction"].startswith("# Add discounts")
    assert package["patch"] == PATCH
    assert package["setup_patch"] == ""
    assert package["tests"] == [
        {
            "path": "tests/test_discount.py",
            "content": "def test_a():\n    assert True\n",
        }
    ]
    assert package["fail_to_pass"] == ["t.test_discount::test_a"]
    assert package["commands"] == ["git apply solution/patch.diff", "python -m pytest"]
    assert package["environment"] == {
        "python_version": "3.12",
        "install_cmd": "pip install -e .",
        "test_cmd": "python -m pytest",
        "image": "task-factory/shop:6729",
    }
    assert package["existing_tests"] == 297
    assert [(c["name"], c["passed"], c["hard"]) for c in body["checks"]] == [
        ("patch_applies", True, True),
        ("blind_solve", False, False),
    ]


def test_a_bug_fix_task_shows_the_patch_that_plants_its_defect(signed_in, owner, db):
    """The task starts from the code with this applied."""
    task = _task(
        db,
        _run(db, owner[1]),
        type="bug_fix",
        package=_package(**{"setup/bug.diff": "--- a/x\n+++ b/x\n"}),
    )

    body = signed_in.get(f"{_base(owner[1])}/{task.id}").json()

    assert body["package"]["setup_patch"] == "--- a/x\n+++ b/x\n"


def test_a_task_names_its_models_and_shows_no_more_of_the_evidence(
    signed_in, owner, db
):
    """Built field by field: the stored evidence holds an endpoint, a check's
    data and settings, and none of them has a place in the response.
    """
    task = _task(db, _run(db, owner[1]))

    response = signed_in.get(f"{_base(owner[1])}/{task.id}")

    assert response.json()["package"]["models"] == [
        {"agent": "author", "model": "some-model"}
    ]
    assert "gateway.invalid" not in response.text
    assert "SOLVER-PATCH-CONTENT" not in response.text
    assert "max_repairs" not in response.text
    assert "x::one" not in response.text


def test_a_rejected_task_shows_why_and_has_no_package(signed_in, owner, db):
    """The proposal, each attempt's failures, the last attempt's checks, and
    the end of its test output.
    """
    task = _task(
        db,
        _run(db, owner[1]),
        status=TaskStatus.REJECTED,
        attempts=3,
        reason="No new test fails on the original code.",
        attempt_failures=[["new_tests_fail_without_patch"]] * 3,
        log_tail="2 passed in 0.01s",
        checks=[
            {
                "name": "new_tests_fail_without_patch",
                "passed": False,
                "hard": True,
                "detail": "No new test fails on the original code.",
            }
        ],
    )

    body = signed_in.get(f"{_base(owner[1])}/{task.id}").json()

    assert (body["status"], body["package"]) == ("rejected", None)
    assert body["reason"] == "No new test fails on the original code."
    assert body["log_tail"] == "2 passed in 0.01s"
    assert len(body["attempt_failures"]) == 3
    assert body["checks"][0]["passed"] is False


def test_a_check_not_marked_advisory_is_shown_as_one_that_decides(signed_in, owner, db):
    """Fail closed: a record without the mark is never shown as advisory."""
    unmarked = [{"name": "patch_applies", "passed": True, "detail": "ok"}]
    task = _task(
        db,
        _run(db, owner[1]),
        package=_package(**{"evidence.json": _evidence(checks=unmarked)}),
    )

    body = signed_in.get(f"{_base(owner[1])}/{task.id}").json()

    assert body["checks"][0]["hard"] is True


@pytest.mark.parametrize(
    "damaged",
    [
        {"instruction.md": "only this"},
        _package(**{"evidence.json": "not json {"}),
        _package(**{"tests/../../evil.py": "x"}),
        _package(**{"solution/patch.diff": None}),
    ],
)
def test_a_damaged_package_is_an_error_not_a_partial_page(
    signed_in, owner, db, damaged
):
    """Fail closed, on the page and on the download. The error does not
    repeat any of the package's content.
    """
    task = _task(db, _run(db, owner[1]), package=damaged)
    url = f"{_base(owner[1])}/{task.id}"

    page = signed_in.get(url)
    download = signed_in.get(f"{url}/package")

    for response in (page, download):
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "package_unreadable"
        assert "only this" not in response.text and "evil" not in response.text


# --- downloads -----------------------------------------------------------------------


def test_a_download_is_a_zip_of_exactly_the_stored_files(signed_in, owner, db):
    """Unchanged, named after the task, and sent to be saved."""
    files = _package(**{"setup/bug.diff": "--- a/x\n+++ b/x\n"})
    task = _task(db, _run(db, owner[1]), package=files)

    response = signed_in.get(f"{_base(owner[1])}/{task.id}/package")

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="001-add-discounts.zip"'
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert sorted(archive.namelist()) == sorted(files)
    for name, content in files.items():
        assert archive.read(name).decode("utf-8") == content


def test_the_same_task_downloads_as_the_same_bytes(signed_in, owner, db):
    """So two downloads can be compared."""
    task = _task(db, _run(db, owner[1]))
    url = f"{_base(owner[1])}/{task.id}/package"

    assert signed_in.get(url).content == signed_in.get(url).content


def test_a_rejected_task_has_nothing_to_download(signed_in, owner, db):
    """There is no package, and the answer says so."""
    task = _task(db, _run(db, owner[1]), status=TaskStatus.REJECTED)

    response = signed_in.get(f"{_base(owner[1])}/{task.id}/package")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_package"


def test_a_selection_downloads_as_one_zip_with_a_folder_per_task(signed_in, owner, db):
    """Named by repository, then the run's start and the task's id, so two
    runs' tasks with the same id cannot collide.
    """
    first = _task(db, _run(db, owner[1], "shop", minutes_ago=60))
    second = _task(db, _run(db, owner[1], "click"))

    response = signed_in.post(
        f"{_base(owner[1])}/export",
        json={"task_ids": [str(first.id), str(second.id)]},
    )

    names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"] == (
        'attachment; filename="tasks-2.zip"'
    )
    assert "shop/20261128-091500-001-add-discounts/instruction.md" in names
    assert "click/20261128-101500-001-add-discounts/solution/patch.diff" in names
    assert len(names) == 10


def test_tasks_of_two_runs_started_in_the_same_second_do_not_collide(
    signed_in, owner, db
):
    """The folder gains part of the task's own id."""
    run = _run(db, owner[1])
    twin = Run(
        workspace_id=run.workspace_id,
        repository_id=run.repository_id,
        environment_id=run.environment_id,
        status=RunStatus.COMPLETED,
        settings={"task_count": 1},
        queued_at=run.queued_at,
    )
    db.add(twin)
    db.flush()
    ids = [str(_task(db, run).id), str(_task(db, twin).id)]

    response = signed_in.post(f"{_base(owner[1])}/export", json={"task_ids": ids})

    names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    assert response.status_code == 200
    assert len({name.rsplit("/", 1)[0] for name in names if "/tests/" not in name}) > 2
    assert len(names) == 10


def test_an_id_given_twice_is_downloaded_once(signed_in, owner, db):
    """Not an error, and not two copies."""
    task = _task(db, _run(db, owner[1]))

    response = signed_in.post(
        f"{_base(owner[1])}/export", json={"task_ids": [str(task.id)] * 2}
    )

    assert response.headers["content-disposition"].endswith('"tasks-1.zip"')


def test_one_task_that_cannot_be_downloaded_refuses_the_whole_selection(
    signed_in, owner, db
):
    """A download never silently leaves a task out: an unknown id, a rejected
    task, and a task of another workspace each refuse everything.
    """
    run = _run(db, owner[1])
    good = _task(db, run, 1)
    rejected = _task(db, run, 2, TaskStatus.REJECTED)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = _task(db, _run(db, other[1]))

    for bad in (uuid.uuid4(), rejected.id, theirs.id):
        response = signed_in.post(
            f"{_base(owner[1])}/export",
            json={"task_ids": [str(good.id), str(bad)]},
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_tasks"
        assert "1 of the chosen tasks" in response.json()["error"]["message"]


def test_a_selection_has_a_size_limit(signed_in, owner):
    """The download is built in memory, so it is bounded."""
    base = f"{_base(owner[1])}/export"
    too_many = [str(uuid.uuid4()) for _ in range(201)]

    assert signed_in.post(base, json={"task_ids": too_many}).status_code == 422
    assert signed_in.post(base, json={"task_ids": []}).status_code == 422


def test_downloads_are_logged_without_their_content(signed_in, owner, db, caplog):
    """Who and how many: the only record of an export until there is an
    audit log.
    """
    task = _task(db, _run(db, owner[1]))

    with caplog.at_level("INFO"):
        signed_in.get(f"{_base(owner[1])}/{task.id}/package")
        signed_in.post(f"{_base(owner[1])}/export", json={"task_ids": [str(task.id)]})

    assert f"user {owner[0].id} downloaded the package of task {task.id}" in caplog.text
    assert f"user {owner[0].id} exported 1 task packages" in caplog.text
    assert "cart.py" not in caplog.text


# --- who may do what -----------------------------------------------------------------


def test_tasks_need_a_session(client, owner):
    """Every route answers 401 without one."""
    base, some_id = _base(owner[1]), uuid.uuid4()

    assert client.get(base).status_code == 401
    assert client.get(f"{base}/{some_id}").status_code == 401
    assert client.get(f"{base}/{some_id}/package").status_code == 401
    assert (
        client.post(f"{base}/export", json={"task_ids": [str(some_id)]}).status_code
        == 401
    )


def test_a_viewer_reads_a_task_in_full_and_downloads_nothing(
    signed_in, owner, client, db
):
    """Reading is for every member. Export is for editors and owners."""
    task = _task(db, _run(db, owner[1]))
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")
    base = _base(owner[1])

    assert client.get(base).status_code == 200
    page = client.get(f"{base}/{task.id}")
    assert page.status_code == 200 and page.json()["package"]["patch"] == PATCH
    assert client.get(f"{base}/{task.id}/package").status_code == 403
    assert (
        client.post(f"{base}/export", json={"task_ids": [str(task.id)]}).status_code
        == 403
    )


def test_an_editor_downloads(signed_in, owner, client, db):
    """Editors do the work; they need not be owners."""
    task = _task(db, _run(db, owner[1]))
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")
    base = _base(owner[1])

    assert client.get(f"{base}/{task.id}/package").status_code == 200
    assert (
        client.post(f"{base}/export", json={"task_ids": [str(task.id)]}).status_code
        == 200
    )


def test_another_workspaces_tasks_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a task that is not there, on every route; and their
    tasks are in nobody else's library.
    """
    task = _task(db, _run(db, owner[1]))
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = _base(other[1])

    assert client.get(_base(owner[1])).status_code == 404
    assert client.get(f"{_base(owner[1])}/{task.id}").status_code == 404
    # Bob's own workspace, Ada's task.
    assert client.get(f"{mine}/{task.id}").status_code == 404
    assert client.get(f"{mine}/{task.id}/package").status_code == 404
    assert client.get(mine).json() == {"tasks": [], "total": 0}
    assert client.get(f"{mine}?repository_id={task.repository_id}").json()["total"] == 0
