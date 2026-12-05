"""Tests for members and invitations: inviting, accepting a link, changing a
role, removing a member.

Several of these are about what an invitation must not allow: joining as a
different address, using a link twice, learning anything from how a link
fails, or leaving a workspace with nobody to manage it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    Invitation,
    Membership,
    Role,
    Session,
    User,
)
from task_factory.server import admin, identity
from task_factory.server.ratelimit import LimiterUnavailable
from task_factory.server.tests.conftest import (
    ORIGIN,
    PASSWORD,
    add_member,
    sign_in_as,
)

NEW = "nadia@example.com"
NEW_PASSWORD = "a long enough passphrase"
INVALID = "This invitation is no longer valid. Ask for a new one."


def _ws(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _invite(client, owner, email: str = NEW, role: str = "editor"):
    return client.post(f"{_ws(owner)}/invitations", json={"email": email, "role": role})


def _token(client, owner, email: str = NEW, role: str = "editor") -> str:
    response = _invite(client, owner, email, role)
    assert response.status_code == 201, response.text
    return response.json()["token"]


def _preview(client, token: str):
    return client.post("/api/v1/invitations/preview", json={"token": token})


def _accept(client, token: str, **body):
    return client.post("/api/v1/invitations/accept", json={"token": token, **body})


def _fresh(client: TestClient) -> TestClient:
    """The same application, as a browser that is not signed in."""
    return TestClient(
        client.app, base_url="https://testserver", headers={"Origin": ORIGIN}
    )


def _role(db: DbSession, workspace, email: str) -> Role | None:
    db.expire_all()
    return db.scalar(
        select(Membership.role)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == workspace.id, User.email == email)
    )


# --- inviting ----------------------------------------------------------------------


def test_inviting_returns_the_token_once_and_stores_only_its_hash(signed_in, owner, db):
    """ACC-02. The answer holds the token; the database does not, and no
    later answer does either. The invitation is for one address and role and
    expires in seven days.
    """
    response = _invite(signed_in, owner, "  Nadia@Example.com ", "viewer")

    body = response.json()
    token = body["token"]
    stored = db.scalars(select(Invitation)).one()
    listed = signed_in.get(f"{_ws(owner)}/invitations")
    assert response.status_code == 201, response.text
    assert (body["email"], body["role"]) == (NEW, "viewer")
    assert body["invited_by"] == {"id": str(owner[0].id), "name": "Ada"}
    assert len(token) >= 40
    assert stored.token_hash == identity.hash_token(token)
    assert token not in stored.token_hash
    assert timedelta(days=6, hours=23) < stored.expires_at - stored.created_at
    assert stored.expires_at - stored.created_at <= timedelta(days=7)
    assert token not in listed.text
    assert "token" not in listed.json()["invitations"][0]


def test_inviting_does_not_write_the_token_or_the_address_to_the_log(
    signed_in, owner, caplog
):
    """A token in a log is a token anyone reading the log can use."""
    with caplog.at_level("DEBUG"):
        token = _token(signed_in, owner)
        _preview(_fresh(signed_in), token)

    assert token not in caplog.text
    assert NEW not in caplog.text


def test_someone_who_is_already_a_member_cannot_be_invited(signed_in, owner, db):
    """Whatever the case the address is typed in."""
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)

    response = _invite(signed_in, owner, "Edith@Example.com")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_member"
    assert db.scalars(select(Invitation)).all() == []


def test_a_second_invitation_to_an_address_replaces_the_first(signed_in, owner):
    """One address, one live link: the earlier link stops working."""
    first = _token(signed_in, owner, role="viewer")
    second = _token(signed_in, owner, role="editor")
    visitor = _fresh(signed_in)

    listed = signed_in.get(f"{_ws(owner)}/invitations").json()["invitations"]

    assert _preview(visitor, first).status_code == 404
    assert _preview(visitor, second).json()["role"] == "editor"
    assert [(i["email"], i["role"]) for i in listed] == [(NEW, "editor")]


@pytest.mark.parametrize(
    "body",
    [
        {"email": "not-an-address", "role": "editor"},
        {"email": "a@b", "role": "editor"},
        {"email": NEW, "role": "admin"},
        {"email": NEW},
        {"email": NEW, "role": "editor", "token": "chosen-by-the-caller"},
    ],
)
def test_an_invitation_needs_an_address_and_a_known_role(signed_in, owner, body):
    """And the caller cannot choose the token."""
    response = signed_in.post(f"{_ws(owner)}/invitations", json=body)

    assert response.status_code == 422


def test_an_invitation_can_be_revoked(signed_in, owner):
    """It leaves the list and its link stops working."""
    token = _token(signed_in, owner)
    invitation_id = signed_in.get(f"{_ws(owner)}/invitations").json()["invitations"][0][
        "id"
    ]

    revoked = signed_in.delete(f"{_ws(owner)}/invitations/{invitation_id}")
    again = signed_in.delete(f"{_ws(owner)}/invitations/{invitation_id}")

    assert (revoked.status_code, again.status_code) == (204, 404)
    assert signed_in.get(f"{_ws(owner)}/invitations").json() == {"invitations": []}
    assert _preview(_fresh(signed_in), token).status_code == 404


# --- reading a link ----------------------------------------------------------------


def test_a_link_shows_what_it_offers_without_a_session(signed_in, owner):
    """The workspace, the address and the role, and whether that address
    already has an account.
    """
    token = _token(signed_in, owner, role="viewer")

    response = _preview(_fresh(signed_in), token)

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["workspace_name"] == "Acme"
    assert (body["email"], body["role"], body["has_account"]) == (NEW, "viewer", False)


def test_every_kind_of_invalid_link_gets_the_same_answer(signed_in, owner, db):
    """Expired, used, revoked and never-existed: how a link fails says
    nothing about it.
    """
    expired = _token(signed_in, owner, "expired@example.com")
    revoked = _token(signed_in, owner, "revoked@example.com")
    used = _token(signed_in, owner, "used@example.com")
    for invitation in db.scalars(select(Invitation)):
        if invitation.email == "expired@example.com":
            invitation.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        if invitation.email == "revoked@example.com":
            invitation.revoked_at = datetime.now(UTC)
    db.flush()
    visitor = _fresh(signed_in)
    assert _accept(visitor, used, name="U", password=NEW_PASSWORD).status_code == 200
    unknown = identity.new_token()[0]

    answers = [
        _preview(_fresh(signed_in), token)
        for token in (expired, revoked, used, unknown)
    ]

    assert {response.status_code for response in answers} == {404}
    assert {response.json()["error"]["code"] for response in answers} == {
        "invitation_invalid"
    }
    assert {response.json()["error"]["message"] for response in answers} == {INVALID}


def test_wrong_links_are_limited_per_address_and_fail_closed(
    signed_in, owner, limiter, monkeypatch
):
    """After five wrong tokens the next attempt is refused even with a right
    one. If attempts cannot be counted, nothing is looked up.
    """
    token = _token(signed_in, owner)
    visitor = _fresh(signed_in)
    for _ in range(5):
        assert _preview(visitor, identity.new_token()[0]).status_code == 404

    blocked = _preview(visitor, token)

    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "too_many_attempts"

    def broken(key):
        raise LimiterUnavailable("redis is down")

    monkeypatch.setattr(limiter, "blocked", broken)
    unavailable = _accept(visitor, token, name="N", password=NEW_PASSWORD)
    assert unavailable.status_code == 503


def test_a_token_is_never_taken_from_an_address(signed_in, owner):
    """It is sent in the body, so it is not written to a request log. There
    is no route with a token in its path.
    """
    token = _token(signed_in, owner)
    visitor = _fresh(signed_in)

    assert visitor.get(f"/api/v1/invitations/{token}").status_code in (404, 405)
    assert visitor.post(f"/api/v1/invitations/{token}/accept").status_code in (
        404,
        405,
    )
    paths = list(signed_in.app.openapi()["paths"])
    assert "/api/v1/invitations/accept" in paths
    assert not any("{token}" in path for path in paths)


# --- accepting ---------------------------------------------------------------------


def test_a_new_person_sets_a_name_and_password_and_is_in_the_workspace(
    signed_in, owner, db
):
    """ACC-03. The account has exactly the invited address and role, the
    password is stored only as a hash, and the person is signed in.
    """
    token = _token(signed_in, owner, role="viewer")
    visitor = _fresh(signed_in)

    response = _accept(visitor, token, name=" Nadia ", password=NEW_PASSWORD)

    user = db.scalar(select(User).where(User.email == NEW))
    me = visitor.get("/api/v1/me").json()
    assert response.status_code == 200, response.text
    assert response.json()["workspace"] == {
        "id": str(owner[1].id),
        "name": "Acme",
        "slug": "acme",
        "role": "viewer",
    }
    assert (user.name, user.email) == ("Nadia", NEW)
    assert NEW_PASSWORD not in user.password_hash
    assert _role(db, owner[1], NEW) is Role.VIEWER
    assert me["user"]["email"] == NEW
    assert [w["role"] for w in me["workspaces"]] == ["viewer"]
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert visitor.get(f"{_ws(owner)}/repositories").status_code == 200


def test_a_link_works_once(signed_in, owner, db):
    """ACC-02. The second use gets the answer every invalid link gets, and
    no second account or membership appears.
    """
    token = _token(signed_in, owner)
    assert (
        _accept(_fresh(signed_in), token, name="N", password=NEW_PASSWORD).status_code
        == 200
    )

    again = _accept(_fresh(signed_in), token, name="Other", password=NEW_PASSWORD)

    assert again.status_code == 404
    assert again.json()["error"]["message"] == INVALID
    assert len(db.scalars(select(User).where(User.email == NEW)).all()) == 1
    invitation = db.scalars(select(Invitation)).one()
    assert invitation.accepted_at is not None and invitation.accepted_by is not None


@pytest.mark.parametrize(
    "body, code",
    [
        ({"name": "Nadia", "password": "too short"}, "weak_password"),
        ({"name": "Nadia"}, "weak_password"),
        ({"name": "  ", "password": NEW_PASSWORD}, "name_required"),
        ({"password": NEW_PASSWORD}, "name_required"),
    ],
)
def test_a_weak_password_or_no_name_is_refused_and_the_link_still_works(
    signed_in, owner, db, body, code
):
    """The same password rule as everywhere. A mistake does not use up the
    invitation.
    """
    token = _token(signed_in, owner)
    visitor = _fresh(signed_in)

    refused = _accept(visitor, token, **body)

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == code
    assert db.scalar(select(User).where(User.email == NEW)) is None
    assert (
        _accept(visitor, token, name="Nadia", password=NEW_PASSWORD).status_code == 200
    )


def test_a_person_with_an_account_joins_when_signed_in_as_the_invited_address(
    signed_in, owner, client, db
):
    """Their password is not asked for again and not changed. They are now
    in two workspaces.
    """
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    token = _token(signed_in, owner, "bob@example.com", "editor")
    before = db.scalar(
        select(User.password_hash).where(User.email == "bob@example.com")
    )
    visitor = _fresh(signed_in)
    assert _preview(visitor, token).json()["has_account"] is True
    sign_in_as(visitor, "bob@example.com")

    response = _accept(visitor, token, name="Ignored", password="ignored-entirely")

    db.expire_all()
    assert response.status_code == 200, response.text
    assert _role(db, owner[1], "bob@example.com") is Role.EDITOR
    assert _role(db, other[1], "bob@example.com") is Role.OWNER
    assert other[0].password_hash == before
    assert other[0].name != "Ignored"
    names = [w["name"] for w in visitor.get("/api/v1/me").json()["workspaces"]]
    assert names == ["Acme", "Other"]


def test_a_person_with_an_account_must_sign_in_to_accept(signed_in, owner, db):
    """Holding the link is not enough to join as someone who has an account:
    a password given with the link is not a sign-in.
    """
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    token = _token(signed_in, owner, "bob@example.com")

    response = _accept(_fresh(signed_in), token, name="Bob", password=PASSWORD)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "sign_in_required"
    assert _role(db, owner[1], "bob@example.com") is None
    assert "set-cookie" not in response.headers


def test_an_invitation_cannot_be_accepted_as_a_different_address(signed_in, owner, db):
    """Someone signed in as another address is refused, whether or not the
    invited address has an account. The owner's own session cannot accept an
    invitation meant for someone else.
    """
    for_new = _token(signed_in, owner, NEW)
    admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    for_bob = _token(signed_in, owner, "bob@example.com")

    as_owner_new = _accept(signed_in, for_new, name="N", password=NEW_PASSWORD)
    as_owner_bob = _accept(signed_in, for_bob)

    for response in (as_owner_new, as_owner_bob):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "wrong_account"
    assert db.scalar(select(User).where(User.email == NEW)) is None
    assert _role(db, owner[1], "bob@example.com") is None
    # The link is not used up by the refusal.
    assert _preview(_fresh(signed_in), for_new).status_code == 200


def test_an_invitation_for_a_deactivated_account_is_not_valid(signed_in, owner, db):
    """A deactivated user cannot be brought back in by an invitation."""
    bob, _ = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    token = _token(signed_in, owner, "bob@example.com")
    visitor = _fresh(signed_in)
    sign_in_as(visitor, "bob@example.com")
    bob.is_active = False
    db.flush()

    response = _accept(visitor, token)

    assert response.status_code in (401, 404)
    assert _role(db, owner[1], "bob@example.com") is None


# --- members -------------------------------------------------------------------------


def test_an_owner_sees_the_members(signed_in, owner, db):
    """ACC-04. Name, address, role and when each joined, with the asker
    marked.
    """
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)

    members = signed_in.get(f"{_ws(owner)}/members").json()["members"]

    assert [(m["email"], m["role"], m["is_you"]) for m in members] == [
        ("ada@example.com", "owner", True),
        ("edith@example.com", "editor", False),
    ]
    assert members[0]["name"] == "Ada" and members[0]["joined_at"]
    assert "password" not in str(members).lower()


def test_changing_a_role_takes_effect_on_the_members_next_request(
    signed_in, owner, client, db
):
    """ACC-04. An editor made a viewer can read and can no longer change."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    as_edith = _fresh(signed_in)
    sign_in_as(as_edith, "edith@example.com")
    body = {"address": "https://github.com/pallets/itsdangerous"}
    assert as_edith.post(f"{_ws(owner)}/repositories", json=body).status_code == 201

    changed = signed_in.patch(
        f"{_ws(owner)}/members/{edith.id}", json={"role": "viewer"}
    )

    assert changed.status_code == 200 and changed.json()["role"] == "viewer"
    assert as_edith.get(f"{_ws(owner)}/repositories").status_code == 200
    again = {"address": "https://github.com/pallets/click"}
    assert as_edith.post(f"{_ws(owner)}/repositories", json=again).status_code == 403


