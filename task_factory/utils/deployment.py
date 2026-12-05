"""What kind of installation this is, and what a production one must have
(docs/PLATFORM_SLICES.md, P17).

`DEPLOYMENT` is `development` (the default) or `production`. In production
the API and the worker refuse to start on a setting that would leave the
installation unsafe, saying which. There is no setting that turns one of
these checks off: an installation that cannot meet them is a development
installation, and says so.

The checks are here, in one place, so that the API and the worker cannot
come to mean different things by "production". This module only reads
settings; it reaches for nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

DEVELOPMENT = "development"
PRODUCTION = "production"
MODES = (DEVELOPMENT, PRODUCTION)

# How a test container is given its working copy (SANDBOX_FILES): mounted by
# path, which needs the Docker daemon to see the worker's disk, or copied,
# which works with a daemon on another machine. The engine has the same two
# words; a test holds them together.
MOUNT = "mount"
COPY = "copy"
SANDBOX_FILES = (MOUNT, COPY)


class DeploymentInvalid(ValueError):
    """A deployment setting cannot be read, or production is unsafe as set."""


def _text(env: Mapping[str, str], name: str) -> str:
    return (env.get(name) or "").strip()


def mode(env: Mapping[str, str]) -> str:
    """`development` or `production`. Raises `DeploymentInvalid` for
    anything else: a mistyped "production" must not quietly be development.
    """
    value = _text(env, "DEPLOYMENT").lower() or DEVELOPMENT
    if value not in MODES:
        raise DeploymentInvalid(
            f"DEPLOYMENT must be one of {', '.join(MODES)}, not {value!r}"
        )
    return value


def sandbox_files(env: Mapping[str, str]) -> str:
    """`mount` (the default) or `copy`. Raises `DeploymentInvalid` for
    anything else.
    """
    value = _text(env, "SANDBOX_FILES").lower() or MOUNT
    if value not in SANDBOX_FILES:
        raise DeploymentInvalid(
            f"SANDBOX_FILES must be one of {', '.join(SANDBOX_FILES)}, not {value!r}"
        )
    return value


def _common(env: Mapping[str, str]) -> list[str]:
    """What both the API and the worker must have in production."""
    problems = []
    origin = _text(env, "APP_ORIGIN")
    if urlsplit(origin).scheme != "https":
        problems.append(
            "APP_ORIGIN must be an https address: session cookies and the links "
            "in mail would otherwise travel unencrypted"
        )
    if not _text(env, "ENCRYPTION_KEYS"):
        problems.append(
            "ENCRYPTION_KEYS must be set: without it no credential or model key "
            "can be stored"
        )
    return problems


def api_problems(env: Mapping[str, str]) -> list[str]:
    """Why the API must not start in production as it is set. Empty in
    development, and in a production that is set safely.
    """
    if mode(env) != PRODUCTION:
        return []
    return _common(env)


def worker_problems(env: Mapping[str, str]) -> list[str]:
    """Why the worker must not start in production as it is set. Empty in
    development, and in a production that is set safely.

    The worker is what reaches the Docker daemon, so the checks on the
    sandbox are its own: the daemon must be on another machine, reached over
    a connection that proves who is answering, and given its files by copy.
    """
    if mode(env) != PRODUCTION:
        return []
    problems = _common(env)
    host = _text(env, "DOCKER_HOST")
    if not host.startswith("tcp://"):
        problems.append(
            "DOCKER_HOST must be a tcp:// address of a separate sandbox host: a "
            "local Docker socket gives code under test a way to this machine, "
            "which holds the database and every key"
        )
    if _text(env, "DOCKER_TLS_VERIFY") != "1" or not _text(env, "DOCKER_CERT_PATH"):
        problems.append(
            "DOCKER_TLS_VERIFY must be 1 and DOCKER_CERT_PATH must be set: the "
            "worker would otherwise send customer source to whoever answers"
        )
    if sandbox_files(env) != COPY:
        problems.append(
            "SANDBOX_FILES must be copy: a mounted folder cannot reach another machine"
        )
    if _text(env, "SMTP_HOST") and _text(env, "SMTP_SECURITY").lower() == "none":
        problems.append(
            "SMTP_SECURITY must not be none: a password reset link would travel "
            "unencrypted"
        )
    return problems


def refusal(problems: list[str]) -> str:
    """The start-up error for a production that is not safe as set."""
    listed = "; ".join(problems)
    return f"DEPLOYMENT=production cannot start as it is set: {listed}"
