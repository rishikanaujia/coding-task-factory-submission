"""Handing work to the background workers.

The API never runs long work in a request and never imports the workers or
the engine (docs/TDD.md, section 3). It names a job and the record it concerns;
a worker picks it up. Jobs are sent by name, so the only thing the two sides
share is that name.

A job is sent only after the record it refers to has been committed: a worker
that picked it up sooner would not find the row.
"""

from __future__ import annotations

import logging
import uuid
from typing import Protocol

from celery import Celery

logger = logging.getLogger(__name__)

# The name the worker registers its task under (workers/tasks.py).
CHECK_ENVIRONMENT = "task_factory.check_environment"
GENERATE_RUN = "task_factory.generate_run"
VALIDATE_EDIT = "task_factory.validate_edit"
TEST_MODEL = "task_factory.test_model"
RUN_EVALUATION = "task_factory.run_evaluation"
SEND_EMAIL = "task_factory.send_email"
# Asked by `task-factory-admin check-deployment`: a worker looks at the
# sandbox and leaves what it found in Redis (utils/deployment_check.py).
CHECK_SANDBOX = "task_factory.check_sandbox"


class JobQueue(Protocol):
    def check_environment(self, environment_id: uuid.UUID) -> None:
        """Ask a worker to run this environment check."""
        ...

    def generate_run(self, run_id: uuid.UUID) -> None:
        """Ask a worker to carry out this generation run."""
        ...

    def validate_edit(self, edit_id: uuid.UUID) -> None:
        """Ask a worker to validate this edit of a task."""
        ...

    def test_model(self, model_id: uuid.UUID) -> None:
        """Ask a worker to check that this saved model answers."""
        ...

    def run_evaluation(self, evaluation_id: uuid.UUID) -> None:
        """Ask a worker to carry out this evaluation."""
        ...

    def send_email(self, email_id: uuid.UUID) -> None:
        """Send one message that is waiting. A message that is never picked
        up is sent again by the scheduler.
        """
        ...


class CeleryQueue:
    def __init__(self, broker_url: str) -> None:
        self._celery = Celery(broker=broker_url)

    def check_environment(self, environment_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(CHECK_ENVIRONMENT, args=[str(environment_id)])
        except Exception:
            # The check stays queued in the database. The scheduler re-sends
            # checks that were never picked up, so this is a delay, not a loss,
            # and the user's request still succeeds.
            logger.exception("could not queue environment check %s", environment_id)

    def generate_run(self, run_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(GENERATE_RUN, args=[str(run_id)])
        except Exception:
            # As above: the run stays queued and the scheduler sends it again.
            logger.exception("could not queue run %s", run_id)

    def validate_edit(self, edit_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(VALIDATE_EDIT, args=[str(edit_id)])
        except Exception:
            # As above: the edit stays queued and the scheduler sends it again.
            logger.exception("could not queue edit %s", edit_id)

    def test_model(self, model_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(TEST_MODEL, args=[str(model_id)])
        except Exception:
            # The test stays "testing" and the scheduler ends it as failed,
            # so the page does not wait for ever.
            logger.exception("could not queue the test of model %s", model_id)

    def run_evaluation(self, evaluation_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(RUN_EVALUATION, args=[str(evaluation_id)])
        except Exception:
            # It stays queued, and the scheduler sends it again.
            logger.exception("could not queue evaluation %s", evaluation_id)

    def send_email(self, email_id: uuid.UUID) -> None:
        try:
            self._celery.send_task(SEND_EMAIL, args=[str(email_id)])
        except Exception:
            # The message stays queued, and the scheduler sends what is due
            # every minute: a delay, not a loss.
            logger.exception("could not queue email %s", email_id)


class MemoryQueue:
    """Records what was queued, for tests."""

    def __init__(self) -> None:
        self.checks: list[uuid.UUID] = []
        self.runs: list[uuid.UUID] = []
        self.edits: list[uuid.UUID] = []
        self.model_tests: list[uuid.UUID] = []
        self.evaluations: list[uuid.UUID] = []
        self.emails: list[uuid.UUID] = []

    def check_environment(self, environment_id: uuid.UUID) -> None:
        self.checks.append(environment_id)

    def generate_run(self, run_id: uuid.UUID) -> None:
        self.runs.append(run_id)

    def validate_edit(self, edit_id: uuid.UUID) -> None:
        self.edits.append(edit_id)

    def test_model(self, model_id: uuid.UUID) -> None:
        self.model_tests.append(model_id)

    def run_evaluation(self, evaluation_id: uuid.UUID) -> None:
        self.evaluations.append(evaluation_id)

    def send_email(self, email_id: uuid.UUID) -> None:
        self.emails.append(email_id)