def test_removing_a_member_ends_their_access_at_once_and_keeps_their_account(
    signed_in, owner, db
):
    """Their next request gets the same 404 as a workspace that does not
    exist. They can still sign in; they are simply not in this workspace.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    as_edith = _fresh(signed_in)
    sign_in_as(as_edith, "edith@example.com")
    assert as_edith.get(f"{_ws(owner)}/repositories").status_code == 200

    removed = signed_in.delete(f"{_ws(owner)}/members/{edith.id}")

    assert removed.status_code == 204
    assert as_edith.get(f"{_ws(owner)}/repositories").status_code == 404
    assert as_edith.get("/api/v1/me").json()["workspaces"] == []
    assert db.get(User, edith.id) is not None
    assert signed_in.delete(f"{_ws(owner)}/members/{edith.id}").status_code == 404


def test_a_removed_members_work_keeps_their_name(signed_in, owner, db):
    """What they started stays, with who started it."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    as_edith = _fresh(signed_in)
    sign_in_as(as_edith, "edith@example.com")
    as_edith.post(
        f"{_ws(owner)}/source-credentials",
        json={"name": "x", "host": "github.com", "secret": "y"},
    )
    added = as_edith.post(
        f"{_ws(owner)}/repositories",
        json={"address": "https://github.com/pallets/itsdangerous"},
    ).json()

    signed_in.delete(f"{_ws(owner)}/members/{edith.id}")

    from task_factory.dal.models import Repository

    repository = db.get(Repository, uuid.UUID(added["id"]))
    assert repository.created_by == edith.id


