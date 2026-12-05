"""Tests for API tokens: making one, what a request carrying one may do, and
an owner's view of them.

Much of this is about what a token cannot reach, and about where its value
does not appear.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import tokens as scheduled
from task_factory.dal.models import (
    ApiToken,
    CheckStatus,
    Environment,
    Membership,
    Role,
    Run,
    Workspace,
)
from task_factory.server import admin, deps, identity
from task_factory.server.ratelimit import LimiterUnavailable
from task_factory.server.tests.conftest import ORIGIN, PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_tasks import _run, _task

ACCOUNT = "/api/v1/account/tokens"


def _ws(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _make(client, owner, **changes):
    body = {
        "name": "CI pipeline",
        "workspace_id": str(owner[1].id),
        "level": "write",
        "days": 30,
    }
    return client.post(ACCOUNT, json={**body, **changes})


def _value(client, owner, **changes) -> str:
    response = _make(client, owner, **changes)
    assert response.status_code == 201, response.text
    return response.json()["token"]


def _script(client: TestClient, value: str | None = None) -> TestClient:
    """The same application as a script reaches it: no cookies, no Origin,
    and the token, if any, in the Authorization header.
    """
    headers = {"Authorization": f"Bearer {value}"} if value else {}
    return TestClient(client.app, base_url="https://testserver", headers=headers)


def _stored(db: DbSession) -> list[ApiToken]:
    db.expire_all()
    return list(db.scalars(select(ApiToken).order_by(ApiToken.created_at)))


def _ready_repository(client, owner, db: DbSession) -> str:
    added = client.post(
        f"{_ws(owner)}/repositories",
        json={"address": "https://github.com/pallets/itsdangerous"},
    ).json()
    check = db.scalars(select(Environment)).first()
    check.status = CheckStatus.READY
    db.flush()
    return added["id"]


# --- making one --------------------------------------------------------------------


def test_a_token_is_made_and_its_value_is_shown_once_and_stored_only_as_a_hash(
    signed_in, owner, db
):
    """API-02. The value is in the answer to making it. The row holds its
    hash and its last four characters, and no later answer holds the value.
    """
    made = _make(signed_in, owner)

    body = made.json()
    value = body["token"]
    (row,) = _stored(db)
    listed = signed_in.get(ACCOUNT)
    seen_by_owner = signed_in.get(f"{_ws(owner)}/tokens")
    assert made.status_code == 201, made.text
    assert value.startswith("tf_") and len(value) > 40
    assert (body["name"], body["level"], body["last_four"]) == (
        "CI pipeline",
        "write",
        value[-4:],
    )
    assert body["owner"]["name"] == "Ada" and body["workspace"]["name"] == owner[1].name
    assert row.token_hash == identity.hash_token(value)
    assert value not in (row.token_hash, row.name, row.last_four)
    assert timedelta(days=29) < row.expires_at - datetime.now(UTC) <= timedelta(days=30)
    for response in (listed, seen_by_owner):
        assert response.status_code == 200
        assert value not in response.text and row.token_hash not in response.text
        assert "token" not in response.json()["tokens"][0]


def test_making_a_token_does_not_write_its_value_to_the_log(signed_in, owner, caplog):
    """Its id is logged; its value never is, used or made."""
    with caplog.at_level("DEBUG"):
        value = _value(signed_in, owner)
        _script(signed_in, value).get(f"{_ws(owner)}/runs")
        _script(signed_in, value + "x").get(f"{_ws(owner)}/runs")

    assert value not in caplog.text
    assert "created API token" in caplog.text


def test_a_token_cannot_be_given_more_than_its_owner_can_do(
    signed_in, owner, client, db
):
    """API-03. A viewer's token only reads. Nobody's token is an owner's:
    there is no such level.
    """
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    owners = _make(signed_in, owner, level="owner")
    sign_in_as(client, "vera@example.com")

    too_high = _make(client, owner, level="write")
    reading = _make(client, owner, level="read")

    assert owners.status_code == 422
    assert too_high.status_code == 422
    assert too_high.json()["error"]["code"] == "level_too_high"
    assert reading.status_code == 201


def test_a_token_is_for_a_workspace_its_maker_is_in(signed_in, owner, db):
    """Another workspace answers like one that does not exist."""
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")

    for workspace_id in (other[1].id, uuid.uuid4()):
        response = _make(signed_in, owner, workspace_id=str(workspace_id))
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_workspace"
    assert _stored(db) == []


def test_a_token_must_expire_within_the_workspaces_longest_lifetime(
    signed_in, owner, db
):
    """The default is 90 days. Shortening it does not shorten a token that
    exists.
    """
    longest = _make(signed_in, owner, days=90)
    too_long = _make(signed_in, owner, days=91)
    signed_in.put(
        f"{_ws(owner)}/token-rules",
        json={"max_days": 30, "members_may_create": True, "revoke_unused": True},
    )
    now_too_long = _make(signed_in, owner, days=31)

    assert longest.status_code == 201
    assert too_long.status_code == 422
    assert too_long.json()["error"]["code"] == "lifetime_too_long"
    assert now_too_long.status_code == 422
    assert _make(signed_in, owner, days=0).status_code == 422
    (kept,) = _stored(db)
    assert kept.expires_at - kept.created_at == timedelta(days=90)


# --- using one ---------------------------------------------------------------------


def test_a_token_does_what_its_owner_can_with_runs_and_tasks(signed_in, owner, db):
    """API-01. From a script: no cookie and no Origin. It reads, and with
    the higher level it starts a run, which is its owner's and says which
    token started it.
    """
    repository_id = _ready_repository(signed_in, owner, db)
    _task(db, _run(db, owner[1]))
    script = _script(signed_in, _value(signed_in, owner))

    tasks = script.get(f"{_ws(owner)}/tasks")
    started = script.post(f"{_ws(owner)}/runs", json={"repository_id": repository_id})

    assert tasks.status_code == 200 and len(tasks.json()["tasks"]) == 1
    assert started.status_code == 202, started.text
    assert started.json()["started_by"]["name"] == "Ada"
    assert started.json()["started_with_token"] == "CI pipeline"
    run = db.get(Run, uuid.UUID(started.json()["id"]))
    assert (run.started_by, run.started_with_token) == (owner[0].id, "CI pipeline")
    assert _stored(db)[0].last_used_at is not None


def test_a_run_started_in_the_browser_names_no_token(signed_in, owner, db):
    """Only a run a script started says so."""
    started = signed_in.post(
        f"{_ws(owner)}/runs",
        json={"repository_id": _ready_repository(signed_in, owner, db)},
    )

    assert started.json()["started_with_token"] is None


def test_a_read_token_changes_nothing(signed_in, owner, jobs, db):
    """It reads what a viewer reads and is refused what an editor does."""
    repository_id = _ready_repository(signed_in, owner, db)
    script = _script(signed_in, _value(signed_in, owner, level="read"))

    assert script.get(f"{_ws(owner)}/runs").status_code == 200
    refused = script.post(f"{_ws(owner)}/runs", json={"repository_id": repository_id})
    assert refused.status_code == 403
    assert (
        script.post(
            f"{_ws(owner)}/repositories", json={"address": "https://github.com/a/b"}
        ).status_code
        == 403
    )
    assert jobs.runs == []


def test_a_token_follows_its_owners_role_and_stops_when_they_are_removed(
    signed_in, owner, client, db
):
    """API-03, on every request. Made by an editor to read and change; the
    editor becomes a viewer and the token only reads; the editor is removed
    and the token is as good as unknown.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    hers = sign_in_as(_browser(client), "edith@example.com")
    script = _script(client, _value(hers, owner))
    body = {"address": "https://github.com/a/b"}
    membership = db.scalars(
        select(Membership).where(Membership.user_id == edith.id)
    ).one()

    as_editor = script.post(f"{_ws(owner)}/repositories", json=body)
    membership.role = Role.VIEWER
    db.flush()
    as_viewer = script.post(f"{_ws(owner)}/repositories", json=body)
    reads = script.get(f"{_ws(owner)}/runs")
    db.delete(membership)
    db.flush()
    removed = script.get(f"{_ws(owner)}/runs")

    assert as_editor.status_code == 201
    assert (as_viewer.status_code, reads.status_code) == (403, 200)
    assert removed.status_code == 401
    assert removed.json()["error"]["code"] == "invalid_token"


