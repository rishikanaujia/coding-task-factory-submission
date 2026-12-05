"""Tests for email in the API (docs/PLATFORM_SLICES.md, P15): an invitation
mailed, a password reset, notifications by email, and what happens when
mail is not set up.

No mail is sent here. The API stores a message and sends a job by name;
these tests read the stored message, and decrypt its secret as a worker
would to check it is the right one.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import mail
from task_factory.dal.models import (
    ApiToken,
    Email,
    Invitation,
    PasswordReset,
    Role,
    Session,
    User,
)
from task_factory.server import identity
from task_factory.server.settings import Settings
from task_factory.server.tests.conftest import (
    KEYRING,
    PASSWORD,
    add_member,
    sign_in_as,
)
from task_factory.server.tests.test_members import NEW, _accept, _fresh, _invite, _ws
from task_factory.server.tests.test_tokens import _make as _make_token
from task_factory.utils.crypto import Keyring, email_context

ASK = "/api/v1/auth/password-reset"
CONFIRM = "/api/v1/auth/password-reset/confirm"
SIGN_IN = "/api/v1/auth/sign-in"
PREFERENCES = "/api/v1/account/notification-preferences"
NEW_PASSWORD = "a brand new long password"


@pytest.fixture
def mailed(settings: Settings) -> None:
    """This server sends mail."""
    object.__setattr__(settings, "mail_configured", True)
    object.__setattr__(settings, "mail_from", "no-reply@example.com")


def _emails(db: DbSession) -> list[Email]:
    db.expire_all()
    return list(db.scalars(select(Email).order_by(Email.created_at)))


def _secret(email: Email) -> str:
    """The link's secret, decrypted as a worker would."""
    return KEYRING.decrypt(
        bytes(email.secret), email.key_version, email_context(email.id)
    )


def _ask(client, email: str = "ada@example.com"):
    return client.post(ASK, json={"email": email})


def _link(db: DbSession, client, email: str = "ada@example.com") -> str:
    """Ask for a reset and return the secret that was mailed."""
    assert _ask(client, email).status_code == 202
    return _secret(_emails(db)[-1])


# --- an invitation -----------------------------------------------------------------


def test_an_invitation_is_mailed_to_the_address_with_its_link(
    signed_in, owner, jobs, db, mailed
):
    """ACC-02. A message to the invited address, saying who invited them
    to what and as what. Its link holds the invitation's own secret, which
    is stored only encrypted; the job is sent after the commit.
    """
    response = _invite(signed_in, owner)

    (email,) = _emails(db)
    invitation = db.scalars(select(Invitation)).one()
    assert response.status_code == 201, response.text
    assert jobs.emails == [email.id]
    assert (email.kind, email.to_address, email.status) == ("invitation", NEW, "queued")
    assert email.subject == "You are invited to Acme on Task Factory"
    assert "Ada invited you to join Acme on Task Factory as an editor." in email.body
    assert f"Accept the invitation: {mail.LINK}" in email.body
    assert email.link_path == f"/invite#{mail.SECRET}"
    assert email.invitation_id == invitation.id
    # The mailed secret is the one the invitation's hash matches, and the
    # one shown once to the owner.
    assert identity.hash_token(_secret(email)) == invitation.token_hash
    assert _secret(email) == response.json()["token"]
    stored = f"{email.body}{email.link_path}{email.subject}{bytes(email.secret)!r}"
    assert response.json()["token"] not in stored


def test_the_members_page_is_told_how_an_invitations_mail_stands(
    signed_in, owner, db, mailed
):
    """Waiting, then sent; or failed, with the reason. Never the secret."""
    made = _invite(signed_in, owner).json()
    url = f"{_ws(owner)}/invitations"
    (email,) = _emails(db)

    waiting = signed_in.get(url).json()["invitations"][0]
    # Refused once and waiting for another try: the reason is given now.
    email.error = "The mail server does not offer encryption."
    db.flush()
    retrying = signed_in.get(url).json()["invitations"][0]
    email.status, email.error = "failed", "The mail server refused: no such user"
    db.flush()
    failed = signed_in.get(url).json()["invitations"][0]
    email.status, email.error = "sent", None
    db.flush()
    sent = signed_in.get(url).json()["invitations"][0]

    assert (made["mail"], waiting["mail"], waiting["mail_error"]) == (
        "queued",
        "queued",
        None,
    )
    assert (retrying["mail"], retrying["mail_error"]) == (
        "queued",
        "The mail server does not offer encryption.",
    )
    assert (failed["mail"], failed["mail_error"]) == (
        "failed",
        "The mail server refused: no such user",
    )
    assert (sent["mail"], sent["mail_error"]) == ("sent", None)
    assert "token" not in waiting


