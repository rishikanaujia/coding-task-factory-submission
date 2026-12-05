"""Tests for the job that sends a message, and for what queues one. No mail
server is used: sending is a scripted function.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import mail, notifications
from task_factory.dal.models import (
    Email,
    Membership,
    NotificationPreference,
    Role,
    User,
    Workspace,
)
from task_factory.utils.crypto import Keyring, email_context, generate_key
from task_factory.utils.mail import MailError, MailSettings
from task_factory.workers.mail import MailDeps, send_email

KEYRING = Keyring.from_text(f"1:{generate_key()}")
SETTINGS = MailSettings("smtp.example.com", 587, "starttls", "no-reply@example.com")
ORIGIN = "https://app.example.com"
SECRET = "link-secret-made-up-for-these-tests"


class _Sender:
    """The mail server, scripted: sends, or raises what it is given."""

    def __init__(self, *failures) -> None:
        self.failures = list(failures)
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, settings, to, subject, text) -> None:
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        self.sent.append((to, subject, text))


def _deps(sender, **changes) -> MailDeps:
    values = {
        "settings": SETTINGS,
        "origin": ORIGIN,
        "keyring": KEYRING,
        "send": sender,
    }
    return MailDeps(**{**values, **changes})


def _with_link(db: DbSession) -> Email:
    """A message that carries a link's secret, as the API stores one."""
    email_id = uuid.uuid4()
    email = mail.queue(
        db,
        mail.INVITATION,
        "nadia@example.com",
        "You are invited",
        f"Accept the invitation: {mail.LINK}\nSee {mail.ORIGIN}/notifications\n",
        link_path=f"/invite#{mail.SECRET}",
        secret=KEYRING.encrypt(SECRET, email_context(email_id)),
        email_id=email_id,
    )
    db.commit()
    return email


def _plain(db: DbSession) -> Email:
    email = mail.queue(
        db,
        mail.NOTIFICATION,
        "ada@example.com",
        "Run finished",
        f"Open: {mail.LINK}\n",
        link_path="/runs/1",
    )
    db.commit()
    return email


def _reload(db: DbSession, email: Email) -> Email:
    db.expire_all()
    return db.get(Email, email.id)


# --- sending -----------------------------------------------------------------------


def test_a_message_is_sent_with_its_link_and_the_secret_is_then_gone(
    session_factory, db
):
    """The secret is decrypted for this one sending and put in the link,
    after the `#`. Once the message has gone, the record holds no secret.
    """
    email = _with_link(db)
    sender = _Sender()

    state = send_email(session_factory, email.id, _deps(sender))

    assert state == "sent"
    assert sender.sent == [
        (
            "nadia@example.com",
            "You are invited",
            f"Accept the invitation: {ORIGIN}/invite#{SECRET}\n"
            f"See {ORIGIN}/notifications\n",
        )
    ]
    email = _reload(db, email)
    assert (email.status, email.attempts, email.error) == ("sent", 1, None)
    assert email.secret is None and email.key_version is None
    assert email.sent_at is not None
    # The stored text never held the secret.
    assert SECRET not in email.body and SECRET not in (email.link_path or "")


def test_a_message_waiting_holds_its_secret_only_encrypted(db):
    """Nothing in the record can be read as the secret."""
    email = _with_link(db)

    row = _reload(db, email)
    stored = f"{row.body} {row.link_path} {row.subject} {bytes(row.secret)!r}"
    assert SECRET not in stored
    assert KEYRING.decrypt(
        bytes(row.secret), row.key_version, email_context(row.id)
    ) == (SECRET)


def test_a_job_received_twice_sends_once(session_factory, db):
    """The message is claimed with one conditional update."""
    email = _plain(db)
    sender = _Sender()

    first = send_email(session_factory, email.id, _deps(sender))
    second = send_email(session_factory, email.id, _deps(sender))

    assert (first, second) == ("sent", None)
    assert len(sender.sent) == 1
    assert sender.sent[0][2] == f"Open: {ORIGIN}/runs/1\n"


