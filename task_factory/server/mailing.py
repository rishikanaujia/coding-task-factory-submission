"""Queuing mail from the API (docs/PLATFORM_SLICES.md, P15).

The API stores a message and sends a job by name; a worker sends the mail.
A message that carries a link's secret is stored with the secret encrypted
here and decrypted only there, the same rule as every other stored secret.

Fail closed: if mail is not set up, or a secret cannot be encrypted because
the server has no key, nothing is queued and the caller is told, so the
product can say so instead of pretending to send.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session as DbSession

from task_factory.dal import mail
from task_factory.dal.models import Email
from task_factory.server.settings import Settings
from task_factory.utils.crypto import email_context


def can_send(settings: Settings) -> bool:
    """Whether a plain message can be sent: mail is set up."""
    return settings.mail_configured


def can_send_links(settings: Settings) -> bool:
    """Whether a message that carries a link's secret can be sent: mail is
    set up and the server has a key to hold the secret with while it waits.
    """
    return settings.mail_configured and settings.keyring.configured


def queue_link(
    db: DbSession,
    settings: Settings,
    kind: str,
    to: str,
    subject: str,
    body: str,
    link_path: str,
    secret: str,
    invitation_id: uuid.UUID | None = None,
) -> Email | None:
    """Queue a message whose link holds `secret`, or return None if that
    cannot be done here. `link_path` has `mail.SECRET` where the secret
    goes. Does not commit; the caller sends the job after it has.
    """
    if not can_send_links(settings):
        return None
    # The id is chosen first: the ciphertext is tied to it.
    email_id = uuid.uuid4()
    return mail.queue(
        db,
        kind,
        to,
        subject,
        body,
        link_path=link_path,
        secret=settings.keyring.encrypt(secret, email_context(email_id)),
        email_id=email_id,
        invitation_id=invitation_id,
    )