@pytest.mark.parametrize("missing", ["mail", "key"])
def test_without_mail_or_a_key_an_invitation_is_made_and_nothing_is_queued(
    signed_in, owner, jobs, db, settings, missing
):
    """Fail closed, and say so: the link is still given once, to be copied,
    and the invitation says no mail was sent. A secret is never stored in
    the clear to get a mail out.
    """
    if missing == "key":
        object.__setattr__(settings, "mail_configured", True)
        object.__setattr__(settings, "keyring", Keyring())

    response = _invite(signed_in, owner)

    assert response.status_code == 201, response.text
    assert response.json()["token"] and response.json()["mail"] is None
    assert _emails(db) == [] and jobs.emails == []
    # The link still works.
    joined = _accept(
        _fresh(signed_in), response.json()["token"], name="N", password=PASSWORD
    )
    assert joined.status_code == 200, joined.text


@pytest.mark.parametrize("how", ["revoked", "replaced"])
def test_an_invitation_that_ends_takes_its_unsent_mail_with_it(
    signed_in, owner, db, mailed, how
):
    """Mirrors the running product, where a revoked invitation's mail went
    on being tried. Revoked, or replaced by a second invitation to the same
    address: the first's mail is given up on and its secret removed, so a
    dead link is never sent. A mail that has already gone is left as it is.
    """
    first = _invite(signed_in, owner).json()
    (waiting,) = _emails(db)

    if how == "revoked":
        signed_in.delete(f"{_ws(owner)}/invitations/{first['id']}")
    else:
        _invite(signed_in, owner)

    old = _emails(db)[0]
    assert old.id == waiting.id
    assert (old.status, old.secret) == ("failed", None)
    assert old.error == "The invitation ended before its mail was sent."
    if how == "replaced":
        new = _emails(db)[1]
        assert (new.status, new.secret is not None) == ("queued", True)


def test_a_mail_already_sent_is_not_touched_when_its_invitation_is_revoked(
    signed_in, owner, db, mailed
):
    """It went; saying otherwise afterwards would be untrue."""
    first = _invite(signed_in, owner).json()
    (email,) = _emails(db)
    email.status, email.secret = "sent", None
    db.flush()

    signed_in.delete(f"{_ws(owner)}/invitations/{first['id']}")

    assert (_emails(db)[0].status, _emails(db)[0].error) == ("sent", None)


# --- a forgotten password ----------------------------------------------------------


def test_asking_gives_the_same_answer_for_an_account_and_for_none(
    client, owner, jobs, db, mailed
):
    """It cannot be used to find out who has an account. Only the real
    address gets a message, with a link stored as a hash that ends in an
    hour.
    """
    known = _ask(client)
    unknown = _ask(client, "nobody@example.com")

    (email,) = _emails(db)
    (reset,) = db.scalars(select(PasswordReset)).all()
    assert (known.status_code, known.content) == (unknown.status_code, unknown.content)
    assert known.status_code == 202 and known.content == b""
    assert jobs.emails == [email.id]
    assert (email.kind, email.to_address) == ("password_reset", "ada@example.com")
    assert email.subject == "Reset your Task Factory password"
    assert email.link_path == f"/reset-password#{mail.SECRET}"
    assert "your password has not changed" in email.body
    assert reset.user_id == owner[0].id
    assert identity.hash_token(_secret(email)) == reset.token_hash
    left = reset.expires_at - datetime.now(UTC)
    assert timedelta(minutes=59) < left <= timedelta(hours=1)