def test_a_workspace_always_keeps_an_owner(signed_in, owner, db):
    """The last owner cannot be removed or made something else, by anyone,
    including themselves. With a second owner, either can go.
    """
    url = f"{_ws(owner)}/members/{owner[0].id}"

    demoted = signed_in.patch(url, json={"role": "editor"})
    removed = signed_in.delete(url)

    for response in (demoted, removed):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "last_owner"
    assert _role(db, owner[1], "ada@example.com") is Role.OWNER

    second = add_member(db, owner[1], "olga@example.com", Role.OWNER)
    assert signed_in.patch(url, json={"role": "editor"}).status_code == 200
    assert _role(db, owner[1], "ada@example.com") is Role.EDITOR
    assert _role(db, owner[1], "olga@example.com") is Role.OWNER
    # Ada is an editor now, and can no longer manage members.
    assert signed_in.get(f"{_ws(owner)}/members").status_code == 403
    assert second.id is not None


def test_a_role_must_be_one_of_the_three(signed_in, owner, db):
    """And setting the role a member already has changes nothing."""
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    url = f"{_ws(owner)}/members/{edith.id}"

    assert signed_in.patch(url, json={"role": "admin"}).status_code == 422
    assert signed_in.patch(url, json={"role": "editor"}).json()["role"] == "editor"
    assert signed_in.patch(url, json={"role": "owner"}).json()["role"] == "owner"


