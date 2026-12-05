"""Tests for repositories and queueing their environment checks."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import CheckStatus, Environment, Repository, Role
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as

ADDRESS = "https://github.com/pallets/itsdangerous"


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/repositories"


def _add(client, owner, **body):
    return client.post(_base(owner), json={"address": ADDRESS, **body})


def _finish(db: DbSession, status: CheckStatus = CheckStatus.READY) -> Environment:
    """Mark the newest check finished, as a worker would."""
    check = db.scalars(
        select(Environment).order_by(Environment.queued_at.desc())
    ).first()
    check.status = status
    db.flush()
    return check


# --- adding ------------------------------------------------------------------


def test_adding_a_repository_stores_it_and_queues_its_first_check(
    signed_in, owner, jobs, db: DbSession
):
    """The plain case: 201, a queued check, and one job sent for that check."""
    response = _add(signed_in, owner)

    body = response.json()
    check = db.scalar(select(Environment))
    assert response.status_code == 201
    assert body["name"] == "itsdangerous"
    assert body["address"] == ADDRESS
    assert body["ref"] is None
    assert body["check"]["status"] == "queued"
    assert body["check"]["install_cmd_detected"] is True
    assert jobs.checks == [check.id]
    assert check.workspace_id == owner[1].id
    assert check.requested_by == owner[0].id


def test_the_name_and_ref_can_be_given_and_dot_git_is_dropped_from_a_default(
    signed_in, owner
):
    """A typed name wins; a default comes from the address; blanks mean "not
    given".
    """
    named = _add(signed_in, owner, name="  Signing library ", ref=" 2.2.0 ")
    default = signed_in.post(
        _base(owner),
        json={"address": "https://github.com/pallets/click.git", "ref": "  "},
    )

    assert (named.json()["name"], named.json()["ref"]) == ("Signing library", "2.2.0")
    assert (default.json()["name"], default.json()["ref"]) == ("click", None)


def test_the_job_is_sent_only_after_the_check_is_committed(
    signed_in, owner, jobs, db: DbSession, monkeypatch
):
    """A worker that received the job before the row was committed would not
    find it. The order is: commit, then send.
    """
    order: list[str] = []
    real_commit = db.commit
    monkeypatch.setattr(
        db, "commit", lambda: (order.append("commit"), real_commit())[1]
    )
    monkeypatch.setattr(
        jobs, "check_environment", lambda check_id: order.append("send")
    )

    _add(signed_in, owner)

    assert order[:2] == ["commit", "send"]


@pytest.mark.parametrize(
    ("address", "reason"),
    [
        ("git@github.com:pallets/click.git", "Only https addresses"),
        ("ssh://git@github.com/pallets/click", "Only https addresses"),
        ("http://github.com/pallets/click", "Only https addresses"),
        ("git://github.com/pallets/click", "Only https addresses"),
        ("file:///etc/passwd", "Only https addresses"),
        ("/srv/repos/private", "Only https addresses"),
        ("https://token@github.com/pallets/click", "user name or password"),
        ("https://user:pass@github.com/pallets/click", "user name or password"),
        ("https://github.com:8443/pallets/click", "standard https port"),
        ("https://github.com/pallets/click?ref=x", "must not contain"),
        ("https://github.com/", "repository's path"),
        ("https://internal.example.com/team/repo", "not on the public internet"),
        ("https://mixed.example.com/team/repo", "not on the public internet"),
        ("https://metadata.example.com/latest/meta-data", "not on the public"),
        ("https://127.0.0.1/team/repo", "could not be found"),
        ("https://unknown.example.com/team/repo", "could not be found"),
        ("https://github.com/a b", "characters that are not allowed"),
    ],
)
def test_an_address_the_server_must_not_clone_is_refused(
    signed_in, owner, jobs, db: DbSession, address: str, reason: str
):
    """The server clones what it is given, so anything but a public https
    address is refused before a row is written or a job sent: no local files,
    no other protocols, no credentials in the address, and no host on a
    private network (including one that is public and private at once, and
    the cloud metadata address).
    """
    response = signed_in.post(_base(owner), json={"address": address})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_address"
    assert reason in response.json()["error"]["message"]
    assert db.scalar(select(Repository)) is None
    assert jobs.checks == []


def test_two_repositories_in_a_workspace_cannot_share_a_name(signed_in, owner, jobs):
    """The second is refused with a message naming the clash, and no check is
    queued for it.
    """
    _add(signed_in, owner)

    again = _add(signed_in, owner)

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "name_taken"
    assert "itsdangerous" in again.json()["error"]["message"]
    assert len(jobs.checks) == 1


# --- reading -------------------------------------------------------------------


def test_the_list_shows_each_repository_with_its_newest_check(
    signed_in, owner, db: DbSession
):
    """Sorted by name; the summary carries counts but not the log or the test
    names, which can be long.
    """
    _add(signed_in, owner)
    check = _finish(db)
    check.passing_count, check.failing_count, check.flaky_count = 297, 0, 0
    check.log_tail = "a long log"
    db.flush()
    signed_in.post(_base(owner), json={"address": "https://github.com/pallets/click"})

    listed = signed_in.get(_base(owner)).json()["repositories"]

    assert [r["name"] for r in listed] == ["click", "itsdangerous"]
    assert listed[0]["check"]["status"] == "queued"
    assert listed[1]["check"]["status"] == "ready"
    assert listed[1]["check"]["passing_count"] == 297
    assert "log_tail" not in listed[1]["check"]
    assert "failing_tests" not in listed[1]["check"]


def test_a_repository_shows_its_newest_check_in_full(signed_in, owner, db: DbSession):
    """What the repository page needs: commands, counts, the tests set aside,
    and for a failure the step and the end of the output.
    """
    repository_id = _add(signed_in, owner).json()["id"]
    check = _finish(db, CheckStatus.FAILED)
    check.failed_step = "build"
    check.error = "The test environment could not be built."
    check.log_tail = "ERROR: No matching distribution found"
    check.requested_test_cmd = "python -m pytest tests"
    db.flush()

    body = signed_in.get(f"{_base(owner)}/{repository_id}").json()

    assert body["check"]["status"] == "failed"
    assert body["check"]["failed_step"] == "build"
    assert body["check"]["log_tail"] == "ERROR: No matching distribution found"
    assert body["check"]["test_cmd"] == "python -m pytest tests"
    assert body["check"]["test_cmd_detected"] is False
    assert body["check"]["install_cmd_detected"] is True
    assert body["check"]["failing_tests"] == []


# --- checking again ----------------------------------------------------------


def test_a_check_can_be_run_again_with_corrected_commands(
    signed_in, owner, jobs, db: DbSession
):
    """REP-04: after a failure the user gives a test command and a Python
    version, and a new check is queued with them. The old check is kept.
    """
    repository_id = _add(signed_in, owner).json()["id"]
    _finish(db, CheckStatus.FAILED)

    response = signed_in.post(
        f"{_base(owner)}/{repository_id}/check",
        json={"test_cmd": "python -m pytest tests", "python_version": "3.11"},
    )

    checks = db.scalars(select(Environment).order_by(Environment.queued_at)).all()
    assert response.status_code == 202
    assert response.json()["check"]["status"] == "queued"
    assert response.json()["check"]["test_cmd"] == "python -m pytest tests"
    assert response.json()["check"]["python_version"] == "3.11"
    assert len(checks) == 2
    assert jobs.checks == [checks[0].id, checks[1].id]


def test_asking_for_a_check_while_one_is_in_progress_starts_no_second_one(
    signed_in, owner, jobs, db: DbSession
):
    """One check per repository at a time: the one in progress is returned."""
    repository_id = _add(signed_in, owner).json()["id"]

    again = signed_in.post(f"{_base(owner)}/{repository_id}/check", json={})

    assert again.status_code == 202
    assert len(db.scalars(select(Environment)).all()) == 1
    assert len(jobs.checks) == 1


@pytest.mark.parametrize("version", ["3", "2.7", "3.12.1", "latest", "3.12; rm -rf /"])
def test_a_python_version_that_is_not_a_version_is_refused(
    signed_in, owner, db: DbSession, version: str
):
    """The version becomes part of an image name, so only `3.N` is accepted."""
    repository_id = _add(signed_in, owner).json()["id"]
    _finish(db)

    response = signed_in.post(
        f"{_base(owner)}/{repository_id}/check", json={"python_version": version}
    )

    assert response.status_code == 422


# --- changing and deleting -----------------------------------------------------


def test_a_repository_can_be_renamed_and_pointed_at_another_ref(signed_in, owner):
    """Each field changes only if it is sent; an empty ref means the default
    branch again.
    """
    repository_id = _add(signed_in, owner, ref="main").json()["id"]
    url = f"{_base(owner)}/{repository_id}"

    renamed = signed_in.patch(url, json={"name": "Signer"}).json()
    cleared = signed_in.patch(url, json={"ref": ""}).json()

    assert (renamed["name"], renamed["ref"]) == ("Signer", "main")
    assert (cleared["name"], cleared["ref"]) == ("Signer", None)


def test_deleting_a_repository_removes_it_and_its_checks(
    signed_in, owner, db: DbSession
):
    """Gone from the list, and no check rows left behind."""
    repository_id = _add(signed_in, owner).json()["id"]

    response = signed_in.delete(f"{_base(owner)}/{repository_id}")

    assert response.status_code == 204
    assert signed_in.get(_base(owner)).json()["repositories"] == []
    db.expire_all()
    assert db.scalar(select(Environment)) is None


# --- who may do what -----------------------------------------------------------


def test_repositories_need_a_session(client, owner):
    """No session: 401 on every route."""
    url = _base(owner)

    assert client.get(url).status_code == 401
    assert client.post(url, json={"address": ADDRESS}).status_code == 401
    assert client.get(f"{url}/{uuid.uuid4()}").status_code == 401


def test_a_viewer_can_read_but_not_change_anything(
    signed_in, owner, client, db: DbSession, jobs
):
    """Every route that changes something answers 403 to a viewer, and
    nothing happens.
    """
    repository_id = _add(signed_in, owner).json()["id"]
    _finish(db)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    viewer = sign_in_as(client, "vera@example.com")
    url = f"{_base(owner)}/{repository_id}"

    assert viewer.get(_base(owner)).status_code == 200
    assert viewer.get(url).status_code == 200
    assert _add(viewer, owner, name="x").status_code == 403
    assert viewer.patch(url, json={"name": "x"}).status_code == 403
    assert viewer.post(f"{url}/check", json={}).status_code == 403
    assert viewer.delete(url).status_code == 403
    assert len(jobs.checks) == 1
    assert db.scalar(select(Repository)).name == "itsdangerous"


def test_an_editor_can_add_and_check(signed_in, owner, client, db: DbSession):
    """Editor is enough; owner is not required."""
    add_member(db, owner[1], "ed@example.com", Role.EDITOR)
    editor = sign_in_as(client, "ed@example.com")

    assert _add(editor, owner).status_code == 201


def test_a_repository_in_another_workspace_looks_like_one_that_does_not_exist(
    signed_in, owner, client, db: DbSession, jobs
):
    """ACC-08, for every route: a member of another workspace gets 404 using
    the other workspace's id in the path, and also using their own workspace
    with the other's repository id. Nothing is read, changed or queued.
    """
    repository_id = _add(signed_in, owner).json()["id"]
    _finish(db)
    _, other_workspace = admin.create_owner(db, "eve@example.com", PASSWORD, "Rival")
    eve = sign_in_as(client, "eve@example.com")
    theirs = f"{_base(owner)}/{repository_id}"
    crossed = f"/api/v1/workspaces/{other_workspace.id}/repositories/{repository_id}"

    for url in (theirs, crossed):
        assert eve.get(url).status_code == 404
        assert eve.patch(url, json={"name": "mine"}).status_code == 404
        assert eve.post(f"{url}/check", json={}).status_code == 404
        assert eve.delete(url).status_code == 404
    assert eve.get(_base(owner)).status_code == 404
    assert eve.get(f"/api/v1/workspaces/{other_workspace.id}/repositories").json() == {
        "repositories": []
    }
    assert db.scalar(select(Repository)).name == "itsdangerous"
    assert len(jobs.checks) == 1


def test_the_newest_check_is_the_one_queued_last_even_within_one_transaction(
    signed_in, owner, db: DbSession
):
    """Seen in a full test run: two checks created in one transaction got the
    same database timestamp, and which counted as newest was arbitrary. The
    queue time is now set when the check is queued, so the order is real.
    """
    repository_id = _add(signed_in, owner).json()["id"]
    url = f"{_base(owner)}/{repository_id}"
    for number in range(4):
        _finish(db, CheckStatus.FAILED)
        signed_in.post(f"{url}/check", json={"test_cmd": f"pytest attempt-{number}"})

    checks = db.scalars(select(Environment)).all()
    assert len({check.queued_at for check in checks}) == 5
    assert signed_in.get(url).json()["check"]["test_cmd"] == "pytest attempt-3"