def test_the_link_sets_a_new_password_once_and_ends_everything_before_it(
    signed_in, owner, client, db, mailed
):
    """The new password signs in and the old one does not. Every session
    the person had is ended and their API tokens are revoked. The link
    then stops working.
    """
    _make_token(signed_in, owner)
    token = _link(db, _fresh(client))

    done = _fresh(client).post(
        CONFIRM, json={"token": token, "new_password": NEW_PASSWORD}
    )
    again = _fresh(client).post(
        CONFIRM, json={"token": token, "new_password": "x" * 20}
    )

    assert done.status_code == 204, done.text
    assert again.status_code == 404
    assert again.json()["error"]["code"] == "reset_invalid"
    assert db.scalars(select(Session)).all() == []
    assert all(t.revoked_at for t in db.scalars(select(ApiToken)))
    assert signed_in.get("/api/v1/me").status_code == 401
    fresh = _fresh(client)
    assert (
        fresh.post(
            SIGN_IN, json={"email": "ada@example.com", "password": PASSWORD}
        ).status_code
        == 401
    )
    assert (
        fresh.post(
            SIGN_IN, json={"email": "ada@example.com", "password": NEW_PASSWORD}
        ).status_code
        == 200
    )


@pytest.mark.parametrize("how", ["expired", "asked again", "changed", "unknown"])
def test_a_link_that_is_no_longer_good_gets_one_answer(
    signed_in, owner, client, db, mailed, how
):
    """After an hour; after a newer link was asked for; after the password
    was changed another way; and one that never existed. The same 404,
    which says nothing of which, and the password is not changed.
    """
    token = _link(db, _fresh(client))
    if how == "expired":
        db.scalars(select(PasswordReset)).one().expires_at = datetime.now(UTC)
        db.flush()
    elif how == "asked again":
        assert _link(db, _fresh(client)) != token
    elif how == "changed":
        changed = signed_in.post(
            "/api/v1/account/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
        assert changed.status_code == 204, changed.text
    else:
        token = "never-a-real-link-secret"
    before = db.scalar(select(User.password_hash).where(User.id == owner[0].id))

    response = _fresh(client).post(
        CONFIRM, json={"token": token, "new_password": "another long password"}
    )

    assert response.status_code == 404
    assert response.json()["error"]["message"] == (
        "This link is not valid. It may have expired or been used already."
    )
    db.expire_all()
    assert db.scalar(select(User.password_hash).where(User.id == owner[0].id)) == before


def test_a_password_that_is_refused_does_not_spend_the_link(client, owner, db, mailed):
    """Too short: said so, and the same link still works with a good one."""
    token = _link(db, client)

    weak = client.post(CONFIRM, json={"token": token, "new_password": "short"})
    good = client.post(CONFIRM, json={"token": token, "new_password": NEW_PASSWORD})

    assert weak.status_code == 422 and weak.json()["error"]["code"] == "weak_password"
    assert good.status_code == 204


def test_asks_are_counted_and_then_refused(client, owner, db, mailed, settings):
    """Under sign-in's guard: after the allowance, further asks from the
    same place are refused, so a mailbox cannot be filled and the form
    cannot be tried at speed.
    """
    answers = [
        _ask(client, f"person{n}@example.com").status_code
        for n in range(settings.sign_in_max_failures + 1)
    ]

    assert answers == [202] * settings.sign_in_max_failures + [429]
    assert _emails(db) == []


def test_wrong_links_are_counted_and_then_refused(client, owner, db, mailed, settings):
    """A link is far too long to guess; trying at speed is stopped anyway,
    and then even the real link is refused from there for a while.
    """
    token = _link(db, _fresh(client))
    other = _fresh(client)
    for _ in range(settings.sign_in_max_failures - 1):
        other.post(CONFIRM, json={"token": "wrong", "new_password": NEW_PASSWORD})

    blocked = other.post(CONFIRM, json={"token": token, "new_password": NEW_PASSWORD})

    assert blocked.status_code == 429
    assert db.scalars(select(PasswordReset)).one().used_at is None


@pytest.mark.parametrize("route", ["ask", "confirm"])
def test_a_reset_is_refused_when_attempts_cannot_be_counted(
    client, owner, db, mailed, limiter, route
):
    """Fail closed: if the counter is unreachable, nothing is accepted."""
    from task_factory.server.ratelimit import LimiterUnavailable

    token = _link(db, _fresh(client))

    def down(key: str):
        raise LimiterUnavailable("connection refused")

    limiter.blocked = down
    limiter.record_failure = down

    response = (
        _ask(client)
        if route == "ask"
        else client.post(CONFIRM, json={"token": token, "new_password": NEW_PASSWORD})
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "unavailable"
    assert len(_emails(db)) == 1


def test_someone_who_cannot_sign_in_cannot_reset_either(client, owner, db, mailed):
    """A deactivated account gets the same answer as any address, no link,
    and a link made before it was deactivated no longer works.
    """
    token = _link(db, _fresh(client))
    owner[0].is_active = False
    db.flush()

    asked = _ask(_fresh(client))
    used = client.post(CONFIRM, json={"token": token, "new_password": NEW_PASSWORD})

    assert asked.status_code == 202 and len(_emails(db)) == 1
    assert used.status_code == 404


def test_without_mail_the_reset_form_says_so_whoever_asks(client, owner, db):
    """Before anything is looked up, so it tells nothing about accounts."""
    known, unknown = _ask(client), _ask(client, "nobody@example.com")

    assert known.status_code == unknown.status_code == 503
    # The same words; only the request's own reference differs.
    assert known.json()["error"]["message"] == unknown.json()["error"]["message"]
    assert known.json()["error"]["code"] == "mail_not_configured"
    assert "Whoever runs it can reset yours" in known.json()["error"]["message"]
    assert db.scalars(select(PasswordReset)).all() == [] and _emails(db) == []


def test_no_answer_and_no_route_carries_a_reset_secret(
    signed_in, owner, client, db, mailed
):
    """The secret leaves only in the mail. No response holds it, and no
    route takes it in an address.
    """
    asked = _ask(_fresh(client))
    token = _secret(_emails(db)[-1])

    assert token not in asked.text
    paths = signed_in.app.openapi()["paths"]
    assert CONFIRM in paths and not any("{token}" in path for path in paths)
    for path in ("/api/v1/me", "/api/v1/mail", f"{_ws(owner)}/invitations"):
        assert token not in signed_in.get(path).text


# --- notifications by email --------------------------------------------------------


def test_by_email_is_off_until_switched_on_and_is_kept_for_each_kind(
    signed_in, owner, db, mailed
):
    """NTF-03. Each kind has its own two switches."""
    before = signed_in.get(PREFERENCES).json()
    saved = signed_in.put(
        PREFERENCES,
        json={
            "preferences": [
                {"kind": "run_ended", "in_app": True, "email": True},
                {"kind": "member_joined", "in_app": False, "email": False},
            ]
        },
    )

    after = {p["kind"]: (p["in_app"], p["email"]) for p in saved.json()["preferences"]}
    assert before["email_available"] is True
    assert all(p["email"] is False for p in before["preferences"])
    assert saved.status_code == 200, saved.text
    assert after["run_ended"] == (True, True)
    assert after["member_joined"] == (False, False)
    assert after["evaluation_ended"] == (True, False)


def test_a_notification_is_mailed_to_someone_who_chose_it(
    signed_in, owner, client, db, mailed
):
    """End to end through the API: the owner chose email for "a member
    joins"; someone joins; one message is queued for the owner.
    """
    signed_in.put(
        PREFERENCES,
        json={
            "preferences": [{"kind": "member_joined", "in_app": True, "email": True}]
        },
    )
    token = _invite(signed_in, owner).json()["token"]

    _accept(_fresh(client), token, name="Nadia", password=PASSWORD)

    notes = [e for e in _emails(db) if e.kind == "notification"]
    assert [(e.to_address, e.subject) for e in notes] == [
        ("ada@example.com", "Nadia joined the workspace")
    ]
    assert notes[0].link_path == "/settings/members"
    assert f"Change what you are emailed: {mail.ORIGIN}/notifications" in notes[0].body


def test_without_mail_by_email_cannot_be_switched_on(signed_in, owner, db):
    """A choice that could never take effect is refused, not stored. The
    other switch still saves.
    """
    refused = signed_in.put(
        PREFERENCES,
        json={"preferences": [{"kind": "run_ended", "in_app": True, "email": True}]},
    )
    saved = signed_in.put(
        PREFERENCES,
        json={"preferences": [{"kind": "run_ended", "in_app": False, "email": False}]},
    )

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "mail_not_configured"
    assert saved.status_code == 200
    assert saved.json()["email_available"] is False


# --- whether mail is set up --------------------------------------------------------


def test_anyone_signed_in_is_told_whether_mail_is_sent_and_never_how(
    signed_in, owner, client, db, settings
):
    """Not set up; set up; and set up without a key to hold a link with.
    The answer has no field for a host, a port or a password.
    """
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    viewer = sign_in_as(_fresh(client), "vera@example.com")

    off = viewer.get("/api/v1/mail").json()
    object.__setattr__(settings, "mail_configured", True)
    object.__setattr__(settings, "mail_from", "no-reply@example.com")
    on = viewer.get("/api/v1/mail").json()
    object.__setattr__(settings, "keyring", Keyring())
    no_key = viewer.get("/api/v1/mail").json()

    assert off == {"configured": False, "sender": None, "links": False}
    assert on == {"configured": True, "sender": "no-reply@example.com", "links": True}
    assert no_key == {
        "configured": True,
        "sender": "no-reply@example.com",
        "links": False,
    }
    assert _fresh(client).get("/api/v1/mail").status_code == 401


def test_the_api_reads_whether_mail_is_set_up_and_refuses_half_of_it():
    """The API is given no password; it only needs to know. Half a
    configuration stops it at start-up.
    """
    from task_factory.server.settings import SettingsError

    env = {"DATABASE_URL": "x", "REDIS_URL": "y", "APP_ORIGIN": "https://a.example"}
    mail_env = {"SMTP_HOST": "smtp.example.com", "MAIL_FROM": "no-reply@example.com"}

    assert Settings.from_env(env).mail_configured is False
    assert Settings.from_env({**env, **mail_env}).mail_from == "no-reply@example.com"
    with pytest.raises(SettingsError, match="go together"):
        Settings.from_env({**env, "SMTP_HOST": "smtp.example.com"})


# --- the operator's test message ---------------------------------------------------


def _queued_test(session_factory) -> uuid.UUID:
    from task_factory.server import admin

    with session_factory() as db:
        email_id = admin.queue_test_email(db, "ops@example.com")
        db.commit()
    return email_id


def test_a_test_message_is_queued_like_any_other_and_holds_no_secret(
    session_factory, db
):
    """Sent by a worker, on purpose: it is the worker's settings that are
    being checked.
    """
    email_id = _queued_test(session_factory)

    email = db.get(Email, email_id)
    assert (email.kind, email.to_address, email.status) == (
        "test",
        "ops@example.com",
        "queued",
    )
    assert email.secret is None and email.link_path is None
    assert mail.ORIGIN in email.body


def test_the_command_says_how_the_test_message_went(session_factory, db):
    """Sent: says so. Failed: says why. Never picked up: says that a worker
    may not be running.
    """
    from task_factory.server import admin

    sent, failed, ignored = (_queued_test(session_factory) for _ in range(3))
    db.get(Email, sent).status = "sent"
    row = db.get(Email, failed)
    row.status, row.error = "failed", "The mail server refused: bad sender"
    db.commit()

    assert admin.wait_for_test_email(session_factory, sent, 1, 0) == (
        "Sent a test message to ops@example.com."
    )
    with pytest.raises(admin.AdminError, match="bad sender"):
        admin.wait_for_test_email(session_factory, failed, 1, 0)
    with pytest.raises(admin.AdminError, match="Is a worker running"):
        admin.wait_for_test_email(session_factory, ignored, 0, 0)


def test_a_test_message_to_something_that_is_not_an_address_is_refused(db):
    """Before anything is stored."""
    from task_factory.server import admin

    for bad in ("not an address", "a@example.com\nBcc: b@example.com", ""):
        with pytest.raises(admin.AdminError):
            admin.queue_test_email(db, bad)
    assert _emails(db) == []
