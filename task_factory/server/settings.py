"""API settings, read from the environment.

Every setting is documented in `.env.example`. Nothing has a built-in address
or secret: a missing required setting stops the API at start-up with a message
naming it, instead of failing on the first request.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit

from task_factory.dal.audit import retention_days
from task_factory.utils import deployment, sandbox_limits
from task_factory.utils.crypto import Keyring, KeyringInvalid
from task_factory.utils.mail import MailSettingsInvalid, is_configured
from task_factory.utils.model_endpoint import allowed_hosts
from task_factory.utils.pricing import (
    DEFAULT_CURRENCY,
    Price,
    PriceInvalid,
    currency,
    server_price,
)


class SettingsError(Exception):
    """A required setting is missing or unusable."""


# Hosts for which an http (not https) origin is accepted: local development
# only. Anywhere else the session cookie must be marked Secure, which needs
# https.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    # The address users open in a browser, for example https://app.example.com.
    # Requests that change anything must come from it (docs/TDD.md, 8.1).
    app_origin: str

    # A session ends after this long without use...
    session_idle: timedelta = timedelta(days=14)
    # ...and after this long in total, however much it is used.
    session_absolute: timedelta = timedelta(days=30)
    # Failed sign-ins allowed for one email from one address in the window
    # below, before further attempts are refused for the rest of it. Five is
    # enough for honest mistakes and too few to guess a password.
    sign_in_max_failures: int = 5
    sign_in_window: timedelta = timedelta(minutes=15)

    # The keys that encrypt stored credentials (ENCRYPTION_KEYS). Empty if
    # none is set: saving a credential is then refused, and nothing is ever
    # stored unencrypted (docs/PLATFORM_SLICES.md, P2b).
    keyring: Keyring = Keyring()

    # The names of the models in the server's own environment, if it has
    # any: what a workspace with no saved model falls back to. Names only.
    # The API is never given their endpoints or keys; the worker holds
    # those. None means the server offers no model for that kind of work.
    server_author_model: str | None = None
    server_designer_model: str | None = None
    # What those models cost for a million tokens, as whoever runs the
    # server stated it. None: not priced. The API needs them only to say
    # so, and to refuse unpriced work while a spending limit stops work.
    server_author_price: Price | None = None
    server_designer_price: Price | None = None
    # The one currency every price and limit on this server is in.
    currency: str = DEFAULT_CURRENCY
    # How long audit entries are kept, in days (AUDIT_RETENTION_DAYS). None:
    # for as long as the workspace exists. The API only says which; a
    # worker does the removing.
    audit_retention_days: int | None = None
    # Whether mail is set up (SMTP_HOST and MAIL_FROM), and the address it
    # comes from. The API only says so and queues messages; a worker holds
    # the mail server's password and does the sending.
    # The highest each sandbox limit may be on this server (SANDBOX_MAX_*):
    # a workspace must not ask for more than the machine has.
    sandbox_ceilings: Mapping[str, int] = field(
        default_factory=lambda: sandbox_limits.ceilings({})
    )
    # `development` or `production` (DEPLOYMENT). In production the API
    # does not start on an unsafe setting; in development the product says
    # that it is a development installation.
    deployment: str = deployment.DEVELOPMENT
    mail_configured: bool = False
    mail_from: str | None = None
    # Hosts a model endpoint may name although they are not on the public
    # internet: a model served inside the operator's own network. Set by
    # whoever runs the server, never by a member.
    model_endpoint_allowed_hosts: frozenset[str] = frozenset()

    @property
    def server_priced(self) -> tuple[bool, bool]:
        """Whether the server's own (author, designer) models have a price."""
        return (
            self.server_author_price is not None,
            self.server_designer_price is not None,
        )

    @property
    def cookie_secure(self) -> bool:
        """Whether the session cookie is sent over https only."""
        return urlsplit(self.app_origin).scheme == "https"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        values = {
            name: (env.get(name) or "").strip()
            for name in ("DATABASE_URL", "REDIS_URL", "APP_ORIGIN")
        }
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise SettingsError("missing settings: " + ", ".join(missing))
        try:
            problems = deployment.api_problems(env)
            kind = deployment.mode(env)
        except deployment.DeploymentInvalid as exc:
            raise SettingsError(str(exc)) from exc
        if problems:
            # No setting turns this off (docs/PLATFORM_SLICES.md, P17).
            raise SettingsError(deployment.refusal(problems))
        try:
            keyring = Keyring.from_text(env.get("ENCRYPTION_KEYS"))
        except KeyringInvalid as exc:
            raise SettingsError(str(exc)) from exc

        def model_name(role: str) -> str | None:
            name = (env.get(f"{role}_MODEL") or "").strip()
            return name or (env.get("DEFAULT_MODELS_MODEL") or "").strip() or None

        try:
            mailed = is_configured(env)
        except MailSettingsInvalid as exc:
            raise SettingsError(str(exc)) from exc
        try:
            prices = [
                server_price(env, role) for role in ("REASONING", "NON_REASONING")
            ]
            money = currency(env)
        except PriceInvalid as exc:
            raise SettingsError(str(exc)) from exc

        return cls(
            server_author_price=prices[0],
            server_designer_price=prices[1],
            currency=money,
            audit_retention_days=_retention(env),
            sandbox_ceilings=_ceilings(env),
            deployment=kind,
            mail_configured=mailed[0],
            mail_from=mailed[1],
            database_url=values["DATABASE_URL"],
            redis_url=values["REDIS_URL"],
            app_origin=check_origin(values["APP_ORIGIN"]),
            keyring=keyring,
            server_author_model=model_name("REASONING"),
            server_designer_model=model_name("NON_REASONING"),
            model_endpoint_allowed_hosts=allowed_hosts(
                env.get("MODEL_ENDPOINT_ALLOWED_HOSTS")
            ),
        )


def _ceilings(env: Mapping[str, str]) -> Mapping[str, int]:
    try:
        return sandbox_limits.ceilings(env)
    except sandbox_limits.LimitsInvalid as exc:
        # Not "no ceiling": a limit above what the machine has would follow.
        raise SettingsError(str(exc)) from exc


def _retention(env: Mapping[str, str]) -> int | None:
    try:
        return retention_days(env)
    except ValueError:
        raise SettingsError(
            "AUDIT_RETENTION_DAYS must be a whole number of days, at least 1"
        ) from None


def check_origin(origin: str) -> str:
    """Return a usable origin (scheme, host and port only) or raise.

    An http origin is refused unless the host is local: over plain http the
    session cookie could be read in transit.
    """
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SettingsError(
            f"APP_ORIGIN must be an http(s) address such as "
            f"https://app.example.com, not {origin!r}"
        )
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SettingsError(
            f"APP_ORIGIN must be an origin without a path, not {origin!r}"
        )
    if parts.scheme == "http" and parts.hostname not in _LOCAL_HOSTS:
        raise SettingsError(
            "APP_ORIGIN must use https, except on localhost: the session cookie "
            "is only safe over https"
        )
    return f"{parts.scheme}://{parts.netloc}"