def test_a_try_that_fails_waits_and_is_tried_again_until_it_is_given_up_on(
    session_factory, db
):
    """Five tries over about an hour, each recorded with the reason. Then
    failed, with the secret removed.
    """
    email = _with_link(db)
    refused = MailError("The mail server refused: mailbox full")
    sender = _Sender(*[refused] * mail.MAX_TRIES)

    states, waits = [], []
    for _ in range(mail.MAX_TRIES):
        before = datetime.now(UTC)
        states.append(send_email(session_factory, email.id, _deps(sender)))
        row = _reload(db, email)
        waits.append(round((row.next_try_at - before).total_seconds() / 60))
        # Its time has come.
        row.next_try_at = datetime.now(UTC)
        db.commit()

    row = _reload(db, email)
    assert states == ["queued"] * 4 + ["failed"]
    assert waits[:4] == [1, 5, 15, 40]
    assert (row.status, row.attempts) == ("failed", 5)
    assert row.error == "The mail server refused: mailbox full"
    assert row.secret is None
    assert sender.sent == []
    # Given up on: another job does nothing.
    assert send_email(session_factory, email.id, _deps(sender)) is None


def test_a_message_that_failed_once_is_sent_on_a_later_try(session_factory, db):
    """A mail server that was down for a minute does not lose a message."""
    email = _with_link(db)
    sender = _Sender(MailError("could not be reached"), None)

    assert send_email(session_factory, email.id, _deps(sender)) == "queued"
    assert send_email(session_factory, email.id, _deps(sender)) == "sent"

    row = _reload(db, email)
    assert (row.status, row.attempts, row.error) == ("sent", 2, None)
    assert SECRET in sender.sent[0][2]


@pytest.mark.parametrize("problem", ["no mail", "wrong key", "no secret"])
def test_a_message_that_can_never_be_sent_is_given_up_on_at_once(
    session_factory, db, problem
):
    """Mail is not set up; the secret cannot be read by this server's keys;
    the secret is no longer stored. Each says why, and nothing is sent.
    """
    email = _with_link(db)
    sender = _Sender()
    deps = _deps(sender)
    if problem == "no mail":
        deps = _deps(sender, settings=None)
    elif problem == "wrong key":
        deps = _deps(sender, keyring=Keyring.from_text(f"1:{generate_key()}"))
    else:
        email.secret = None
        db.commit()

    assert send_email(session_factory, email.id, deps) == "failed"

    row = _reload(db, email)
    assert (row.status, row.attempts, row.secret) == ("failed", 1, None)
    assert sender.sent == []
    assert row.error in (
        "Mail is not set up on this server.",
        "The message's link can no longer be read by this server.",
        "The message's link was no longer stored.",
    )


def test_an_unexpected_failure_is_recorded_without_its_text_and_tried_again(
    session_factory, db, caplog
):
    """Its text may hold anything. The message is not left claimed."""
    email = _with_link(db)
    sender = _Sender(RuntimeError(f"socket died while sending {SECRET}"))

    with caplog.at_level(logging.INFO):
        state = send_email(session_factory, email.id, _deps(sender))

    row = _reload(db, email)
    assert state == "queued"
    assert row.error == "It could not be sent, unexpectedly."
    assert SECRET not in (row.error or "")


def test_no_log_line_holds_the_link_or_the_text(session_factory, db, caplog):
    """Sent or refused, the log names the message and its kind."""
    sent, refused = _with_link(db), _with_link(db)

    with caplog.at_level(logging.DEBUG):
        send_email(session_factory, sent.id, _deps(_Sender()))
        send_email(
            session_factory, refused.id, _deps(_Sender(MailError("mailbox full")))
        )

    assert "was sent" in caplog.text and "mailbox full" in caplog.text
    assert SECRET not in caplog.text
    assert "Accept the invitation" not in caplog.text


# --- what the scheduler does -------------------------------------------------------


def test_the_scheduler_finds_what_is_due_and_puts_back_what_lost_its_worker(db):
    """Queued and due: yes. Queued for later: no. Claimed long ago by a
    worker that died: put back and due. Sent: no.
    """
    now = datetime.now(UTC)
    due, later, stuck, done = (_plain(db) for _ in range(4))
    later.next_try_at = now + timedelta(minutes=10)
    stuck.status, stuck.next_try_at = "sending", now - timedelta(minutes=30)
    done.status = "sent"
    db.commit()

    found = mail.due(db)

    assert set(found) == {due.id, stuck.id}
    assert _reload(db, stuck).status == "queued"