def _browser(client: TestClient) -> TestClient:
    return TestClient(
        client.app, base_url="https://testserver", headers={"Origin": ORIGIN}
    )


def test_a_token_works_only_in_its_own_workspace(signed_in, owner, db):
    """Another workspace answers as not found, even one its owner is in."""
    second = Workspace(name="Second", slug="second")
    db.add(second)
    db.flush()
    db.add(Membership(user_id=owner[0].id, workspace_id=second.id, role=Role.OWNER))
    db.flush()
    script = _script(signed_in, _value(signed_in, owner))

    assert script.get(f"{_ws(owner)}/runs").status_code == 200
    assert script.get(f"/api/v1/workspaces/{second.id}/runs").status_code == 404
    assert script.get(f"/api/v1/workspaces/{uuid.uuid4()}/runs").status_code == 404


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/api/v1/me"),
        ("get", "/api/v1/account/sessions"),
        ("patch", "/api/v1/account"),
        ("post", "/api/v1/account/password"),
        ("get", "/api/v1/account/tokens"),
        ("post", "/api/v1/account/tokens"),
        ("get", "/api/v1/account/notification-preferences"),
        ("post", "/api/v1/auth/sign-out"),
    ],
)
def test_a_token_reaches_nothing_about_an_account(signed_in, owner, method, path):
    """A token is accepted by the workspace check and nowhere else. It
    cannot read a profile, change a password, see sessions, or make or list
    tokens, and a session cookie sent with it does not help.
    """
    value = _value(signed_in, owner)
    with_cookie = TestClient(
        signed_in.app,
        base_url="https://testserver",
        headers={"Authorization": f"Bearer {value}", "Origin": ORIGIN},
        cookies=dict(signed_in.cookies),
    )

    for script in (_script(signed_in, value), with_cookie):
        response = getattr(script, method)(
            path, **({} if method == "get" else {"json": {}})
        )
        assert response.status_code == 401, (path, response.text)


