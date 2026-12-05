"""Tests for `task-factory-admin check-deployment`
(docs/PLATFORM_SLICES.md, P17), with everything it reaches for replaced.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from task_factory.server import deployment_check as command
from task_factory.server.admin import build_parser
from task_factory.utils import deployment_check
from task_factory.utils.deployment_check import Line

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
ENV = {
    "DEPLOYMENT": "production",
    "APP_ORIGIN": "https://tasks.example.com",
    "ENCRYPTION_KEYS": "1:not-a-real-key",
    "SMTP_HOST": "mail.example.com",
    "MAIL_FROM": "tasks@example.com",
}
SANDBOX = [
    Line("sandbox is a separate host", True, "over a verified connection"),
    Line("sandbox answers", True, "the Docker daemon answered"),
]


class Store:
    """A stand-in for Redis that a worker answers into when asked."""

    def __init__(self, scheduler_age_s: int | None = 20, answers=SANDBOX) -> None:
        self.values: dict[str, str] = {}
        self.answers = answers
        self.asked: list[str] = []
        if scheduler_age_s is not None:
            seen = NOW - timedelta(seconds=scheduler_age_s)
            self.values[deployment_check.SCHEDULER_KEY] = seen.isoformat()

    def get(self, key: str):
        return self.values.get(key)

    def ask(self, report_id: str) -> None:
        self.asked.append(report_id)
        if self.answers is not None:
            self.values[deployment_check.report_key(report_id)] = deployment_check.dump(
                self.answers
            )


def _backups(tmp_path, hours_old: float | None = 2.0) -> str:
    folder = tmp_path / "backups"
    folder.mkdir(exist_ok=True)
    if hours_old is not None:
        made = folder / "task-factory-20261129.dump"
        made.write_bytes(b"dump")
        when = NOW.timestamp() - hours_old * 3600
        os.utime(made, (when, when))
    return str(folder)


def _check(env, store: Store, **changes):
    values = {
        "migration": lambda: "0021",
        "head": lambda: "0021",
        "redis_get": store.get,
        "ping_workers": lambda: 1,
        "ask_sandbox": store.ask,
        "now": lambda: NOW,
        "sleep": lambda seconds: None,
        "sandbox_wait_s": 3,
    }
    return command.check(env, **{**values, **changes})


def _line(lines: list[Line], name: str) -> Line:
    return next(line for line in lines if line.name == name)


def test_an_installation_with_everything_in_place_passes(tmp_path):
    """Every line passes, the worker was asked once, and the report ends
    by saying so.
    """
    store = Store()
    env = {**ENV, "BACKUP_DIR": _backups(tmp_path)}

    lines = _check(env, store)

    assert [line.name for line in lines] == [
        "started as production",
        "database",
        "redis",
        "worker",
        "scheduler",
        "sandbox is a separate host",
        "sandbox answers",
        "mail",
        "backup",
    ]
    assert command.passed(lines) and all(line.passed for line in lines)
    assert len(store.asked) == 1
    report = command.render(lines)
    assert "ok    database: reachable, at the newest migration (0021)" in report
    assert report.endswith("Everything a production installation needs is in place.")


def test_a_development_installation_does_not_pass(tmp_path):
    """Nothing held it to what production requires, and the check says to
    set DEPLOYMENT=production.
    """
    env = {"APP_ORIGIN": "http://localhost:3000", "BACKUP_DIR": _backups(tmp_path)}

    lines = _check(env, Store())

    kind = _line(lines, "started as production")
    assert not kind.passed and "DEPLOYMENT=production" in kind.detail
    assert not command.passed(lines)
    assert "FAIL  started as production" in command.render(lines)


def test_a_database_behind_the_code_fails_and_says_which_migration(tmp_path):
    """The migrations were not run after an upgrade."""
    lines = _check(ENV, Store(), migration=lambda: "0020")

    database = _line(lines, "database")
    assert not database.passed
    assert "is at migration 0020 and this version needs 0021" in database.detail


def test_a_database_that_cannot_be_reached_fails_without_its_address():
    """The error's own text can hold the address and password: only its
    kind is printed.
    """

    def unreachable():
        raise ConnectionError("postgresql://user:hunter2@db.internal/app refused")

    lines = _check(ENV, Store(), migration=unreachable)

    database = _line(lines, "database")
    assert not database.passed and database.detail == (
        "cannot be reached (ConnectionError)"
    )
    assert "hunter2" not in command.render(lines)


def test_without_a_worker_the_sandbox_is_not_asked_and_fails():
    """Nobody is there to look at it: failed, never assumed."""
    store = Store()

    lines = _check(ENV, store, ping_workers=lambda: 0)

    assert not _line(lines, "worker").passed
    assert not _line(lines, "sandbox").passed
    assert store.asked == []


def test_a_worker_that_never_reports_on_the_sandbox_fails_it():
    """The worker took the question and left no answer in time."""
    lines = _check(ENV, Store(answers=None))

    sandbox = _line(lines, "sandbox")
    assert not sandbox.passed and "within 3 seconds" in sandbox.detail


def test_what_the_worker_found_wrong_with_the_sandbox_fails_the_check():
    """The worker's lines are the check's lines."""
    found = [Line("a test container has no network", False, "reached the internet")]

    lines = _check(ENV, Store(answers=found))

    assert not command.passed(lines)
    assert "FAIL  a test container has no network" in command.render(lines)


@pytest.mark.parametrize("age", [None, 400])
def test_a_scheduler_that_has_not_run_lately_fails(age):
    """Never seen, or last seen more than two minutes ago."""
    lines = _check(ENV, Store(scheduler_age_s=age))

    scheduler = _line(lines, "scheduler")
    assert not scheduler.passed and "Exactly one scheduler" in scheduler.detail


def test_redis_that_cannot_be_reached_fails_and_nothing_is_asked_through_it():
    """No worker, scheduler or sandbox line is invented."""

    def down(key):
        raise ConnectionError("redis://:secret@redis:6379 refused")

    lines = _check(ENV, Store(), redis_get=down)

    assert not _line(lines, "redis").passed
    assert [line.name for line in lines] == [
        "started as production",
        "database",
        "redis",
        "mail",
        "backup",
    ]
    assert "secret" not in command.render(lines)


def test_no_mail_is_noted_and_does_not_fail_the_check(tmp_path):
    """A production installation can run without mail, and is told what
    that means.
    """
    env = {k: v for k, v in ENV.items() if k not in ("SMTP_HOST", "MAIL_FROM")}
    env["BACKUP_DIR"] = _backups(tmp_path)

    lines = _check(env, Store())

    mail = _line(lines, "mail")
    assert not mail.passed and not mail.required
    assert command.passed(lines)
    assert "note  mail: not set up" in command.render(lines)


@pytest.mark.parametrize(
    ("hours_old", "says"),
    [(None, "no backup has been made yet"), (40.0, "backups have stopped")],
)
def test_a_missing_or_old_backup_fails(tmp_path, hours_old, says):
    """No backup yet, or the newest is more than a day old."""
    env = {**ENV, "BACKUP_DIR": _backups(tmp_path, hours_old)}

    backup = _line(_check(env, Store()), "backup")

    assert not backup.passed and says in backup.detail


def test_no_backup_folder_fails():
    """Nothing is being backed up, and the check says so."""
    backup = _line(_check(ENV, Store()), "backup")

    assert not backup.passed and "BACKUP_DIR is not set" in backup.detail


def test_the_command_exists():
    """`task-factory-admin check-deployment` is a command."""
    assert build_parser().parse_args(["check-deployment"]).command == (
        "check-deployment"
    )
