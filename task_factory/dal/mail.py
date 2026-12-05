"""Messages to send: the one place they are stored and moved along
(docs/PLATFORM_SLICES.md, P15).

The API, and whatever writes a notification, calls `queue` inside the
transaction that makes the thing the message is about: both are stored or
neither. A worker then claims the message, sends it, and records how that
went (`workers/mail.py`).

A message's text is plain and built by code. A link's secret is not part of
the text: it is handed to `queue` already encrypted (the API encrypts, only
a worker decrypts), and removed from the record when the message has gone or
been given up on.

The markers `[[origin]]` and `[[link]]` in a text are replaced by the worker
with the application's own address and the message's link, so nothing here
needs to know where the application is served.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Email

INVITATION, PASSWORD_RESET, NOTIFICATION, TEST = (
    "invitation",
    "password_reset",
    "notification",
    "test",
)
QUEUED, SENDING, SENT, FAILED = "queued", "sending", "sent", "failed"

ORIGIN, LINK, SECRET = "[[origin]]", "[[link]]", "[[secret]]"

# How long to wait before each further try: about an hour in all, then the
# message is given up on. A mail server that is down for a few minutes
# should not lose a message; one that refuses for an hour will not accept.
RETRY_AFTER = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=40),
)
MAX_TRIES = len(RETRY_AFTER) + 1
# A message claimed and not finished after this long lost its worker.
STUCK_AFTER = timedelta(minutes=10)
# How long a message that has ended is kept, without its secret.
KEEP_DAYS = 30
# The most of the mail server's reason that is kept.
ERROR_CHARS = 500


def queue(
    db: DbSession,
    kind: str,
    to: str,
    subject: str,
    body: str,
    *,
    link_path: str | None = None,
    secret: tuple[bytes, int] | None = None,
    email_id: uuid.UUID | None = None,
    invitation_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> Email:
    """Store a message to be sent. Does not commit and does not send.

    `secret` is the link's secret already encrypted, as (ciphertext, key
    version), tied to `email_id`: the caller chooses the id first, because
    the ciphertext is bound to it.
    """
    now = now or datetime.now(UTC)
    email = Email(
        id=email_id or uuid.uuid4(),
        kind=kind,
        to_address=to,
        # One line, whatever it was built from: a subject is a header.
        subject=" ".join(subject.split())[:300],
        body=body,
        link_path=link_path,
        secret=secret[0] if secret else None,
        key_version=secret[1] if secret else None,
        status=QUEUED,
        created_at=now,
        next_try_at=now,
        invitation_id=invitation_id,
    )
    db.add(email)
    db.flush()
    return email


def claim(db: DbSession, email_id: uuid.UUID, now: datetime | None = None) -> bool:
    """Take a queued message to send it, or report that it is not there to
    take. One conditional update, so that if two workers receive the same
    job only one sends. Commits.
    """
    now = now or datetime.now(UTC)
    result = db.execute(
        update(Email)
        .where(Email.id == email_id, Email.status == QUEUED)
        .values(status=SENDING, attempts=Email.attempts + 1, next_try_at=now)
    )
    db.commit()
    return result.rowcount == 1


def mark_sent(db: DbSession, email_id: uuid.UUID, now: datetime | None = None) -> None:
    """The message has gone. Its secret is removed. Commits."""
    db.execute(
        update(Email)
        .where(Email.id == email_id, Email.status == SENDING)
        .values(
            status=SENT,
            sent_at=now or datetime.now(UTC),
            error=None,
            secret=None,
            key_version=None,
        )
    )
    db.commit()


def mark_failed(
    db: DbSession,
    email_id: uuid.UUID,
    reason: str,
    final: bool = False,
    now: datetime | None = None,
) -> str:
    """A try failed. The message waits for its next try, or, after the last
    one or when trying again cannot help (`final`), is given up on and its
    secret removed. Returns how it stands now. Commits.
    """
    now = now or datetime.now(UTC)
    attempts = db.scalar(select(Email.attempts).where(Email.id == email_id)) or 0
    given_up = final or attempts >= MAX_TRIES
    values: dict = {"error": reason[:ERROR_CHARS]}
    if given_up:
        values.update(status=FAILED, secret=None, key_version=None)
    else:
        values.update(status=QUEUED, next_try_at=now + RETRY_AFTER[attempts - 1])
    db.execute(
        update(Email)
        .where(Email.id == email_id, Email.status == SENDING)
        .values(**values)
    )
    db.commit()
    return FAILED if given_up else QUEUED


def cancel_for_invitation(db: DbSession, invitation_id: uuid.UUID) -> int:
    """Give up on the mail of an invitation that has ended before the mail
    went: its link would no longer work. Returns how many. Does not commit.

    Found in the running product: an invitation was revoked while its mail
    was waiting for another try, and the mail went on being tried.
    """
    result = db.execute(
        update(Email)
        .where(Email.invitation_id == invitation_id, Email.status == QUEUED)
        .values(
            status=FAILED,
            error="The invitation ended before its mail was sent.",
            secret=None,
            key_version=None,
        )
        .returning(Email.id)
    )
    return len(result.all())


def due(db: DbSession, now: datetime | None = None) -> list[uuid.UUID]:
    """The messages to send now: queued ones whose time has come. A message
    whose worker died while sending is put back first. Commits.
    """
    now = now or datetime.now(UTC)
    db.execute(
        update(Email)
        .where(Email.status == SENDING, Email.next_try_at <= now - STUCK_AFTER)
        .values(status=QUEUED, next_try_at=now)
    )
    db.commit()
    return list(
        db.scalars(
            select(Email.id)
            .where(Email.status == QUEUED, Email.next_try_at <= now)
            .order_by(Email.next_try_at)
            .limit(200)
        )
    )


def delete_old(db: DbSession, now: datetime | None = None) -> int:
    """Remove messages that ended more than `KEEP_DAYS` ago. Commits."""
    before = (now or datetime.now(UTC)) - timedelta(days=KEEP_DAYS)
    result = db.execute(
        delete(Email)
        .where(
            Email.status.in_((SENT, FAILED)),
            or_(Email.sent_at < before, Email.created_at < before),
        )
        .returning(Email.id)
    )
    db.commit()
    return len(result.all())