def test_no_route_outside_a_workspace_accepts_a_token(signed_in):
    """Holds for routes added later: only a route under a workspace may
    depend on the one function that reads a token.
    """

    def uses_workspace_check(dependant) -> bool:
        return dependant.call is deps.workspace_member or any(
            uses_workspace_check(child) for child in dependant.dependencies
        )

    # Each router is included as a group; the routes are inside it.
    routes = [
        route
        for group in signed_in.app.routes
        for route in getattr(getattr(group, "original_router", None), "routes", [])
        if hasattr(route, "dependant")
    ]
    inside = [r for r in routes if uses_workspace_check(r.dependant)]
    outside = [r for r in routes if not uses_workspace_check(r.dependant)]

    assert inside and outside
    assert all("{workspace_id}" in r.path for r in inside)
    # And every workspace route does go through it.
    assert [r.path for r in outside if "{workspace_id}" in r.path] == []


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("get", "/members", None),
        (
            "post",
            "/models",
            {
                "name": "m",
                "endpoint": "https://api.example.com/v1",
                "model": "m",
                "key": "k",
            },
        ),
        (
            "post",
            "/source-credentials",
            {"name": "c", "host": "github.com", "secret": "a-made-up-token"},
        ),
        ("get", "/tokens", None),
        ("get", "/token-rules", None),
        (
            "put",
            "/token-rules",
            {"max_days": 365, "members_may_create": True, "revoke_unused": False},
        ),
        ("post", "/invitations", {"email": "x@example.com", "role": "owner"}),
        ("delete", "/generation-defaults", None),
    ],
)
def test_a_token_cannot_do_what_only_an_owner_can(signed_in, owner, method, path, body):
    """Even its owner's. A leaked token must not read settings, change
    members, or see or replace keys.
    """
    script = _script(signed_in, _value(signed_in, owner))

    response = getattr(script, method)(
        f"{_ws(owner)}{path}", **({"json": body} if body else {})
    )

    assert response.status_code == 403, response.text
    assert "only an owner" in response.json()["error"]["message"]


def test_a_token_lists_what_an_editor_needs_to_start_a_run_and_no_more(
    signed_in, owner
):
    """An editor chooses a model and a credential by name, so may list
    them. An owner's own token gets the editor's view, not the owner's:
    not where a model is, nor how its test went.
    """
    signed_in.post(
        f"{_ws(owner)}/models",
        json={
            "name": "Main",
            "endpoint": "https://api.example.com/v1",
            "model": "m",
            "key": "a-made-up-key",
        },
    )
    script = _script(signed_in, _value(signed_in, owner))

    listed = script.get(f"{_ws(owner)}/models")

    assert listed.status_code == 200
    assert listed.json()["models"][0]["endpoint"] is None
    assert "api.example.com" not in listed.text
    assert script.get(f"{_ws(owner)}/source-credentials").status_code == 200


def test_a_request_without_a_token_or_a_session_from_a_script_is_refused(
    signed_in, owner
):
    """Reading needs a caller; changing without an Origin is still refused
    when no token says who is asking.
    """
    script = _script(signed_in)

    assert script.get(f"{_ws(owner)}/runs").status_code == 401
    refused = script.post(f"{_ws(owner)}/runs", json={})
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "bad_origin"


