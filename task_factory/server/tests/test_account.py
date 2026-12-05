"""Tests for a person's own account: name, password and sessions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Role, Session, User
from task_factory.server import identity
from task_factory.server.ratelimit import LimiterUnavailable
from task_factory.server.tests.conftest import (
    ORIGIN,
    PASSWORD,
    add_member,
    sign_in_as,
)

NEW = "a brand new passphrase"
ACCOUNT = "/api/v1/account"


def _browser(client: TestClient, agent: str = "Second browser") -> TestClient:
    """The same application, as another browser, not signed in."""
    return TestClient(
        client.app,
        base_url="https://testserver",
        headers={"Origin": ORIGIN, "User-Agent": agent},
    )


def _signed_in(client: TestClient, email: str = "ada@example.com", **kw) -> TestClient:
    browser = _browser(client, **kw)
    sign_in_as(browser, email)
    return browser


def _change(client, current: str = PASSWORD, new: str = NEW):
    return client.post(
        f"{ACCOUNT}/password", json={"current_password": current, "new_password": new}
    )


def _sign_in(client, password: str, email: str = "ada@example.com") -> int:
    return (
        _browser(client)
        .post("/api/v1/auth/sign-in", json={"email": email, "password": password})
        .status_code
    )


def _sessions(db: DbSession, user: User) -> list[Session]:
    db.expire_all()
    return list(db.scalars(select(Session).where(Session.user_id == user.id)))


# --- name ---------------------------------------------------------------------------


def test_a_person_changes_their_name(signed_in, owner, db):
    """ACC-06. Trimmed, and what `/me` returns from then on."""
    response = signed_in.patch(ACCOUNT, json={"name": "  Ada Byron  "})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "id": str(owner[0].id),
        "email": "ada@example.com",
        "name": "Ada Byron",
    }
    assert signed_in.get("/api/v1/me").json()["user"]["name"] == "Ada Byron"


@pytest.mark.parametrize(
    "body",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 201},
        {},
        {"name": "Ada", "email": "someone-else@example.com"},
        {"name": "Ada", "is_active": False},
        {"name": "Ada", "password_hash": "x"},
    ],
)
def test_only_a_name_can_be_changed_and_it_cannot_be_empty(signed_in, owner, db, body):
    """The email, in particular, cannot be changed here: a new address would
    have to be proved first. Unknown fields are refused, not ignored.
    """
    response = signed_in.patch(ACCOUNT, json=body)

    db.refresh(owner[0])
    assert response.status_code == 422
    assert (owner[0].name, owner[0].email) == ("Ada", "ada@example.com")


# --- password -----------------------------------------------------------------------


def test_changing_a_password_replaces_it(signed_in, owner, db):
    """ACC-06. The old one no longer signs in; the new one does. It is stored
    only as a hash, and the answer says nothing about it.
    """
    response = _change(signed_in)

    db.refresh(owner[0])
    assert response.status_code == 204, response.text
    assert response.text == ""
    assert NEW not in owner[0].password_hash
    assert (_sign_in(signed_in, PASSWORD), _sign_in(signed_in, NEW)) == (401, 200)


def test_a_password_change_ends_every_other_session_and_replaces_this_one(
    signed_in, owner, db
):
    """Whoever else held a session is out. This browser keeps working, on a
    new session: the one it had before the change no longer exists.
    """
    other = _signed_in(signed_in)
    before = {s.token_hash for s in _sessions(db, owner[0])}
    old_cookie = signed_in.cookies.get(identity.SESSION_COOKIE)
    assert len(before) == 2

    response = _change(signed_in)

    after = _sessions(db, owner[0])
    assert response.status_code == 204
    assert len(after) == 1
    assert after[0].token_hash not in before
    assert other.get("/api/v1/me").status_code == 401
    assert signed_in.get("/api/v1/me").status_code == 200
    assert signed_in.cookies.get(identity.SESSION_COOKIE) != old_cookie
    # The session this browser had before the change is gone too.
    stale = _browser(signed_in)
    stale.cookies.set(identity.SESSION_COOKIE, old_cookie)
    assert stale.get("/api/v1/me").status_code == 401
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_the_current_password_is_required_and_a_wrong_one_changes_nothing(
    signed_in, owner, db
):
    """A session alone is not enough. Refused as a wrong value, not as "not
    signed in": the session is fine.
    """
    before = owner[0].password_hash
    sessions = len(_sessions(db, owner[0]))

    response = _change(signed_in, current="not the password")

    db.refresh(owner[0])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "wrong_password"
    assert owner[0].password_hash == before
    assert len(_sessions(db, owner[0])) == sessions
    assert signed_in.get("/api/v1/me").status_code == 200
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "new, code",
    [
        ("too short", "weak_password"),
        ("x" * 201, "weak_password"),
        (PASSWORD, "same_password"),
    ],
)
def test_the_new_password_must_meet_the_rule_and_differ(
    signed_in, owner, db, new, code
):
    """The rule there already is, and not the password already in use."""
    before = owner[0].password_hash

    response = _change(signed_in, new=new)

    db.refresh(owner[0])
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert owner[0].password_hash == before


def test_wrong_passwords_are_limited_and_share_sign_ins_allowance(
    signed_in, owner, limiter
):
    """Five wrong attempts refuse further ones, even with the right password.
    The count is the one sign-in uses for this person and address, so
    guessing here and guessing there cannot be alternated.
    """
    for _ in range(5):
        assert _change(signed_in, current="a wrong guess").status_code == 422

    blocked = _change(signed_in)

    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "too_many_attempts"
    assert "retry-after" in blocked.headers
    # Sign-in from the same address is refused too, with the right password:
    # the two share one count.
    assert _sign_in(signed_in, PASSWORD) == 429


def test_a_password_cannot_be_changed_if_attempts_cannot_be_counted(
    signed_in, owner, db, limiter, monkeypatch
):
    """Fail closed: a guard that cannot check refuses."""
    before = owner[0].password_hash

    def broken(key):
        raise LimiterUnavailable("redis is down")

    monkeypatch.setattr(limiter, "blocked", broken)

    response = _change(signed_in)

    db.refresh(owner[0])
    assert response.status_code == 503
    assert owner[0].password_hash == before


def test_a_password_change_writes_no_password_to_the_log(signed_in, owner, caplog):
    """Neither the old nor the new, whether the change succeeds or not."""
    with caplog.at_level("DEBUG"):
        _change(signed_in, current="a wrong guess that is long")
        _change(signed_in)

    for secret in (PASSWORD, NEW, "a wrong guess that is long"):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "body",
    [
        {"new_password": NEW},
        {"current_password": PASSWORD},
        {"current_password": PASSWORD, "new_password": NEW, "user_id": "x"},
        {"current_password": "", "new_password": NEW},
    ],
)
def test_a_password_change_needs_both_passwords_and_nothing_else(
    signed_in, owner, body
):
    """There is no way to name another person's account."""
    assert signed_in.post(f"{ACCOUNT}/password", json=body).status_code == 422


