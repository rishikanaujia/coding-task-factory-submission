"""Tests for a workspace's generation defaults, and for a run started from
them.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import CheckStatus, Environment, Role, Run, Workspace
from task_factory.server import admin
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.utils.generation_defaults import RECOMMENDED

CHOSEN = {
    "task_count": 8,
    "types": ["bug_fix"],
    "sizes": ["small", "medium"],
    "max_repairs": 0,
    "validation_runs": 3,
    "blind_solve": False,
    "partial_patch": True,
    "duplicate_percent": 40,
    "baseline_runs": 3,
}


def _url(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/generation-defaults"


def _stored(db: DbSession, owner):
    db.expire_all()
    return db.get(Workspace, owner[1].id).generation_defaults


def _ready_repository(client, owner, db: DbSession) -> str:
    added = client.post(
        f"/api/v1/workspaces/{owner[1].id}/repositories",
        json={"address": "https://github.com/pallets/itsdangerous"},
    ).json()
    check = db.scalars(select(Environment)).first()
    check.status = CheckStatus.READY
    db.flush()
    return added["id"]


def _start(client, owner, repository_id: str, **body):
    return client.post(
        f"/api/v1/workspaces/{owner[1].id}/runs",
        json={"repository_id": repository_id, **body},
    )


# --- reading, saving, resetting ------------------------------------------------------


def test_a_workspace_that_has_set_nothing_gets_the_recommended_values(
    signed_in, owner, db
):
    """And is told they are not its own. Nothing is stored for it."""
    body = signed_in.get(_url(owner)).json()

    assert body == {
        "values": RECOMMENDED,
        "recommended": RECOMMENDED,
        "is_custom": False,
        "unreadable": False,
    }
    assert _stored(db, owner) is None


def test_an_owner_saves_the_whole_set_and_reads_it_back(signed_in, owner, db):
    """Stored as given, and from then on the values in force."""
    saved = signed_in.put(_url(owner), json=CHOSEN)

    assert saved.status_code == 200, saved.text
    assert saved.json()["values"] == CHOSEN
    assert saved.json()["is_custom"] is True
    assert saved.json()["recommended"] == RECOMMENDED
    assert signed_in.get(_url(owner)).json()["values"] == CHOSEN
    assert _stored(db, owner) == CHOSEN


def test_resetting_puts_the_recommended_values_back_by_storing_none(
    signed_in, owner, db
):
    """So a later change to the recommended values reaches this workspace."""
    signed_in.put(_url(owner), json=CHOSEN)

    reset = signed_in.delete(_url(owner))

    assert reset.status_code == 200
    assert reset.json()["values"] == RECOMMENDED
    assert reset.json()["is_custom"] is False
    assert _stored(db, owner) is None


@pytest.mark.parametrize(
    "change",
    [
        {"task_count": 0},
        {"task_count": 21},
        {"max_repairs": 6},
        {"validation_runs": 0},
        {"duplicate_percent": 9},
        {"duplicate_percent": 101},
        {"baseline_runs": 1},
        {"baseline_runs": 6},
        {"types": []},
        {"sizes": []},
        {"types": ["refactor"]},
        {"blind_solve": "sometimes"},
        {"patch_applies": False},
    ],
)
def test_a_set_with_a_value_that_is_not_allowed_is_refused_whole(
    signed_in, owner, db, change
):
    """Out of range, no type, no size, an unknown type, and an attempt to
    switch off a check that decides. Nothing is stored, not even the values
    that were fine.
    """
    response = signed_in.put(_url(owner), json={**CHOSEN, **change})

    assert response.status_code == 422
    assert _stored(db, owner) is None


def test_a_set_with_a_value_left_out_is_refused(signed_in, owner, db):
    """The whole set is saved together; a part of one is not."""
    part = {k: v for k, v in CHOSEN.items() if k != "duplicate_percent"}

    assert signed_in.put(_url(owner), json=part).status_code == 422
    assert _stored(db, owner) is None


# --- a run started from the defaults -----------------------------------------------


def test_a_run_given_nothing_uses_the_workspaces_defaults_and_records_them(
    signed_in, owner, db
):
    """Including the threshold, which a run has no field for. Baseline runs
    are a check's, and are not recorded with a run.
    """
    signed_in.put(_url(owner), json=CHOSEN)

    response = _start(signed_in, owner, _ready_repository(signed_in, owner, db))

    settings = response.json()["settings"]
    assert response.status_code == 202, response.text
    for name, value in CHOSEN.items():
        if name != "baseline_runs":
            assert settings[name] == value
    assert "baseline_runs" not in db.scalars(select(Run)).one().settings
    assert response.json()["requested"] == 8


def test_a_value_given_to_a_run_wins_over_the_default(signed_in, owner, db):
    """Anyone starting a run can change these for that run. A value that is
    off, or nought, is a value, not a gap to fill.
    """
    signed_in.put(_url(owner), json={**CHOSEN, "max_repairs": 4, "blind_solve": True})

    settings = _start(
        signed_in,
        owner,
        _ready_repository(signed_in, owner, db),
        task_count=2,
        max_repairs=0,
        blind_solve=False,
    ).json()["settings"]

    assert (settings["task_count"], settings["max_repairs"]) == (2, 0)
    assert settings["blind_solve"] is False
    assert settings["types"] == ["bug_fix"]


def test_a_run_cannot_set_the_duplicate_threshold_or_baseline_runs(
    signed_in, owner, jobs, db
):
    """They are the workspace's. The request is refused, not half used."""
    repository_id = _ready_repository(signed_in, owner, db)

    for extra in ({"duplicate_percent": 10}, {"baseline_runs": 5}):
        assert _start(signed_in, owner, repository_id, **extra).status_code == 422
    assert jobs.runs == []