def test_a_token_in_the_address_is_not_looked_at(signed_in, owner):
    """A value in an address is written to request logs. It is read from
    the header alone.
    """
    value = _value(signed_in, owner)
    script = _script(signed_in)

    for name in ("token", "access_token", "authorization"):
        assert script.get(f"{_ws(owner)}/runs", params={name: value}).status_code == 401


# --- a token that cannot be used ---------------------------------------------------


def test_expired_revoked_and_unknown_tokens_get_the_same_answer(signed_in, owner, db):
    """Nothing tells a holder which it is."""
    expired = _value(signed_in, owner, name="expired")
    revoked = _value(signed_in, owner, name="revoked")
    first, second = _stored(db)
    first.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.flush()
    signed_in.delete(f"{ACCOUNT}/{second.id}")

    answers = [
        _script(signed_in, value).get(f"{_ws(owner)}/runs")
        for value in (expired, revoked, "tf_" + "x" * 43, "not-a-token")
    ]

    assert {a.status_code for a in answers} == {401}
    assert len({a.json()["error"]["message"] for a in answers}) == 1
    assert {a.json()["error"]["code"] for a in answers} == {"invalid_token"}


def test_too_many_wrong_tokens_are_refused_and_a_broken_counter_refuses_all(
    signed_in, owner
):
    """SEC-07. Wrong tokens are counted per address. If they cannot be
    counted, a right one is refused too: fail closed.
    """
    value = _value(signed_in, owner)
    url = f"{_ws(owner)}/runs"
    statuses = [
        _script(signed_in, f"tf_wrong{i}").get(url).status_code for i in range(12)
    ]

    class Broken:
        def blocked(self, key):
            raise LimiterUnavailable

        record_failure = reset = blocked

    assert statuses[0] == 401 and statuses[-1] == 429
    assert _script(signed_in, value).get(url).status_code == 429
    signed_in.app.state.limiter = Broken()
    assert _script(signed_in, value).get(url).status_code == 503


def test_revoking_is_immediate_by_its_owner_or_by_an_owner_of_the_workspace(
    signed_in, owner, client, db
):
    """And a revoked token is gone from both lists. Someone else's token
    cannot be revoked from one's own account.
    """
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    hers = sign_in_as(_browser(client), "edith@example.com")
    her_value = _value(hers, owner, name="hers")
    my_value = _value(signed_in, owner, name="mine")
    her_token, my_token = _stored(db)
    url = f"{_ws(owner)}/runs"

    not_mine = signed_in.delete(f"{ACCOUNT}/{her_token.id}")
    not_hers = hers.delete(f"{_ws(owner)}/tokens/{my_token.id}")
    by_owner = signed_in.delete(f"{_ws(owner)}/tokens/{her_token.id}")
    by_self = signed_in.delete(f"{ACCOUNT}/{my_token.id}")

    assert (not_mine.status_code, not_hers.status_code) == (404, 403)
    assert (by_owner.status_code, by_self.status_code) == (204, 204)
    assert _script(signed_in, her_value).get(url).status_code == 401
    assert _script(signed_in, my_value).get(url).status_code == 401
    assert signed_in.get(f"{_ws(owner)}/tokens").json()["tokens"] == []
    assert signed_in.delete(f"{ACCOUNT}/{my_token.id}").status_code == 404


def test_changing_a_password_revokes_that_persons_tokens(signed_in, owner, db):
    """Someone who had the password may have made one. The administrator's
    reset does the same.
    """
    value = _value(signed_in, owner)

    changed = signed_in.post(
        "/api/v1/account/password",
        json={"current_password": PASSWORD, "new_password": "a-much-longer-new-one"},
    )

    assert changed.status_code == 204, changed.text
    assert _script(signed_in, value).get(f"{_ws(owner)}/runs").status_code == 401
    again = _value(signed_in, owner)
    admin.reset_password(db, "ada@example.com", "yet-another-long-password")
    db.flush()
    assert _script(signed_in, again).get(f"{_ws(owner)}/runs").status_code == 401


# --- an owner's rules --------------------------------------------------------------


def test_switching_tokens_off_stops_new_ones_and_existing_ones_until_it_is_on_again(
    signed_in, owner
):
    """STG-07. Nothing is deleted: switching it back on brings them back."""
    value = _value(signed_in, owner)
    url, rules = f"{_ws(owner)}/runs", f"{_ws(owner)}/token-rules"
    start = signed_in.get(rules).json()

    signed_in.put(rules, json={**start, "members_may_create": False})
    refused = _make(signed_in, owner)
    while_off = _script(signed_in, value).get(url)
    signed_in.put(rules, json={**start, "members_may_create": True})

    assert start == {"max_days": 90, "members_may_create": True, "revoke_unused": True}
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "tokens_not_allowed"
    assert while_off.status_code == 401
    assert _script(signed_in, value).get(url).status_code == 200


