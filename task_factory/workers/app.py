"""The Celery application: which jobs exist and how they are run.

Start a worker with
    celery -A task_factory.workers.app worker
and the scheduler (exactly one) with
    celery -A task_factory.workers.app beat

The jobs themselves are thin: the logic is in plain functions (`checks.py`)
that are tested without Celery.
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from datetime import UTC, datetime
from functools import cache

import redis
from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import audit, notifications, schedules, tokens
from task_factory.dal import mail as outbox
from task_factory.dal.session import make_engine, make_session_factory
from task_factory.engine.config import EngineSettings, ModelSettings
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.llm.openai_compatible import OpenAICompatibleClient
from task_factory.engine.llm.roles import AUTHOR, DESIGNER, SOLVER, client_for_agent
from task_factory.engine.runner import make_runner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.utils import deployment_check
from task_factory.utils.git_address import safe_clone
from task_factory.workers import (
    branches,
    checks,
    deployment,
    edits,
    evaluations,
    mail,
    models,
    runs,
)
from task_factory.workers.settings import WorkerSettings

logger = logging.getLogger(__name__)

# The HTTP client logs every request at INFO, with its full address. In a
# worker that is one line per model request, each naming the model endpoint,
# which is private to whoever runs the server and is kept out of everything
# else the product stores. What a run asked and got is in its events.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Must match the name the API sends (server/jobs.py). The two sides share
# nothing else.
CHECK_ENVIRONMENT = "task_factory.check_environment"
GENERATE_RUN = "task_factory.generate_run"
VALIDATE_EDIT = "task_factory.validate_edit"
TEST_MODEL = "task_factory.test_model"
RUN_EVALUATION = "task_factory.run_evaluation"
SEND_EMAIL = "task_factory.send_email"
CHECK_SANDBOX = "task_factory.check_sandbox"
CLEAR_SANDBOX = "task_factory.clear_sandbox"
RECOVER_STALE = "task_factory.recover_stale_checks"
RUN_SCHEDULES = "task_factory.run_due_schedules"


@cache
def _redis() -> redis.Redis:
    return redis.Redis.from_url(_settings().redis_url, socket_timeout=5)


def _settings() -> WorkerSettings:
    return WorkerSettings.from_env()


@cache
def _session_factory() -> sessionmaker[DbSession]:
    return make_session_factory(make_engine(_settings().database_url))


def _worker_name() -> str:
    return f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


def make_celery() -> Celery:
    settings = _settings()
    app = Celery("task_factory", broker=settings.redis_url)
    app.conf.update(
        # A job is acknowledged only when it finishes, and a worker takes one
        # at a time, so a job is not lost with a worker that dies and long
        # checks are not hoarded by one worker.
        task_acks_late=True,
        worker_prefetch_multiplier=1,
        # Results live in the database, not in Celery.
        task_ignore_result=True,
        # With late acknowledgement, the Redis broker hands a job to another
        # worker if it has not been acknowledged within this time (an hour by
        # default). A run may properly take longer than that. The second
        # delivery would find the run already claimed and do nothing, but it
        # would hold a worker slot to find that out, so the time is set above
        # the longest job. A dead worker's job is recovered by the scheduler
        # from the heartbeat, not by this.
        broker_transport_options={
            "visibility_timeout": settings.run_time_limit_s + 600
        },
        timezone="UTC",
        beat_schedule={
            "recover-stale-checks": {"task": RECOVER_STALE, "schedule": 60.0},
            "run-due-schedules": {"task": RUN_SCHEDULES, "schedule": 60.0},
            # Hourly: it is two cheap questions when there is nothing to
            # remove, and a disk that fills stops every test.
            "clear-sandbox": {"task": CLEAR_SANDBOX, "schedule": 3600.0},
        },
    )
    return app


celery_app = make_celery()


@celery_app.task(
    name=CHECK_ENVIRONMENT,
    soft_time_limit=_settings().check_time_limit_s,
    # A hard stop shortly after, in case the job ignores the soft one.
    time_limit=_settings().check_time_limit_s + 60,
)
def check_environment(environment_id: str) -> None:
    settings = _settings()
    engine_settings = EngineSettings.from_env()
    worker = _worker_name()
    deps = checks.CheckDeps(
        clone=safe_clone,
        prepare=prepare_environment,
        runner=make_runner(settings.runner, engine_settings, settings.sandbox_files),
        work_dir=settings.work_dir,
        heartbeat_s=settings.heartbeat_s,
        engine_settings=engine_settings,
        keyring=settings.keyring,
        passthrough=(SoftTimeLimitExceeded,),
    )
    try:
        checks.run_check(_session_factory(), uuid.UUID(environment_id), worker, deps)
    except SoftTimeLimitExceeded:
        checks.time_limit_reached(
            _session_factory(),
            uuid.UUID(environment_id),
            worker,
            settings.check_time_limit_s,
        )


def _client(agent: str, saved: ModelSettings | None) -> LLMClient:
    """A client for one agent: from a workspace's saved model if the run
    chose one, otherwise from this worker's own environment.
    """
    return OpenAICompatibleClient(saved) if saved else client_for_agent(agent)


def _models(
    with_solver: bool,
    author: ModelSettings | None = None,
    designer: ModelSettings | None = None,
) -> runs.Models:
    """The model clients for a run. `author` and `designer` are the saved
    models the run chose, already checked and decrypted; where one is None
    the server's own model is used (`REASONING_*`, `NON_REASONING_*`), and a
    missing setting raises `ConfigError`, which fails the run before it has
    cost anything.
    """
    return runs.Models(
        designer=_client(DESIGNER, designer),
        author=_client(AUTHOR, author),
        # Its own client, though it shares the author's settings, so its
        # usage is counted separately.
        solver=_client(SOLVER, author) if with_solver else None,
    )


@celery_app.task(
    name=GENERATE_RUN,
    soft_time_limit=_settings().run_time_limit_s,
    time_limit=_settings().run_time_limit_s + 60,
)
def generate_run(run_id: str) -> None:
    settings = _settings()
    engine_settings = EngineSettings.from_env()
    worker = _worker_name()
    deps = runs.RunDeps(
        clone=safe_clone,
        runner=make_runner(settings.runner, engine_settings, settings.sandbox_files),
        work_dir=settings.work_dir,
        make_models=_models,
        server_prices={
            "author": settings.server_author_price,
            "designer": settings.server_designer_price,
        },
        heartbeat_s=settings.heartbeat_s,
        engine_settings=engine_settings,
        keyring=settings.keyring,
        model_hosts=settings.model_hosts,
        passthrough=(SoftTimeLimitExceeded,),
    )
    try:
        runs.run_generation(_session_factory(), uuid.UUID(run_id), worker, deps)
    except SoftTimeLimitExceeded:
        runs.time_limit_reached(
            _session_factory(), uuid.UUID(run_id), worker, settings.run_time_limit_s
        )


@celery_app.task(
    name=VALIDATE_EDIT,
    # An edit runs the same test suites a check does, a few times over.
    soft_time_limit=_settings().check_time_limit_s,
    time_limit=_settings().check_time_limit_s + 60,
)
def validate_edit(edit_id: str) -> None:
    settings = _settings()
    engine_settings = EngineSettings.from_env()
    worker = _worker_name()
    deps = edits.EditDeps(
        clone=safe_clone,
        runner=make_runner(settings.runner, engine_settings, settings.sandbox_files),
        work_dir=settings.work_dir,
        heartbeat_s=settings.heartbeat_s,
        engine_settings=engine_settings,
        keyring=settings.keyring,
        passthrough=(SoftTimeLimitExceeded,),
    )
    try:
        edits.run_edit(_session_factory(), uuid.UUID(edit_id), worker, deps)
    except SoftTimeLimitExceeded:
        edits.time_limit_reached(
            _session_factory(),
            uuid.UUID(edit_id),
            worker,
            settings.check_time_limit_s,
        )


def _solver(saved: ModelSettings | None = None) -> LLMClient:
    """A client for a model under evaluation: a workspace's saved model, or
    the server's own.
    """
    return _client(SOLVER, saved)


@celery_app.task(
    name=RUN_EVALUATION,
    soft_time_limit=_settings().run_time_limit_s,
    time_limit=_settings().run_time_limit_s + 60,
)
def run_evaluation(evaluation_id: str) -> None:
    settings = _settings()
    engine_settings = EngineSettings.from_env()
    worker = _worker_name()
    deps = evaluations.EvaluationDeps(
        clone=safe_clone,
        runner=make_runner(settings.runner, engine_settings, settings.sandbox_files),
        work_dir=settings.work_dir,
        make_solver=_solver,
        server_price=settings.server_author_price,
        heartbeat_s=settings.heartbeat_s,
        engine_settings=engine_settings,
        keyring=settings.keyring,
        model_hosts=settings.model_hosts,
        passthrough=(SoftTimeLimitExceeded,),
    )
    try:
        evaluations.run_evaluation(
            _session_factory(), uuid.UUID(evaluation_id), worker, deps
        )
    except SoftTimeLimitExceeded:
        evaluations.time_limit_reached(
            _session_factory(), uuid.UUID(evaluation_id), worker
        )


@celery_app.task(
    name=TEST_MODEL,
    soft_time_limit=_settings().model_test_time_limit_s,
    time_limit=_settings().model_test_time_limit_s + 30,
)
def test_model(model_id: str) -> None:
    settings = _settings()
    deps = models.TestDeps(
        make_client=OpenAICompatibleClient,
        keyring=settings.keyring,
        operator_allowed=settings.model_hosts,
    )
    try:
        models.run_test(_session_factory(), uuid.UUID(model_id), deps)
    except SoftTimeLimitExceeded:
        # The scheduler ends a test that never recorded a result.
        logger.info("the test of model %s ran out of time", model_id)


@celery_app.task(name=CHECK_SANDBOX, soft_time_limit=300, time_limit=330)
def check_sandbox(report_id: str) -> None:
    """Look at the sandbox for an installation check and leave what was
    found where the command that asked will read it.
    """
    lines = deployment.inspect_sandbox(os.environ)
    _redis().set(
        deployment_check.report_key(report_id),
        deployment_check.dump(lines),
        ex=deployment_check.REPORT_SECONDS,
    )


@celery_app.task(name=CLEAR_SANDBOX, soft_time_limit=900, time_limit=930)
def clear_sandbox() -> None:
    if _settings().runner != "docker":
        return
    deployment.clear_sandbox(deployment.image_days(os.environ))


@celery_app.task(name=RECOVER_STALE)
def recover_stale_checks() -> None:
    settings = _settings()
    # Sent by the scheduler every minute and run by a worker: that this
    # line ran is what an installation check reads as "both are working".
    _redis().set(
        deployment_check.SCHEDULER_KEY,
        datetime.now(UTC).isoformat(),
        ex=deployment_check.SCHEDULER_FRESH_SECONDS * 4,
    )
    with _session_factory()() as db:
        sent, failed = checks.recover_stale(
            db,
            settings.stale_after_s,
            settings.requeue_after_s,
            settings.max_attempts,
            lambda check_id: check_environment.delay(str(check_id)),
        )
    if sent or failed:
        logger.info("recovered checks: %d sent again, %d given up on", sent, failed)
    with _session_factory()() as db:
        sent, ended = runs.recover_stale(
            db,
            settings.stale_after_s,
            settings.requeue_after_s,
            settings.max_attempts,
            lambda run_id: generate_run.delay(str(run_id)),
        )
    if sent or ended:
        logger.info("recovered runs: %d sent again, %d ended", sent, ended)
    with _session_factory()() as db:
        sent, failed = edits.recover_stale(
            db,
            settings.stale_after_s,
            settings.requeue_after_s,
            settings.max_attempts,
            lambda edit_id: validate_edit.delay(str(edit_id)),
        )
    if sent or failed:
        logger.info("recovered edits: %d sent again, %d given up on", sent, failed)
    with _session_factory()() as db:
        sent, ended = evaluations.recover_stale(
            db,
            settings.stale_after_s,
            settings.requeue_after_s,
            settings.max_attempts,
            lambda evaluation_id: run_evaluation.delay(str(evaluation_id)),
        )
    if sent or ended:
        logger.info("recovered evaluations: %d sent again, %d ended", sent, ended)
    with _session_factory()() as db:
        ended = models.recover_stale_tests(db, settings.model_test_stale_s)
    if ended:
        logger.info("ended %d model tests that never finished", ended)
    with _session_factory()() as db:
        deleted = notifications.delete_old(db)
    if deleted:
        logger.info("deleted %d old notifications", deleted)
    with _session_factory()() as db:
        revoked = tokens.revoke_unused(db)
    if revoked:
        logger.info("revoked %d API tokens that had gone unused", revoked)
    with _session_factory()() as db:
        old = outbox.delete_old(db)
    if old:
        logger.info("removed %d old mail messages", old)
    if settings.audit_retention_days:
        # Only when whoever runs the server has set a period: unset, audit
        # entries are kept and nothing here touches them.
        with _session_factory()() as db:
            expired = audit.delete_expired(db, settings.audit_retention_days)
            db.commit()
        if expired:
            logger.info("removed %d audit entries past their retention", expired)


@celery_app.task(name=SEND_EMAIL, soft_time_limit=120, time_limit=180)
def send_email(email_id: str) -> None:
    """Send one message (docs/PLATFORM_SLICES.md, P15)."""
    settings = _settings()
    mail.send_email(
        _session_factory(),
        uuid.UUID(email_id),
        mail.MailDeps(
            settings=settings.mail, origin=settings.app_origin, keyring=settings.keyring
        ),
    )


@celery_app.task(name=RUN_SCHEDULES)
def run_due_schedules() -> None:
    """Every minute: start the work of every schedule that is due."""
    settings = _settings()
    senders = {
        "run": lambda record_id: generate_run.delay(str(record_id)),
        "evaluation": lambda record_id: run_evaluation.delay(str(record_id)),
        "check": lambda record_id: check_environment.delay(str(record_id)),
    }
    factory = _session_factory()
    server_models = (settings.server_author_model, settings.server_designer_model)
    priced = (
        settings.server_author_price is not None,
        settings.server_designer_price is not None,
    )

    def send(kind: str, record_id: uuid.UUID) -> None:
        senders[kind](record_id)

    handled = schedules.run_due(factory, server_models, send, server_priced=priced)
    # The branches that schedules watch, and the runs that were waiting for
    # a check of a new commit (docs/PLATFORM_SLICES.md, P13).
    handled += branches.look_due(
        factory,
        branches.BranchDeps(keyring=settings.keyring),
        server_models,
        send,
        server_priced=priced,
    )
    # Messages whose time has come: a notification's mail, which nothing
    # sends a job for, and any that are due another try.
    with factory() as db:
        waiting = outbox.due(db)
    for email_id in waiting:
        send_email.delay(str(email_id))
    handled += schedules.start_waiting(
        factory, server_models, send, server_priced=priced
    )
    if handled:
        logger.info("handled %d schedules", handled)