# --- sessions -----------------------------------------------------------------------


def test_a_person_sees_where_they_are_signed_in(signed_in, owner, db):
    """ACC-06. Each session with what the browser said it was, when it began
    and was last used, and which one is this. No token and no hash.
    """
    _signed_in(signed_in, agent="Mozilla/5.0 (X11; Linux) Firefox/130.0")

    response = signed_in.get(f"{ACCOUNT}/sessions")

    sessions = response.json()["sessions"]
    assert response.status_code == 200
    assert len(sessions) == 2
    assert [s["current"] for s in sessions].count(True) == 1
    other = next(s for s in sessions if not s["current"])
    assert other["user_agent"] == "Mozilla/5.0 (X11; Linux) Firefox/130.0"
    assert set(other) == {
        "id",
        "user_agent",
        "address",
        "created_at",
        "last_used_at",
        "current",
    }
    for stored in _sessions(db, owner[0]):
        assert stored.token_hash not in response.text
    assert signed_in.cookies.get(identity.SESSION_COOKIE) not in response.text


def test_an_expired_session_is_not_listed(signed_in, owner, db):
    """It can no longer be used, so it is not a place they are signed in."""
    _signed_in(signed_in)
    current = identity.hash_token(signed_in.cookies.get(identity.SESSION_COOKIE))
    for session in _sessions(db, owner[0]):
        if session.token_hash != current:
            session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.flush()

    sessions = signed_in.get(f"{ACCOUNT}/sessions").json()["sessions"]

    assert [s["current"] for s in sessions] == [True]