def test_rules_accept_only_the_lifetimes_offered(signed_in, owner):
    """30, 90 or 365 days."""
    rules = f"{_ws(owner)}/token-rules"
    body = {"members_may_create": True, "revoke_unused": True}

    assert signed_in.put(rules, json={**body, "max_days": 365}).status_code == 200
    assert signed_in.put(rules, json={**body, "max_days": 400}).status_code == 422
    assert signed_in.put(rules, json={"max_days": 30}).status_code == 422


def test_tokens_nobody_has_used_for_sixty_days_are_revoked_if_the_workspace_says_so(
    signed_in, owner, db
):
    """By the scheduler. A token never used counts from when it was made. A
    workspace that switched the rule off keeps its tokens.
    """
    for name in ("stale", "never used", "fresh"):
        _value(signed_in, owner, name=name)
    stale, never, fresh = _stored(db)
    long_ago = datetime.now(UTC) - timedelta(days=61)
    stale.last_used_at = long_ago
    never.created_at = long_ago
    fresh.created_at, fresh.last_used_at = long_ago, datetime.now(UTC)
    db.flush()
    rules = f"{_ws(owner)}/token-rules"
    body = {"max_days": 90, "members_may_create": True}

    signed_in.put(rules, json={**body, "revoke_unused": False})
    kept = scheduled.revoke_unused(db)
    signed_in.put(rules, json={**body, "revoke_unused": True})
    revoked = scheduled.revoke_unused(db)

    assert (kept, revoked) == (0, 2)
    assert [t.name for t in _stored(db) if t.revoked_at is None] == ["fresh"]


# --- who may see them --------------------------------------------------------------


def test_an_owner_sees_every_token_on_the_workspace_and_others_see_their_own(
    signed_in, owner, client, db
):
    """STG-07: whose it is, what it can do, when it was used and when it
    expires. An editor cannot see the workspace's list or its rules.
    """
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    hers = sign_in_as(_browser(client), "edith@example.com")
    _value(hers, owner, name="hers", level="read")
    _value(signed_in, owner, name="mine")

    everyone = signed_in.get(f"{_ws(owner)}/tokens").json()["tokens"]
    own = hers.get(ACCOUNT).json()["tokens"]

    assert [(t["name"], t["owner"]["name"], t["level"]) for t in everyone] == [
        ("mine", "Ada", "write"),
        ("hers", "edith@example.com", "read"),
    ]
    assert set(everyone[0]) == {
        "id",
        "name",
        "last_four",
        "level",
        "workspace",
        "owner",
        "created_at",
        "expires_at",
        "last_used_at",
        "active",
    }
    assert [t["name"] for t in own] == ["hers"]
    assert hers.get(f"{_ws(owner)}/tokens").status_code == 403
    assert hers.get(f"{_ws(owner)}/token-rules").status_code == 403


def test_token_routes_need_a_session(client, owner):
    """Every route answers 401 without one."""
    some = uuid.uuid4()
    rules = {"max_days": 30, "members_may_create": True, "revoke_unused": True}

    assert client.get(ACCOUNT).status_code == 401
    assert _make(client, owner).status_code == 401
    assert client.delete(f"{ACCOUNT}/{some}").status_code == 401
    assert client.get(f"{_ws(owner)}/tokens").status_code == 401
    assert client.delete(f"{_ws(owner)}/tokens/{some}").status_code == 401
    assert client.get(f"{_ws(owner)}/token-rules").status_code == 401
    assert client.put(f"{_ws(owner)}/token-rules", json=rules).status_code == 401


def test_another_workspaces_tokens_do_not_exist(signed_in, owner, client, db):
    """The same 404 as a workspace that is not there, and nothing changes."""
    _value(signed_in, owner)
    (token,) = _stored(db)
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = sign_in_as(_browser(client), "bob@example.com")

    assert theirs.get(f"{_ws(owner)}/tokens").status_code == 404
    assert theirs.delete(f"{_ws(owner)}/tokens/{token.id}").status_code == 404
    assert theirs.get(f"{_ws(owner)}/token-rules").status_code == 404
    assert theirs.get(ACCOUNT).json()["tokens"] == []
    assert _stored(db)[0].revoked_at is None


def test_the_settings_have_no_longer_lifetime_than_a_year(settings):
    """A token always expires."""
    assert replace(settings) == settings
    from task_factory.server import tokens

    assert max(tokens.MAX_DAYS_CHOICES) == 365