# --- who may do what -----------------------------------------------------------------


def test_members_and_invitations_need_a_session(client, owner):
    """Every owner route answers 401 without one."""
    some_id = uuid.uuid4()
    base = _ws(owner)

    assert client.get(f"{base}/members").status_code == 401
    assert (
        client.patch(f"{base}/members/{some_id}", json={"role": "viewer"}).status_code
        == 401
    )
    assert client.delete(f"{base}/members/{some_id}").status_code == 401
    assert client.get(f"{base}/invitations").status_code == 401
    assert _invite(client, owner).status_code == 401
    assert client.delete(f"{base}/invitations/{some_id}").status_code == 401


@pytest.mark.parametrize("role", [Role.EDITOR, Role.VIEWER])
def test_only_an_owner_sees_or_changes_members_and_invitations(
    signed_in, owner, db, role
):
    """Settings are the owner's. An editor cannot invite, and cannot make
    themselves an owner.
    """
    member = add_member(db, owner[1], "member@example.com", role)
    token = _token(signed_in, owner)
    invitation_id = signed_in.get(f"{_ws(owner)}/invitations").json()["invitations"][0][
        "id"
    ]
    as_member = _fresh(signed_in)
    sign_in_as(as_member, "member@example.com")
    base = _ws(owner)

    assert as_member.get(f"{base}/members").status_code == 403
    assert as_member.get(f"{base}/invitations").status_code == 403
    assert _invite(as_member, owner, "friend@example.com").status_code == 403
    assert (
        as_member.patch(
            f"{base}/members/{member.id}", json={"role": "owner"}
        ).status_code
        == 403
    )
    assert as_member.delete(f"{base}/members/{owner[0].id}").status_code == 403
    assert as_member.delete(f"{base}/invitations/{invitation_id}").status_code == 403
    assert _role(db, owner[1], "member@example.com") is role
    assert _preview(_fresh(signed_in), token).status_code == 200


