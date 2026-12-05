"""Tests for sending mail over SMTP. No mail server is used: `smtplib` is
replaced by one that records what it was asked to do.
"""

from __future__ import annotations

import smtplib

import pytest

from task_factory.utils import mail
from task_factory.utils.mail import (
    MailError,
    MailSettings,
    MailSettingsInvalid,
    from_env,
    is_configured,
    send,
)

PASSWORD = "smtp-made-up-password"
ENV = {
    "SMTP_HOST": "smtp.example.com",
    "MAIL_FROM": "Task Factory <no-reply@example.com>",
    "SMTP_USERNAME": "mailer",
    "SMTP_PASSWORD": PASSWORD,
}
SETTINGS = MailSettings(
    "smtp.example.com", 587, "starttls", "no-reply@example.com", "mailer", PASSWORD
)


class _Server:
    """A mail server, scripted. Records the conversation."""

    offers_starttls = True
    fail_with: Exception | None = None

    def __init__(self, host, port, timeout=None, context=None):
        self.said: list = [("connect", type(self).__name__, host, port, timeout)]
        _Server.last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.said.append(("quit",))

    def ehlo(self):
        self.said.append(("ehlo",))

    def has_extn(self, name):
        return name == "starttls" and self.offers_starttls

    def starttls(self, context=None):
        self.said.append(("starttls", context is not None))

    def login(self, username, password):
        self.said.append(("login", username, password))

    def send_message(self, message):
        if self.fail_with is not None:
            raise self.fail_with
        self.said.append(("send", message))


class _TlsServer(_Server):
    pass


@pytest.fixture
def server(monkeypatch):
    _Server.offers_starttls, _Server.fail_with = True, None
    monkeypatch.setattr(smtplib, "SMTP", _Server)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _TlsServer)
    return _Server


def _steps(server) -> list[str]:
    return [step[0] for step in server.last.said]


# --- the settings ------------------------------------------------------------------


def test_mail_is_not_set_up_until_a_host_and_a_sender_are_given():
    """Neither: no mail, which is not an error."""
    assert from_env({}) is None
    assert is_configured({}) == (False, None)
    assert from_env({"SMTP_SECURITY": "tls", "SMTP_PORT": "465"}) is None


def test_the_settings_are_read_with_encryption_by_default():
    """STARTTLS on the submission port unless told otherwise."""
    settings = from_env(ENV)

    assert (settings.host, settings.port, settings.security) == (
        "smtp.example.com",
        587,
        "starttls",
    )
    assert (settings.username, settings.password) == ("mailer", PASSWORD)
    assert from_env({**ENV, "SMTP_SECURITY": "tls"}).port == 465
    assert from_env({**ENV, "SMTP_PORT": "2525"}).port == 2525
    assert is_configured(ENV) == (True, "Task Factory <no-reply@example.com>")
    # Printing the settings does not show the password.
    assert PASSWORD not in repr(settings)


@pytest.mark.parametrize(
    "env, said",
    [
        ({"SMTP_HOST": "smtp.example.com"}, "go together"),
        ({"MAIL_FROM": "a@example.com"}, "go together"),
        ({**ENV, "SMTP_SECURITY": "ssl3"}, "SMTP_SECURITY"),
        ({**ENV, "SMTP_PORT": "smtp"}, "SMTP_PORT"),
        ({**ENV, "SMTP_PORT": "70000"}, "SMTP_PORT"),
        ({**ENV, "SMTP_PASSWORD": ""}, "SMTP_USERNAME and SMTP_PASSWORD"),
        ({**ENV, "SMTP_USERNAME": ""}, "SMTP_USERNAME and SMTP_PASSWORD"),
        ({**ENV, "MAIL_FROM": "not an address"}, "MAIL_FROM"),
        ({**ENV, "MAIL_FROM": "a@example.com, b@example.com"}, "MAIL_FROM"),
        ({**ENV, "SMTP_SECURITY": "none"}, "sends no password"),
    ],
)
def test_half_a_configuration_is_an_error_not_no_mail(env, said):
    """Fail closed: whoever runs the server must not believe mail is sent
    when it is not. A password is never allowed to cross in the clear.
    """
    with pytest.raises(MailSettingsInvalid, match=said):
        from_env(env)