def test_ending_one_session_signs_that_browser_out_and_no_other(signed_in, owner, db):
    """The browser ended is refused on its next request; this one goes on."""
    other = _signed_in(signed_in)
    target = next(
        s
        for s in signed_in.get(f"{ACCOUNT}/sessions").json()["sessions"]
        if not s["current"]
    )

    response = signed_in.delete(f"{ACCOUNT}/sessions/{target['id']}")

    assert response.status_code == 204
    assert other.get("/api/v1/me").status_code == 401
    assert signed_in.get("/api/v1/me").status_code == 200
    assert signed_in.delete(f"{ACCOUNT}/sessions/{target['id']}").status_code == 404
    assert "set-cookie" not in response.headers


def test_ending_the_session_in_use_is_signing_out(signed_in, owner, db):
    """The cookie is cleared and the session no longer exists."""
    current = next(
        s
        for s in signed_in.get(f"{ACCOUNT}/sessions").json()["sessions"]
        if s["current"]
    )

    response = signed_in.delete(f"{ACCOUNT}/sessions/{current['id']}")

    assert response.status_code == 204
    assert identity.SESSION_COOKIE in response.headers["set-cookie"]
    assert _sessions(db, owner[0]) == []


def test_signing_out_everywhere_else_leaves_only_this_session(signed_in, owner, db):
    """ACC-06. Two other browsers are ended; this one is not."""
    first, second = _signed_in(signed_in), _signed_in(signed_in)

    response = signed_in.post(f"{ACCOUNT}/sessions/end-others")

    assert response.json() == {"ended": 2}
    assert first.get("/api/v1/me").status_code == 401
    assert second.get("/api/v1/me").status_code == 401
    assert signed_in.get("/api/v1/me").status_code == 200
    assert len(_sessions(db, owner[0])) == 1
    assert signed_in.post(f"{ACCOUNT}/sessions/end-others").json() == {"ended": 0}


def test_another_persons_sessions_cannot_be_seen_or_ended(signed_in, owner, db):
    """Their session id answers like one that does not exist, and "sign out
    everywhere else" ends only the caller's own.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    as_edith = _signed_in(signed_in, "edith@example.com")
    hers = _sessions(db, edith)[0]

    listed = signed_in.get(f"{ACCOUNT}/sessions").json()["sessions"]
    ended = signed_in.delete(f"{ACCOUNT}/sessions/{hers.id}")
    signed_in.post(f"{ACCOUNT}/sessions/end-others")

    assert str(hers.id) not in [s["id"] for s in listed]
    assert ended.status_code == 404
    assert as_edith.get("/api/v1/me").status_code == 200
    assert len(_sessions(db, edith)) == 1


def test_changing_one_persons_password_leaves_everyone_else_signed_in(
    signed_in, owner, db
):
    """Only the sessions of the person whose password changed are ended."""
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    as_edith = _signed_in(signed_in, "edith@example.com")

    assert _change(signed_in).status_code == 204

    assert as_edith.get("/api/v1/me").status_code == 200
    assert _sign_in(signed_in, PASSWORD, "edith@example.com") == 200


# --- no session ---------------------------------------------------------------------


def test_the_account_needs_a_session(client, owner):
    """Every route answers 401 without one."""
    assert client.patch(ACCOUNT, json={"name": "x"}).status_code == 401
    assert _change(client).status_code == 401
    assert client.get(f"{ACCOUNT}/sessions").status_code == 401
    assert client.delete(f"{ACCOUNT}/sessions/{uuid.uuid4()}").status_code == 401
    assert client.post(f"{ACCOUNT}/sessions/end-others").status_code == 401