def test_old_messages_are_removed_and_waiting_ones_are_not(db):
    """Thirty days after it ended. One still waiting stays, however old."""
    long_ago = datetime.now(UTC) - timedelta(days=40)
    old_sent, old_failed, old_waiting, recent = (_plain(db) for _ in range(4))
    old_sent.status, old_sent.sent_at, old_sent.created_at = "sent", long_ago, long_ago
    old_failed.status, old_failed.created_at = "failed", long_ago
    old_waiting.created_at = long_ago
    recent.status, recent.sent_at = "sent", datetime.now(UTC)
    db.commit()

    assert mail.delete_old(db) == 2

    assert {e.id for e in db.scalars(select(Email))} == {old_waiting.id, recent.id}


# --- a notification by email -------------------------------------------------------


@pytest.fixture
def people(db: DbSession):
    """A workspace with three members."""
    workspace = Workspace(name="Acme", slug="acme")
    db.add(workspace)
    db.flush()
    users = []
    for name in ("ada", "edith", "vera"):
        user = User(email=f"{name}@example.com", name=name.title(), password_hash="x")
        db.add(user)
        db.flush()
        db.add(Membership(user_id=user.id, workspace_id=workspace.id, role=Role.EDITOR))
        users.append(user)
    db.commit()
    return workspace, users


def _prefer(db: DbSession, user: User, kind: str, in_app: bool, email: bool) -> None:
    db.add(
        NotificationPreference(user_id=user.id, kind=kind, in_app=in_app, email=email)
    )
    db.commit()


def _tell(db: DbSession, workspace, users, subject: str = "run-1") -> int:
    told = notifications.notify(
        db,
        workspace.id,
        [u.id for u in users],
        notifications.RUN_ENDED,
        subject,
        "Run finished: 2 of 3 tasks accepted",
        "shop. The tasks are on the run's page.",
        "/runs/abc",
    )
    db.commit()
    return told


def test_a_notification_is_mailed_only_to_someone_who_chose_email_for_that_kind(
    session_factory, db, people
):
    """NTF-03. Ada chose email for runs; Edith chose it for another kind;
    Vera chose nothing. All three are told in the application; one mail is
    queued, with the notification's own words and its link.
    """
    workspace, (ada, edith, vera) = people
    _prefer(db, ada, notifications.RUN_ENDED, True, True)
    _prefer(db, edith, notifications.MEMBER_JOINED, True, True)

    told = _tell(db, workspace, [ada, edith, vera])

    (email,) = db.scalars(select(Email)).all()
    assert told == 3
    assert (email.kind, email.to_address) == ("notification", "ada@example.com")
    assert email.subject == "Run finished: 2 of 3 tasks accepted"
    assert email.secret is None
    sender = _Sender()
    send_email(session_factory, email.id, _deps(sender))
    assert sender.sent[0][2] == (
        "Run finished: 2 of 3 tasks accepted\n\n"
        "shop. The tasks are on the run's page.\n\n"
        f"Open it: {ORIGIN}/runs/abc\n\n"
        "You are sent this because you chose email for this kind of "
        "notification in Acme. Change what you are emailed: "
        f"{ORIGIN}/notifications\n"
    )


def test_a_notification_already_written_is_not_mailed_a_second_time(db, people):
    """Told once, mailed once: the same event again writes nothing."""
    workspace, (ada, _, _) = people
    _prefer(db, ada, notifications.RUN_ENDED, True, True)

    _tell(db, workspace, [ada])
    _tell(db, workspace, [ada])

    assert len(db.scalars(select(Email)).all()) == 1


def test_someone_who_switched_a_kind_off_in_the_application_is_not_mailed(db, people):
    """Email follows the notification: with none written, none is mailed."""
    workspace, (ada, _, _) = people
    _prefer(db, ada, notifications.RUN_ENDED, False, True)

    assert _tell(db, workspace, [ada]) == 0
    assert db.scalars(select(Email)).all() == []


def test_a_subject_is_always_one_line(db):
    """Whatever a title was built from: a subject is a header."""
    email = mail.queue(
        db, mail.NOTIFICATION, "a@example.com", "Run\nfinished\r\n x", "t"
    )

    assert email.subject == "Run finished x"
