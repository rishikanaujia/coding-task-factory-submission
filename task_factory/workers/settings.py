"""Worker settings, read from the environment (see `.env.example`)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from task_factory.dal.audit import retention_days
from task_factory.utils import deployment, sandbox_limits
from task_factory.utils.crypto import Keyring, KeyringInvalid
from task_factory.utils.mail import MailSettings, MailSettingsInvalid
from task_factory.utils.mail import from_env as mail_from_env
from task_factory.utils.model_endpoint import allowed_hosts
from task_factory.utils.pricing import Price, PriceInvalid, server_price
from task_factory.workers.deployment import ImageDaysInvalid, image_days


class WorkerSettingsError(Exception):
    """A required setting is missing or unusable."""


@dataclass(frozen=True)
class WorkerSettings:
    database_url: str
    redis_url: str
    # Where working copies are put. Test containers mount them by path, so
    # when the worker itself runs in a container this folder must exist at the
    # same path on the Docker host (docs/PLATFORM_SLICES.md, P2).
    work_dir: Path
    # "docker" everywhere real. "local" runs tests in the worker's own
    # interpreter with no isolation; for the worker's tests only.
    runner: str = "docker"
    # How a test container is given its working copy (SANDBOX_FILES):
    # "mount", by path, which needs the Docker daemon to see this worker's
    # disk; or "copy", for a sandbox host that shares nothing with it.
    sandbox_files: str = deployment.MOUNT
    # The keys that decrypt stored credentials (ENCRYPTION_KEYS). Empty if
    # none is set: public repositories still work, private ones fail saying
    # why.
    keyring: Keyring = Keyring()
    # Hosts a saved model's endpoint may name although they are not on the
    # public internet (MODEL_ENDPOINT_ALLOWED_HOSTS): a model served inside
    # the operator's own network.
    model_hosts: frozenset[str] = frozenset()
    # A model test still waiting after this long is ended as failed. A test
    # is one small request, limited to two minutes.
    model_test_stale_s: int = 300
    model_test_time_limit_s: int = 120
    # The names of this worker's own models, for a schedule that starts work
    # with "the server's model": the same names the API is given. None when
    # the worker has none for that kind of work.
    server_author_model: str | None = None
    server_designer_model: str | None = None
    # What those models cost, as whoever runs the server stated it
    # (`<ROLE>_PRICE_INPUT`, `<ROLE>_PRICE_OUTPUT`). None: not priced, so
    # their work is recorded with its tokens and no cost.
    server_author_price: Price | None = None
    server_designer_price: Price | None = None
    # How long audit entries are kept, in days (AUDIT_RETENTION_DAYS). None:
    # kept, and nothing is ever removed.
    audit_retention_days: int | None = None
    # Where mail is sent through (SMTP_HOST, MAIL_FROM and the rest). None:
    # mail is not set up, and a message that is queued all the same is
    # given up on, saying so.
    mail: MailSettings | None = None
    # The application's own address, for the links in a mail (APP_ORIGIN).
    app_origin: str = ""

    # Seconds between heartbeats of a running check.
    heartbeat_s: int = 10
    # A running check whose heartbeat is older than this has lost its worker.
    # Six missed heartbeats: long enough that a busy machine is not mistaken
    # for a dead one.
    stale_after_s: int = 60
    # A queued check not picked up within this long is sent to the queue again.
    requeue_after_s: int = 120
    # Times a check is started before it is given up on.
    max_attempts: int = 3
    # Longest a check may run. click's check, the larger development
    # repository, takes under a minute with a cached image and a few minutes
    # without; this is far above that and still bounded.
    check_time_limit_s: int = 1800
    # Longest a run may go on. A run builds up to 20 tasks one after another;
    # on click, the larger development repository, a task took up to about
    # ten minutes with repairs. Six hours is above twenty such tasks and
    # still bounded, so a run that is stuck is ended the same day.
    run_time_limit_s: int = 6 * 3600

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> WorkerSettings:
        env = os.environ if env is None else env
        values = {
            name: (env.get(name) or "").strip()
            for name in ("DATABASE_URL", "REDIS_URL", "SANDBOX_WORK_DIR")
        }
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise WorkerSettingsError("missing settings: " + ", ".join(missing))
        work_dir = Path(values["SANDBOX_WORK_DIR"])
        if not work_dir.is_absolute():
            raise WorkerSettingsError("SANDBOX_WORK_DIR must be an absolute path")
        try:
            problems = deployment.worker_problems(env)
            files = deployment.sandbox_files(env)
        except deployment.DeploymentInvalid as exc:
            raise WorkerSettingsError(str(exc)) from exc
        if problems:
            # No setting turns this off (docs/PLATFORM_SLICES.md, P17).
            raise WorkerSettingsError(deployment.refusal(problems))
        try:
            image_days(env)
        except ImageDaysInvalid as exc:
            raise WorkerSettingsError(str(exc)) from exc
        try:
            sandbox_limits.ceilings(env)
        except sandbox_limits.LimitsInvalid as exc:
            # Not "no ceiling": a limit above what the machine has would
            # follow. Jobs read the ceilings themselves, each time.
            raise WorkerSettingsError(str(exc)) from exc
        try:
            keyring = Keyring.from_text(env.get("ENCRYPTION_KEYS"))
        except KeyringInvalid as exc:
            raise WorkerSettingsError(str(exc)) from exc
        try:
            prices = [
                server_price(env, role) for role in ("REASONING", "NON_REASONING")
            ]
        except PriceInvalid as exc:
            # Not "no price": spending would then go uncounted unnoticed.
            raise WorkerSettingsError(str(exc)) from exc
        return cls(
            server_author_price=prices[0],
            server_designer_price=prices[1],
            audit_retention_days=_retention(env),
            sandbox_files=files,
            mail=_mail(env),
            app_origin=(env.get("APP_ORIGIN") or "").strip().rstrip("/"),
            database_url=values["DATABASE_URL"],
            redis_url=values["REDIS_URL"],
            work_dir=work_dir,
            keyring=keyring,
            model_hosts=allowed_hosts(env.get("MODEL_ENDPOINT_ALLOWED_HOSTS")),
            server_author_model=_model_name(env, "REASONING"),
            server_designer_model=_model_name(env, "NON_REASONING"),
        )


def _mail(env) -> MailSettings | None:
    try:
        settings = mail_from_env(env)
    except MailSettingsInvalid as exc:
        # Not "no mail": whoever runs the server would believe it was sent.
        raise WorkerSettingsError(str(exc)) from exc
    if settings is not None and not (env.get("APP_ORIGIN") or "").strip():
        raise WorkerSettingsError(
            "APP_ORIGIN is needed to send mail: the links in a message lead to it"
        )
    return settings


def _retention(env) -> int | None:
    try:
        return retention_days(env)
    except ValueError:
        raise WorkerSettingsError(
            "AUDIT_RETENTION_DAYS must be a whole number of days, at least 1"
        ) from None


def _model_name(env, role: str) -> str | None:
    """The model's name for a role, as the API works it out from the same
    environment: the role's own, or the default's.
    """
    name = (env.get(f"{role}_MODEL") or "").strip()
    return name or (env.get("DEFAULT_MODELS_MODEL") or "").strip() or None
