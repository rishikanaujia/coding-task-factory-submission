"""Sending a message (docs/PLATFORM_SLICES.md, P15).

One job sends one message. It claims the message with one conditional
update, so that a job received twice sends once; puts the application's
address and the link into its text; and hands it to the mail server.

- A link's secret is decrypted here, for this one sending, and nowhere
  else. It is never logged, and it is removed from the record when the
  message has gone or been given up on.
- A try that fails is recorded with the mail server's reason, which holds
  no password, and the message waits for its next try. After the last one
  it is given up on.
- A message that can never be sent (mail is not set up, its secret cannot
  be read, its address is not one) is given up on at once, saying why.

Never raises for a message that cannot be sent: that is its result.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import mail
from task_factory.dal.models import Email
from task_factory.utils.crypto import CryptoError, Keyring, email_context
from task_factory.utils.mail import MailError, MailSettings
from task_factory.utils.mail import send as smtp_send

logger = logging.getLogger(__name__)

# Hand a message to the mail server: (settings, to, subject, text).
Send = Callable[[MailSettings, str, str, str], None]


@dataclass(frozen=True)
class MailDeps:
    """What sending needs from outside this module."""

    settings: MailSettings | None
    # The application's own address, without a slash at its end.
    origin: str
    keyring: Keyring = Keyring()
    send: Send = smtp_send


class _Unsendable(Exception):
    """The message can never be sent. The text says why, safely."""


def _text(email: Email, deps: MailDeps) -> str:
    """The message's text with the application's address and its link put
    in. Raises `_Unsendable` if the link's secret cannot be read.
    """
    link = ""
    if email.link_path is not None:
        path = email.link_path
        if mail.SECRET in path:
            if email.secret is None or email.key_version is None:
                raise _Unsendable("The message's link was no longer stored.")
            try:
                secret = deps.keyring.decrypt(
                    bytes(email.secret), email.key_version, email_context(email.id)
                )
            except CryptoError as exc:
                # The reason names a key version or says the value was
                # changed; it holds nothing secret.
                logger.warning("email %s: its link cannot be read: %s", email.id, exc)
                raise _Unsendable(
                    "The message's link can no longer be read by this server."
                ) from None
            path = path.replace(mail.SECRET, secret)
        link = f"{deps.origin}{path}"
    return email.body.replace(mail.LINK, link).replace(mail.ORIGIN, deps.origin)


def send_email(
    factory: sessionmaker[DbSession], email_id: uuid.UUID, deps: MailDeps
) -> str | None:
    """Send one queued message. Returns how it stands afterwards, or None
    if it was not there to send.
    """
    with factory() as db:
        if not mail.claim(db, email_id):
            logger.info("email %s is not queued; nothing to do", email_id)
            return None
        email = db.get(Email, email_id)
        kind, to, subject = email.kind, email.to_address, email.subject
        try:
            if deps.settings is None:
                raise _Unsendable("Mail is not set up on this server.")
            text = _text(email, deps)
        except _Unsendable as exc:
            logger.info("email %s (%s) cannot be sent: %s", email_id, kind, exc)
            return mail.mark_failed(db, email_id, str(exc), final=True)

    # Outside any transaction: the mail server may take its time.
    try:
        deps.send(deps.settings, to, subject, text)
    except MailError as exc:
        with factory() as db:
            state = mail.mark_failed(db, email_id, str(exc))
        # The kind and the reason. Never the text, which may hold a link.
        logger.info("email %s (%s) was not sent (%s): %s", email_id, kind, state, exc)
        return state
    except Exception:
        # A bug must not leave the message claimed for ever. Its text may
        # hold anything, so it is logged without it and replaced.
        logger.exception("email %s (%s) failed unexpectedly", email_id, kind)
        with factory() as db:
            return mail.mark_failed(db, email_id, "It could not be sent, unexpectedly.")
    with factory() as db:
        mail.mark_sent(db, email_id)
    logger.info("email %s (%s) was sent", email_id, kind)
    return mail.SENT
