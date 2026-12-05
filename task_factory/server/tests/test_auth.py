"""Tests for sign-in, sessions and sign-out (docs/TDD.md, 8.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Session, User
from task_factory.server import identity
from task_factory.server.tests.conftest import PASSWORD

SIGN_IN = "/api/v1/auth/sign-in"
GOOD = {"email": "ada@example.com", "password": PASSWORD}


def _cookie_header(response) -> str:
    return response.headers["set-cookie"]


def test_the_right_password_signs_in_and_returns_the_user(client, owner):
    """The plain case: the user and their workspaces come back, with the role."""
    user, workspace = owner

    response = client.post(SIGN_IN, json=GOOD)

    assert response.status_code == 200
    assert response.json() == {
        "user": {"id": str(user.id), "email": "ada@example.com", "name": "Ada"},
        "workspaces": [
            {
                "id": str(workspace.id),
                "name": "Acme",
                "slug": "acme",
                "role": "owner",
            }
        ],
    }


def test_the_session_cookie_cannot_be_read_by_scripts_or_sent_cross_site(client, owner):
    """The flags that protect the session: HttpOnly, SameSite=Lax, and a
    lifetime no longer than the absolute limit. Not Secure here only because
    the test origin is http://localhost.
    """
    cookie = _cookie_header(client.post(SIGN_IN, json=GOOD))

    assert cookie.startswith("tf_session=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert f"Max-Age={30 * 24 * 3600}" in cookie
    assert "Secure" not in cookie


def test_the_cookie_is_secure_when_the_application_is_served_over_https(
    db, limiter, owner
):
    """In any real deployment the origin is https and the cookie is Secure."""
    from task_factory.server.app import create_app
    from task_factory.server.deps import get_db
    from task_factory.server.jobs import MemoryQueue
    from task_factory.server.settings import Settings

    settings = Settings("x", "x", "https://app.example.com")
    app = create_app(settings, None, limiter, lambda: True, MemoryQueue())
    app.dependency_overrides[get_db] = lambda: db
    https = TestClient(app, headers={"Origin": "https://app.example.com"})

    assert "Secure" in _cookie_header(https.post(SIGN_IN, json=GOOD))


def test_only_a_hash_of_the_session_token_is_stored(client, owner, db: DbSession):
    """A copy of the sessions table must not be usable to sign in."""
    response = client.post(SIGN_IN, json=GOOD)
    token = response.cookies["tf_session"]

    stored = db.scalar(select(Session))

    assert len(token) >= 40
    assert stored.token_hash != token
    assert token not in stored.token_hash
    assert len(stored.token_hash) == 64


def test_a_wrong_password_and_an_unknown_email_look_the_same(client, owner):
    """Neither the status, the code nor the message says which was wrong, so
    the route cannot be used to find out which emails have accounts.
    """
    wrong = client.post(SIGN_IN, json={**GOOD, "password": "not the password"})
    unknown = client.post(SIGN_IN, json={**GOOD, "email": "nobody@example.com"})

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_credentials"
    assert {**wrong.json()["error"], "reference": ""} == {
        **unknown.json()["error"],
        "reference": "",
    }
    assert "set-cookie" not in wrong.headers


def test_an_unknown_email_still_costs_a_password_hash(db, monkeypatch):
    """Otherwise an unknown email would answer faster than a wrong password,
    and timing would reveal which emails have accounts.
    """
    verified = []
    monkeypatch.setattr(identity, "_matches", lambda h, p: verified.append(h) or False)

    assert identity.authenticate(db, "nobody@example.com", "whatever") is None
    assert verified == [identity._DUMMY_HASH]


def test_email_is_matched_whatever_its_case_or_spacing(client, owner):
    """People type their address differently on different days."""
    response = client.post(SIGN_IN, json={**GOOD, "email": "  Ada@Example.COM "})

    assert response.status_code == 200


def test_a_deactivated_user_cannot_sign_in_and_their_session_stops(
    signed_in, owner, db: DbSession
):
    """Deactivating a user takes effect at once, not when a session expires."""
    owner[0].is_active = False
    db.flush()

    assert signed_in.get("/api/v1/me").status_code == 401
    assert signed_in.post(SIGN_IN, json=GOOD).status_code == 401


def test_repeated_failures_lock_sign_in_even_for_the_right_password(client, owner):
    """Five failures, then refused for the rest of the window, right password
    or not: a correct guess during a lock-out must tell an attacker nothing.
    """
    bad = {**GOOD, "password": "wrong wrong wrong"}
    for _ in range(5):
        assert client.post(SIGN_IN, json=bad).status_code == 401

    locked = client.post(SIGN_IN, json=GOOD)

    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "too_many_attempts"
    assert locked.headers["retry-after"] == "900"
    assert "set-cookie" not in locked.headers


def test_a_lock_out_ends_when_the_window_does(client, owner, limiter):
    """A lock-out is temporary: after the window, the right password works."""
    clock = [1000.0]
    limiter.now = lambda: clock[0]
    bad = {**GOOD, "password": "wrong wrong wrong"}
    for _ in range(5):
        client.post(SIGN_IN, json=bad)
    assert client.post(SIGN_IN, json=GOOD).status_code == 429

    clock[0] += 901

    assert client.post(SIGN_IN, json=GOOD).status_code == 200


def test_a_successful_sign_in_clears_earlier_failures(client, owner):
    """Four mistakes, then success, then four more: never locked out."""
    bad = {**GOOD, "password": "wrong wrong wrong"}
    for _ in range(4):
        client.post(SIGN_IN, json=bad)
    assert client.post(SIGN_IN, json=GOOD).status_code == 200
    for _ in range(4):
        client.post(SIGN_IN, json=bad)

    assert client.post(SIGN_IN, json=GOOD).status_code == 200


def test_failures_for_one_email_do_not_lock_another(client, owner, db):
    """The counter is per email and address, so one account under attack does
    not stop everyone at that address signing in.
    """
    for _ in range(5):
        client.post(SIGN_IN, json={"email": "other@example.com", "password": "x" * 12})

    assert client.post(SIGN_IN, json=GOOD).status_code == 200


def test_sign_in_is_refused_when_attempts_cannot_be_counted(client, owner, limiter):
    """Fail closed: if the counter is unreachable, nobody is signed in, even
    with the right password.
    """
    from task_factory.server.ratelimit import LimiterUnavailable

    def down(key: str) -> bool:
        raise LimiterUnavailable("connection refused")

    limiter.blocked = down

    response = client.post(SIGN_IN, json=GOOD)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "unavailable"
    assert "set-cookie" not in response.headers


def test_me_needs_a_session(client, signed_in):
    """With a session: the user. Without the cookie: 401, in the error format."""
    assert signed_in.get("/api/v1/me").json()["user"]["email"] == "ada@example.com"

    signed_in.cookies.clear()
    response = signed_in.get("/api/v1/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_signed_in"


def test_a_made_up_session_token_is_refused(client, owner):
    """A token that was never issued identifies nobody."""
    client.cookies.set("tf_session", "A" * 43)

    assert client.get("/api/v1/me").status_code == 401


def test_sign_out_ends_the_session_on_the_server(signed_in, db: DbSession):
    """The cookie is cleared, and the token no longer works even if a copy of
    it is replayed: the session row is gone.
    """
    token = signed_in.cookies["tf_session"]

    response = signed_in.post("/api/v1/auth/sign-out")

    assert response.status_code == 204
    assert 'tf_session=""' in _cookie_header(response)
    assert db.scalar(select(Session)) is None
    signed_in.cookies.set("tf_session", token)
    assert signed_in.get("/api/v1/me").status_code == 401


def test_sign_out_without_a_session_still_succeeds(client):
    """Signing out twice, or with an expired session, is not an error."""
    assert client.post("/api/v1/auth/sign-out").status_code == 204


def test_signing_in_again_replaces_the_old_session(signed_in, db: DbSession):
    """One session per sign-in: the one presented is ended, not left behind."""
    old = signed_in.cookies["tf_session"]

    signed_in.post(SIGN_IN, json=GOOD)

    new = signed_in.cookies["tf_session"]
    assert new != old
    assert len(db.scalars(select(Session)).all()) == 1


def test_a_session_ends_after_the_idle_limit(signed_in, db: DbSession):
    """14 days without use, and the session is refused and removed."""
    session = db.scalar(select(Session))
    session.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.flush()

    assert signed_in.get("/api/v1/me").status_code == 401
    assert db.scalar(select(Session)) is None


def test_use_extends_a_session_but_never_past_the_absolute_limit(
    signed_in, db: DbSession, settings
):
    """A session used every day still ends 30 days after it began."""
    session = db.scalar(select(Session))
    began = datetime.now(UTC) - timedelta(days=25)
    session.created_at = began
    session.last_used_at = datetime.now(UTC) - timedelta(hours=1)
    session.expires_at = datetime.now(UTC) + timedelta(days=1)
    db.flush()

    assert signed_in.get("/api/v1/me").status_code == 200

    db.refresh(session)
    assert session.expires_at == began + settings.session_absolute
    assert session.expires_at < datetime.now(UTC) + settings.session_idle


def test_passwords_are_stored_as_argon2id_hashes(owner, db: DbSession):
    """Never the password, and the algorithm the design names."""
    stored = db.scalar(select(User)).password_hash

    assert stored.startswith("$argon2id$")
    assert PASSWORD not in stored


def test_a_very_long_password_is_refused_without_being_hashed(db, owner, monkeypatch):
    """Hashing megabytes on request would let anyone tie up the server."""
    hashed = []
    monkeypatch.setattr(identity, "_matches", lambda h, p: hashed.append(p) or True)

    assert identity.authenticate(db, "ada@example.com", "x" * 5000) is None
    assert hashed == [""]


def test_a_request_that_changes_something_must_come_from_the_application(client, owner):
    """Another site can make a signed-in browser send a request, but cannot
    forge its Origin. Wrong origin or none: refused, before anything is read.
    """
    other = client.post(SIGN_IN, json=GOOD, headers={"Origin": "https://evil.example"})
    client.headers.pop("Origin")
    missing = client.post(SIGN_IN, json=GOOD)

    for response in (other, missing):
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "bad_origin"
        assert "set-cookie" not in response.headers
    # Reading needs no Origin: this is refused for having no session (401),
    # not for where it came from (403).
    assert client.get("/api/v1/me").status_code == 401


def test_a_rejected_request_does_not_echo_the_password(client):
    """A validation error names the field, never its value."""
    response = client.post(SIGN_IN, json={"email": "a@b.c", "password": ""})

    assert response.status_code == 422
    assert response.json()["error"]["message"] == "Invalid request: password."
    extra = client.post(SIGN_IN, json={**GOOD, "remember": True, "password": "s3cret!"})
    assert "s3cret!" not in extra.text