def test_changing_the_defaults_leaves_an_earlier_run_as_it_was(signed_in, owner, db):
    """A run records the values it used."""
    signed_in.put(_url(owner), json=CHOSEN)
    run_id = _start(signed_in, owner, _ready_repository(signed_in, owner, db)).json()[
        "id"
    ]

    signed_in.put(
        _url(owner), json={**CHOSEN, "task_count": 15, "duplicate_percent": 90}
    )
    signed_in.delete(_url(owner))

    settings = signed_in.get(f"/api/v1/workspaces/{owner[1].id}/runs/{run_id}").json()[
        "settings"
    ]
    assert (settings["task_count"], settings["duplicate_percent"]) == (8, 40)


@pytest.mark.parametrize(
    "stored",
    [
        {k: v for k, v in CHOSEN.items() if k != "max_repairs"},
        {**CHOSEN, "task_count": 500},
        {**CHOSEN, "extra": 1},
        ["not", "a", "record"],
    ],
)
def test_defaults_that_cannot_be_read_refuse_a_run_until_an_owner_saves_again(
    signed_in, owner, jobs, db, stored
):
    """Mirrors a record written by an older version or changed by hand. Fail
    closed: the run is not started on the recommended values, which nobody
    chose. The page still opens, says so, and saving fixes it.
    """
    db.get(Workspace, owner[1].id).generation_defaults = stored
    db.flush()
    repository_id = _ready_repository(signed_in, owner, db)

    refused = _start(signed_in, owner, repository_id)
    shown = signed_in.get(_url(owner))
    signed_in.put(_url(owner), json=CHOSEN)
    started = _start(signed_in, owner, repository_id)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "defaults_unreadable"
    assert shown.status_code == 200
    assert shown.json()["unreadable"] is True
    assert shown.json()["values"] == RECOMMENDED
    assert started.status_code == 202
    assert len(jobs.runs) == 1


# --- who may do what -----------------------------------------------------------------


def test_the_defaults_need_a_session(client, owner):
    """Every route answers 401 without one."""
    assert client.get(_url(owner)).status_code == 401
    assert client.put(_url(owner), json=CHOSEN).status_code == 401
    assert client.delete(_url(owner)).status_code == 401


def test_an_editor_reads_the_defaults_and_cannot_change_them(
    signed_in, owner, client, db
):
    """The new-run form starts from them."""
    signed_in.put(_url(owner), json=CHOSEN)
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")

    assert client.get(_url(owner)).json()["values"] == CHOSEN
    assert client.put(_url(owner), json=RECOMMENDED).status_code == 403
    assert client.delete(_url(owner)).status_code == 403
    assert _stored(db, owner) == CHOSEN


def test_a_viewer_cannot_read_the_defaults(signed_in, owner, client, db):
    """A viewer starts no run."""
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert client.get(_url(owner)).status_code == 403


def test_another_workspaces_defaults_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there, and nothing changes."""
    signed_in.put(_url(owner), json=CHOSEN)
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    assert client.get(_url(owner)).status_code == 404
    assert client.put(_url(owner), json=RECOMMENDED).status_code == 404
    assert client.delete(_url(owner)).status_code == 404
    assert _stored(db, owner) == CHOSEN