def test_another_workspaces_members_and_invitations_do_not_exist(signed_in, owner, db):
    """The same 404 as a workspace that is not there. An owner elsewhere
    cannot list, change, remove or revoke here.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    _token(signed_in, owner)
    invitation_id = signed_in.get(f"{_ws(owner)}/invitations").json()["invitations"][0][
        "id"
    ]
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    as_bob = _fresh(signed_in)
    sign_in_as(as_bob, "bob@example.com")
    theirs, mine = _ws(owner), _ws(other)

    assert as_bob.get(f"{theirs}/members").status_code == 404
    assert as_bob.get(f"{theirs}/invitations").status_code == 404
    assert _invite(as_bob, owner, "friend@example.com").status_code == 404
    # Bob's own workspace, Ada's member and invitation.
    assert (
        as_bob.patch(f"{mine}/members/{edith.id}", json={"role": "owner"}).status_code
        == 404
    )
    assert as_bob.delete(f"{mine}/members/{edith.id}").status_code == 404
    assert as_bob.delete(f"{mine}/invitations/{invitation_id}").status_code == 404
    assert _role(db, owner[1], "edith@example.com") is Role.EDITOR
    assert len(signed_in.get(f"{theirs}/invitations").json()["invitations"]) == 1


# --- the admin command ---------------------------------------------------------------


def test_reset_password_sets_a_new_one_and_signs_the_user_out_everywhere(
    signed_in, owner, db
):
    """For someone who has forgotten theirs. Whoever held a session, or knew
    the old password, is out.
    """
    assert db.scalars(select(Session)).all() != []

    user = admin.reset_password(db, " Ada@Example.com ", "a brand new passphrase")

    fresh = _fresh(signed_in)
    old = fresh.post(
        "/api/v1/auth/sign-in", json={"email": "ada@example.com", "password": PASSWORD}
    )
    new = fresh.post(
        "/api/v1/auth/sign-in",
        json={"email": "ada@example.com", "password": "a brand new passphrase"},
    )
    assert user.email == "ada@example.com"
    assert signed_in.get("/api/v1/me").status_code == 401
    assert (old.status_code, new.status_code) == (401, 200)


def test_reset_password_refuses_an_unknown_user_and_a_weak_password(owner, db):
    """Nothing is changed in either case."""
    before = owner[0].password_hash

    with pytest.raises(admin.AdminError, match="no user"):
        admin.reset_password(db, "nobody@example.com", "a brand new passphrase")
    with pytest.raises(identity.PasswordRejected):
        admin.reset_password(db, "ada@example.com", "short")

    db.refresh(owner[0])
    assert owner[0].password_hash == before