def test_a_mail_catcher_on_the_same_machine_needs_no_password_or_encryption():
    """Chosen in so many words."""
    settings = from_env(
        {"SMTP_HOST": "mailpit", "MAIL_FROM": "a@example.com", "SMTP_SECURITY": "none"}
    )

    assert (settings.security, settings.port, settings.username) == ("none", 25, "")


# --- sending -----------------------------------------------------------------------


def test_a_message_is_sent_encrypted_signed_in_and_as_plain_text(server):
    """The connection is upgraded before the password or the message is
    sent. The message is plain text, to one address, marked as automatic.
    """
    send(SETTINGS, "nadia@example.com", "You are invited", "Hello.\nA link.\n")

    assert _steps(server) == [
        "connect",
        "ehlo",
        "starttls",
        "ehlo",
        "login",
        "send",
        "quit",
    ]
    assert server.last.said[0][1:4] == ("_Server", "smtp.example.com", 587)
    assert server.last.said[0][4] == mail.TIMEOUT_S
    message = server.last.said[5][1]
    assert (message["To"], message["From"]) == ("nadia@example.com", SETTINGS.sender)
    assert message["Subject"] == "You are invited"
    assert message["Auto-Submitted"] == "auto-generated"
    assert message.get_content_type() == "text/plain"
    assert message.get_content() == "Hello.\nA link.\n"
    assert message["Message-ID"] and message["Date"]


def test_a_server_that_offers_no_encryption_is_refused_not_fallen_back_to(server):
    """Nothing is sent: no password and no message."""
    server.offers_starttls = False

    with pytest.raises(MailError, match="does not offer encryption"):
        send(SETTINGS, "nadia@example.com", "x", "y")

    assert "login" not in _steps(server) and "send" not in _steps(server)


def test_tls_from_the_start_and_no_security_each_do_what_they_say(server):
    """`tls` connects encrypted; `none` sends as it is, with no password."""
    send(MailSettings("h", 465, "tls", "a@example.com"), "b@example.com", "s", "t")
    assert server.last.said[0][1] == "_TlsServer"
    assert _steps(server) == ["connect", "send", "quit"]

    send(MailSettings("h", 25, "none", "a@example.com"), "b@example.com", "s", "t")
    assert server.last.said[0][1] == "_Server"
    assert _steps(server) == ["connect", "send", "quit"]


def test_the_servers_refusal_is_passed_on_without_the_password(server):
    """Whatever it says, with the password taken out."""
    server.fail_with = smtplib.SMTPRecipientsRefused(
        {"x": (550, f"no such user; auth was {PASSWORD}".encode())}
    )

    with pytest.raises(MailError) as raised:
        send(SETTINGS, "nadia@example.com", "x", "y")

    assert "could not be reached" in str(raised.value)
    assert PASSWORD not in str(raised.value)
    assert "[removed]" in str(raised.value)


def test_a_server_that_cannot_be_reached_is_a_mail_error(monkeypatch):
    """Not an exception that escapes the job."""

    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(smtplib, "SMTP", refuse)

    with pytest.raises(MailError, match="connection refused"):
        send(SETTINGS, "nadia@example.com", "x", "y")


@pytest.mark.parametrize(
    "to, subject",
    [
        ("nadia@example.com\nBcc: everyone@example.com", "x"),
        ("nadia@example.com, other@example.com", "x"),
        ("not an address", "x"),
        ("", "x"),
        ("nadia@example.com", "x\r\nBcc: everyone@example.com"),
        ("nadia@example.com", ""),
    ],
)
def test_a_header_cannot_be_added_through_an_address_or_a_subject(
    server, monkeypatch, to, subject
):
    """A line break, a second address, or nothing at all: refused before
    the mail server is spoken to.
    """
    connected = []
    monkeypatch.setattr(
        smtplib, "SMTP", lambda *a, **k: connected.append(a) or _Server(*a, **k)
    )

    with pytest.raises(MailError):
        send(SETTINGS, to, subject, "text")

    assert connected == []
