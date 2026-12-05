"""The API and the worker read the server's own prices from the same
settings in the same way (docs/PLATFORM_SLICES.md, P11).

The API may not import the worker, so neither can check the other. This
test holds them together: what the API calls priced must be what the worker
has a price for, or a start the API allows would be work the worker cannot
cost.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

pytest.importorskip("fastapi", reason="needs the platform extra")

from task_factory.server.settings import Settings, SettingsError  # noqa: E402
from task_factory.utils.crypto import generate_key  # noqa: E402
from task_factory.utils.pricing import Price  # noqa: E402
from task_factory.workers.settings import (  # noqa: E402
    WorkerSettings,
    WorkerSettingsError,
)

_ENV = {
    "DATABASE_URL": "x",
    "REDIS_URL": "y",
    "APP_ORIGIN": "https://app.example.com",
    "SANDBOX_WORK_DIR": "/srv/sandbox",
    "REASONING_MODEL": "writes",
    "DEFAULT_MODELS_MODEL": "shared",
}


def test_the_api_and_the_worker_read_the_same_prices_from_the_same_settings():
    """What the API calls priced is what the worker has a price for, so a
    start the API allows is one the worker can cost.
    """
    env = {
        **_ENV,
        "REASONING_PRICE_INPUT": "3",
        "REASONING_PRICE_OUTPUT": "15",
        "PRICE_CURRENCY": "eur",
    }

    api, worker = Settings.from_env(env), WorkerSettings.from_env(env)

    assert (
        api.server_author_price
        == worker.server_author_price
        == Price(Decimal("3"), Decimal("15"))
    )
    # The designer takes the default's model, which was given no price.
    assert api.server_designer_price is None and worker.server_designer_price is None
    assert api.server_priced == (True, False)
    assert api.currency == "EUR"
    assert Settings.from_env(_ENV).server_priced == (False, False)
    assert Settings.from_env(_ENV).currency == "USD"


@pytest.mark.parametrize(
    "bad",
    [
        {"REASONING_PRICE_INPUT": "3"},
        {"REASONING_PRICE_INPUT": "three", "REASONING_PRICE_OUTPUT": "15"},
        {"DEFAULT_MODELS_PRICE_INPUT": "-1", "DEFAULT_MODELS_PRICE_OUTPUT": "1"},
    ],
)
def test_a_price_that_cannot_be_read_stops_the_server_at_start_up(bad):
    """Fail closed: not "no price", which would leave spending uncounted
    with nobody the wiser. Half a price, not a number, a negative one.
    """

    with pytest.raises(SettingsError, match="PRICE"):
        Settings.from_env({**_ENV, **bad})
    with pytest.raises(WorkerSettingsError, match="PRICE"):
        WorkerSettings.from_env({**_ENV, **bad})


def test_a_currency_that_is_not_a_code_stops_the_api_at_start_up():
    """Three letters, or it is not a currency."""
    with pytest.raises(SettingsError, match="PRICE_CURRENCY"):
        Settings.from_env({**_ENV, "PRICE_CURRENCY": "dollars"})


def test_the_api_and_the_worker_read_the_same_audit_retention():
    """The API says how long entries are kept; the worker does the
    removing. They must mean the same period, and both must stop on one
    that cannot be read.
    """
    env = {**_ENV, "AUDIT_RETENTION_DAYS": "365"}

    assert Settings.from_env(env).audit_retention_days == 365
    assert WorkerSettings.from_env(env).audit_retention_days == 365
    assert Settings.from_env(_ENV).audit_retention_days is None
    assert WorkerSettings.from_env(_ENV).audit_retention_days is None
    with pytest.raises(WorkerSettingsError, match="AUDIT_RETENTION_DAYS"):
        WorkerSettings.from_env({**_ENV, "AUDIT_RETENTION_DAYS": "soon"})
    with pytest.raises(SettingsError, match="AUDIT_RETENTION_DAYS"):
        Settings.from_env({**_ENV, "AUDIT_RETENTION_DAYS": "soon"})


def test_the_api_and_the_worker_agree_on_whether_mail_is_set_up():
    """The API says whether mail is sent and queues messages; the worker
    sends them. Both read the same two settings, and both stop on half a
    configuration. The worker also needs the application's address, which
    the links in a message lead to.
    """
    mail = {
        "SMTP_HOST": "smtp.example.com",
        "MAIL_FROM": "no-reply@example.com",
        "SMTP_USERNAME": "mailer",
        "SMTP_PASSWORD": "made-up-password",
    }

    assert Settings.from_env(_ENV).mail_configured is False
    assert WorkerSettings.from_env(_ENV).mail is None
    api, worker = (
        Settings.from_env({**_ENV, **mail}),
        WorkerSettings.from_env({**_ENV, **mail}),
    )
    assert api.mail_configured and api.mail_from == worker.mail.sender
    assert worker.app_origin == "https://app.example.com"
    # The API is never given the password, and holds no field for it.
    assert not hasattr(api, "mail") and "made-up-password" not in repr(api)
    assert "made-up-password" not in repr(worker.mail)
    for half in ({"SMTP_HOST": "smtp.example.com"}, {"MAIL_FROM": "a@example.com"}):
        with pytest.raises(SettingsError, match="go together"):
            Settings.from_env({**_ENV, **half})
        with pytest.raises(WorkerSettingsError, match="go together"):
            WorkerSettings.from_env({**_ENV, **half})
    without_origin = {k: v for k, v in {**_ENV, **mail}.items() if k != "APP_ORIGIN"}
    with pytest.raises(WorkerSettingsError, match="APP_ORIGIN"):
        WorkerSettings.from_env(without_origin)


def test_the_api_and_the_worker_read_the_same_sandbox_ceilings():
    """The API refuses a limit above the ceiling when it is saved; the
    worker holds a job to it. Both must stop on a ceiling that cannot be
    read, and both take an empty setting, as Compose passes it, as unset.
    """
    env = {**_ENV, "SANDBOX_MAX_MEMORY_GB": "8", "SANDBOX_MAX_CPUS": ""}

    assert Settings.from_env(env).sandbox_ceilings == {
        "time_limit_minutes": 60,
        "memory_gb": 8,
        "cpus": 8,
    }
    WorkerSettings.from_env(env)
    with pytest.raises(WorkerSettingsError, match="SANDBOX_MAX_MEMORY_GB"):
        WorkerSettings.from_env({**_ENV, "SANDBOX_MAX_MEMORY_GB": "plenty"})
    with pytest.raises(SettingsError, match="SANDBOX_MAX_MEMORY_GB"):
        Settings.from_env({**_ENV, "SANDBOX_MAX_MEMORY_GB": "plenty"})


_PRODUCTION = {
    **_ENV,
    "DEPLOYMENT": "production",
    "ENCRYPTION_KEYS": f"1:{generate_key()}",
    "DOCKER_HOST": "tcp://sandbox.internal:2376",
    "DOCKER_TLS_VERIFY": "1",
    "DOCKER_CERT_PATH": "/certs",
    "SANDBOX_FILES": "copy",
}


def test_a_production_set_safely_starts_both_sides():
    """The API knows it is production; the worker gives containers their
    files by copy.
    """
    assert Settings.from_env(_PRODUCTION).deployment == "production"
    assert WorkerSettings.from_env(_PRODUCTION).sandbox_files == "copy"
    assert Settings.from_env(_ENV).deployment == "development"
    assert WorkerSettings.from_env(_ENV).sandbox_files == "mount"


@pytest.mark.parametrize(
    ("changes", "names"),
    [
        ({"APP_ORIGIN": "http://app.example.com"}, "APP_ORIGIN"),
        ({"ENCRYPTION_KEYS": ""}, "ENCRYPTION_KEYS"),
    ],
)
def test_neither_side_starts_in_an_unsafe_production(changes, names):
    """No https, or no encryption key: both refuse, naming the setting."""
    env = {**_PRODUCTION, **changes}

    with pytest.raises(SettingsError, match=names):
        Settings.from_env(env)
    with pytest.raises(WorkerSettingsError, match=names):
        WorkerSettings.from_env(env)


@pytest.mark.parametrize(
    ("changes", "names"),
    [
        ({"DOCKER_HOST": "unix:///var/run/docker.sock"}, "DOCKER_HOST"),
        ({"DOCKER_TLS_VERIFY": ""}, "DOCKER_TLS_VERIFY"),
        ({"SANDBOX_FILES": "mount"}, "SANDBOX_FILES"),
    ],
)
def test_the_worker_does_not_start_in_production_on_an_unsafe_sandbox(changes, names):
    """The local Docker socket, an unverified connection, a mounted folder:
    the worker refuses. The API, which reaches none of them, starts.
    """
    env = {**_PRODUCTION, **changes}

    with pytest.raises(WorkerSettingsError, match=names):
        WorkerSettings.from_env(env)
    assert Settings.from_env(env).deployment == "production"


def test_a_mistyped_kind_of_installation_stops_both_sides():
    """Not quietly development."""
    env = {**_ENV, "DEPLOYMENT": "prod"}

    with pytest.raises(SettingsError, match="DEPLOYMENT"):
        Settings.from_env(env)
    with pytest.raises(WorkerSettingsError, match="DEPLOYMENT"):
        WorkerSettings.from_env(env)


def test_an_image_age_that_cannot_be_read_stops_the_worker():
    """Not "keep for ever"."""
    with pytest.raises(WorkerSettingsError, match="SANDBOX_IMAGE_DAYS"):
        WorkerSettings.from_env({**_ENV, "SANDBOX_IMAGE_DAYS": "never"})
