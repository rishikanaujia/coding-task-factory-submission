"""Tests for what a production installation must have
(docs/PLATFORM_SLICES.md, P17).
"""

from __future__ import annotations

import pytest

from task_factory.utils import deployment, deployment_check
from task_factory.utils.deployment_check import Line

SAFE = {
    "DEPLOYMENT": "production",
    "APP_ORIGIN": "https://tasks.example.com",
    "ENCRYPTION_KEYS": "1:not-a-real-key",
    "DOCKER_HOST": "tcp://sandbox.internal:2376",
    "DOCKER_TLS_VERIFY": "1",
    "DOCKER_CERT_PATH": "/certs",
    "SANDBOX_FILES": "copy",
}


def test_development_is_the_default_and_is_held_to_nothing():
    """With nothing set, and with the settings of a development machine,
    neither the API nor the worker has anything to refuse.
    """
    local = {"APP_ORIGIN": "http://localhost:3000"}

    assert deployment.mode({}) == "development"
    assert deployment.api_problems(local) == []
    assert deployment.worker_problems(local) == []
    assert deployment.sandbox_files({}) == "mount"


def test_a_production_set_safely_has_nothing_to_refuse():
    """Both sides start."""
    assert deployment.api_problems(SAFE) == []
    assert deployment.worker_problems(SAFE) == []


@pytest.mark.parametrize("value", ["prod", "Production!", "live"])
def test_a_mistyped_kind_of_installation_is_an_error_not_development(value):
    """Someone who meant production must not quietly get development."""
    with pytest.raises(deployment.DeploymentInvalid, match="DEPLOYMENT"):
        deployment.mode({"DEPLOYMENT": value})
    assert deployment.mode({"DEPLOYMENT": " PRODUCTION "}) == "production"


@pytest.mark.parametrize(
    ("changes", "names"),
    [
        ({"APP_ORIGIN": "http://tasks.example.com"}, "APP_ORIGIN"),
        ({"ENCRYPTION_KEYS": ""}, "ENCRYPTION_KEYS"),
    ],
)
def test_production_refuses_what_both_sides_need(changes, names):
    """An address that is not https, and no encryption key: refused by the
    API and by the worker, each naming the setting.
    """
    env = {**SAFE, **changes}

    assert [p for p in deployment.api_problems(env) if names in p]
    assert [p for p in deployment.worker_problems(env) if names in p]


@pytest.mark.parametrize(
    ("changes", "names"),
    [
        ({"DOCKER_HOST": ""}, "DOCKER_HOST"),
        ({"DOCKER_HOST": "unix:///var/run/docker.sock"}, "DOCKER_HOST"),
        ({"DOCKER_TLS_VERIFY": ""}, "DOCKER_TLS_VERIFY"),
        ({"DOCKER_TLS_VERIFY": "0"}, "DOCKER_TLS_VERIFY"),
        ({"DOCKER_CERT_PATH": ""}, "DOCKER_CERT_PATH"),
        ({"SANDBOX_FILES": "mount"}, "SANDBOX_FILES"),
        ({"SANDBOX_FILES": ""}, "SANDBOX_FILES"),
        ({"SMTP_HOST": "mail.example.com", "SMTP_SECURITY": "none"}, "SMTP_SECURITY"),
    ],
)
def test_production_refuses_an_unsafe_sandbox_or_unencrypted_mail(changes, names):
    """The worker's own checks: a local Docker socket, a connection that
    does not prove who answers, a mounted folder, mail in the clear. Each
    is named. The API, which reaches none of them, is not stopped by them.
    """
    env = {**SAFE, **changes}

    problems = deployment.worker_problems(env)

    assert len(problems) == 1 and names in problems[0]
    assert deployment.api_problems(env) == []
    assert deployment.refusal(problems).startswith(
        "DEPLOYMENT=production cannot start as it is set: "
    )


def test_encrypted_mail_and_no_mail_are_both_accepted_in_production():
    """Only mail sent in the clear is refused."""
    assert deployment.worker_problems({**SAFE, "SMTP_SECURITY": "none"}) == []
    with_mail = {**SAFE, "SMTP_HOST": "mail.example.com", "SMTP_SECURITY": "starttls"}
    assert deployment.worker_problems(with_mail) == []


def test_an_unknown_way_to_give_files_is_an_error():
    """Not silently a mount."""
    with pytest.raises(deployment.DeploymentInvalid, match="SANDBOX_FILES"):
        deployment.sandbox_files({"SANDBOX_FILES": "rsync"})
    with pytest.raises(deployment.DeploymentInvalid):
        deployment.worker_problems({**SAFE, "SANDBOX_FILES": "rsync"})


def test_a_workers_report_survives_the_trip_through_redis():
    """What the worker leaves is what the command reads."""
    lines = [
        Line("sandbox answers", True, "the Docker daemon answered"),
        Line("mail", False, "not set up", required=False),
    ]

    assert deployment_check.load(deployment_check.dump(lines)) == lines
    assert deployment_check.load(deployment_check.dump(lines).encode()) == lines


@pytest.mark.parametrize("text", ["not json", "{}", '[{"name": "x"}]', "[1]"])
def test_a_report_that_cannot_be_read_is_an_error_never_a_pass(text):
    """Fail closed: the command reports it as a failed check."""
    with pytest.raises(ValueError, match="cannot be read"):
        deployment_check.load(text)


def test_a_line_passes_only_when_it_says_exactly_true():
    """A report that says "yes" where true belongs has not passed."""
    (line,) = deployment_check.load('[{"name": "x", "passed": "yes", "detail": "d"}]')

    assert line.passed is False
