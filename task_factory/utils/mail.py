"""Sending mail over SMTP (docs/PLATFORM_SLICES.md, P15).

SMTP is what every mail service and every company's own server accepts, so
changing provider is a change of settings. The standard library speaks it;
there is no dependency.

- **Encrypted in transit unless told otherwise.** `SMTP_SECURITY` is
  `starttls` (the default) or `tls`. `none` is for a mail catcher on the same
  machine and has to be chosen in so many words. A server that does not
  offer encryption is refused, never fallen back to.
- **Plain text.** No HTML, no images, no tracking.
- **A header is one line.** An address or a subject holding a line break is
  refused before anything is sent, so nothing a person typed can add a
  header or a recipient.
- **The password is never in an error.** Whatever the server says is passed
  on with the password taken out.

Half a configuration is an error, not "no mail": whoever runs the server
must not believe mail is being sent when it is not.
"""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

STARTTLS, TLS, NONE = "starttls", "tls", "none"
SECURITIES = (STARTTLS, TLS, NONE)
# The usual port for each: submission, submission over TLS, and plain.
_PORTS = {STARTTLS: 587, TLS: 465, NONE: 25}

# Longest one conversation with the mail server may take. Sending one short
# message takes a second or two; a server that does not answer must not
# hold a worker.
TIMEOUT_S = 30
REMOVED = "[removed]"


class MailError(Exception):
    """A message could not be sent. The text is safe to store and show."""


class MailSettingsInvalid(ValueError):
    """The mail settings cannot be used. The text names what is wrong."""


@dataclass(frozen=True)
class MailSettings:
    """Where mail is sent through, and who it comes from."""

    host: str
    port: int
    security: str
    sender: str
    username: str = ""
    password: str = field(default="", repr=False)


def from_env(env: Mapping[str, str]) -> MailSettings | None:
    """The mail settings, or None if mail is not set up: neither `SMTP_HOST`
    nor `MAIL_FROM` is given. Raises `MailSettingsInvalid` for half a
    configuration or a value that cannot be used.
    """

    def text(name: str) -> str:
        return (env.get(name) or "").strip()

    host, sender = text("SMTP_HOST"), text("MAIL_FROM")
    if not host and not sender:
        return None
    if not host or not sender:
        raise MailSettingsInvalid(
            "SMTP_HOST and MAIL_FROM go together: set both to send mail, or neither"
        )
    security = text("SMTP_SECURITY").lower() or STARTTLS
    if security not in SECURITIES:
        raise MailSettingsInvalid(
            f"SMTP_SECURITY must be one of {', '.join(SECURITIES)}, not {security!r}"
        )
    try:
        port = int(text("SMTP_PORT") or _PORTS[security])
    except ValueError:
        raise MailSettingsInvalid("SMTP_PORT must be a number") from None
    if not 0 < port < 65536:
        raise MailSettingsInvalid("SMTP_PORT must be between 1 and 65535")
    username, password = text("SMTP_USERNAME"), env.get("SMTP_PASSWORD") or ""
    if bool(username) != bool(password):
        raise MailSettingsInvalid(
            "SMTP_USERNAME and SMTP_PASSWORD go together: set both, or neither"
        )
    if username and security == NONE:
        # A password must not cross the network in the clear.
        raise MailSettingsInvalid(
            "SMTP_SECURITY=none sends no password: remove SMTP_USERNAME and "
            "SMTP_PASSWORD, or use starttls or tls"
        )
    try:
        address(sender)
    except MailError as exc:
        raise MailSettingsInvalid(f"MAIL_FROM: {exc}") from None
    return MailSettings(host, port, security, sender, username, password)


def is_configured(env: Mapping[str, str]) -> tuple[bool, str | None]:
    """(whether mail is set up, the address it comes from), for a process
    that only needs to say so and is not given the password. Raises
    `MailSettingsInvalid` as `from_env` does for the two it reads.
    """
    host = (env.get("SMTP_HOST") or "").strip()
    sender = (env.get("MAIL_FROM") or "").strip()
    if not host and not sender:
        return False, None
    if not host or not sender:
        raise MailSettingsInvalid(
            "SMTP_HOST and MAIL_FROM go together: set both to send mail, or neither"
        )
    return True, sender


def one_line(text: str, what: str) -> str:
    """`text`, if it can be a header: one line, nothing that is not
    printable. Raises `MailError` otherwise.
    """
    if not text or any(ch in text for ch in "\r\n") or not text.isprintable():
        raise MailError(f"The {what} is not a single line of text.")
    return text


def address(text: str) -> str:
    """`text`, if it is one address and nothing else. Raises `MailError`."""
    one_line(text, "address")
    name, found = parseaddr(text)
    if not found or "@" not in found or "," in text or ";" in text:
        raise MailError("The address is not one email address.")
    return text


def scrub(text: str, settings: MailSettings) -> str:
    """`text` with the mail server's password taken out."""
    return text.replace(settings.password, REMOVED) if settings.password else text


def send(
    settings: MailSettings,
    to: str,
    subject: str,
    text: str,
    timeout_s: int = TIMEOUT_S,
) -> None:
    """Send one plain-text message. Raises `MailError`, with the server's
    reason and without the password, if it cannot be sent.
    """
    message = EmailMessage()
    message["From"] = address(settings.sender)
    message["To"] = address(to)
    message["Subject"] = one_line(subject, "subject")
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(
        domain=settings.sender.rpartition("@")[2].strip(">")
    )
    # Tells mail servers that an automatic answer is not wanted.
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(text)
    try:
        if settings.security == TLS:
            connection = smtplib.SMTP_SSL(
                settings.host,
                settings.port,
                timeout=timeout_s,
                context=ssl.create_default_context(),
            )
        else:
            connection = smtplib.SMTP(settings.host, settings.port, timeout=timeout_s)
        with connection:
            if settings.security == STARTTLS:
                connection.ehlo()
                if not connection.has_extn("starttls"):
                    # Refused, not sent in the clear.
                    raise MailError(
                        "The mail server does not offer encryption, and "
                        "SMTP_SECURITY does not allow sending without it."
                    )
                connection.starttls(context=ssl.create_default_context())
                connection.ehlo()
            if settings.username:
                connection.login(settings.username, settings.password)
            connection.send_message(message)
    except MailError:
        raise
    except (smtplib.SMTPException, OSError) as exc:
        said = scrub(str(exc).strip() or type(exc).__name__, settings)
        raise MailError(
            f"The mail server refused or could not be reached: {said}"
        ) from None
