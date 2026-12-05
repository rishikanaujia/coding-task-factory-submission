"""`task-factory-admin check-deployment`: ask each thing an installation
depends on, and say for each whether it holds and what to do if it does
not (docs/PLATFORM_SLICES.md, P17).

It runs beside the API. What only a worker can see (the sandbox) is asked
of a worker, through the queue, and read back from Redis. Each thing the
command reaches for is passed in, so that the logic is tested without a
database, a queue or Docker.

Fail closed: something that cannot be asked is a failed line, never a
passed one. The lines are printed, so none holds a secret, a password or
an address that carries one.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from task_factory.utils import deployment, deployment_check, mail
from task_factory.utils.deployment_check import Line

# How long the command waits for a worker to look at the sandbox. The
# first look may have to fetch an image.
SANDBOX_WAIT_S = 300
# A daily backup is late after this long: a day, and two hours of grace.
BACKUP_FRESH_S = 26 * 3600
# What the backup service calls its files (deploy/backup.sh).
BACKUP_PATTERN = "task-factory-*.dump"


def check(
    env: Mapping[str, str],
    *,
    migration: Callable[[], str | None],
    head: Callable[[], str | None],
    redis_get: Callable[[str], bytes | str | None],
    ping_workers: Callable[[], int],
    ask_sandbox: Callable[[str], None],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
    sandbox_wait_s: int = SANDBOX_WAIT_S,
) -> list[Line]:
    """Every line of the check, in the order they are printed."""
    lines = [_kind(env), _database(migration, head)]
    redis_ok = _redis(redis_get)
    lines.append(redis_ok)
    if redis_ok.passed:
        workers = _workers(ping_workers)
        lines.append(workers)
        lines.append(_scheduler(redis_get, now()))
        if workers.passed:
            lines.extend(_sandbox(redis_get, ask_sandbox, sleep, sandbox_wait_s))
        else:
            lines.append(
                Line("sandbox", False, "not asked: no worker is there to look at it")
            )
    lines.append(_mail(env))
    lines.append(_backup(env, now()))
    return lines


def passed(lines: list[Line]) -> bool:
    """Whether everything a production installation needs holds."""
    return all(line.passed for line in lines if line.required)


def render(lines: list[Line]) -> str:
    """The check as it is printed: one line for each thing asked."""
    marks = {(True, True): "ok  ", (True, False): "ok  ", (False, False): "note"}
    shown = [
        f"{marks.get((line.passed, line.required), 'FAIL')}  {line.name}: {line.detail}"
        for line in lines
    ]
    verdict = (
        "Everything a production installation needs is in place."
        if passed(lines)
        else "This installation is not ready for production: see each FAIL above."
    )
    return "\n".join([*shown, "", verdict])


def _kind(env: Mapping[str, str]) -> Line:
    name = "started as production"
    try:
        kind = deployment.mode(env)
        problems = deployment.api_problems(env)
    except deployment.DeploymentInvalid as exc:
        return Line(name, False, str(exc))
    if kind != deployment.PRODUCTION:
        return Line(
            name,
            False,
            "DEPLOYMENT is development, so nothing held this installation to "
            "what production requires: set DEPLOYMENT=production",
        )
    if problems:
        return Line(name, False, "; ".join(problems))
    return Line(name, True, "DEPLOYMENT=production, and its settings were accepted")


def _database(
    migration: Callable[[], str | None], head: Callable[[], str | None]
) -> Line:
    name = "database"
    try:
        at, newest = migration(), head()
    except Exception as exc:
        # The exception's own text can hold the database's address.
        return Line(name, False, f"cannot be reached ({type(exc).__name__})")
    if not at or not newest:
        return Line(name, False, "the migrations have not been run on it")
    if at != newest:
        return Line(
            name,
            False,
            f"is at migration {at} and this version needs {newest}: restart the "
            "API, which runs the migrations",
        )
    return Line(name, True, f"reachable, at the newest migration ({at})")


def _redis(redis_get: Callable[[str], object]) -> Line:
    try:
        redis_get(deployment_check.SCHEDULER_KEY)
    except Exception as exc:
        return Line("redis", False, f"cannot be reached ({type(exc).__name__})")
    return Line("redis", True, "reachable")


def _workers(ping_workers: Callable[[], int]) -> Line:
    try:
        count = ping_workers()
    except Exception as exc:
        return Line("worker", False, f"could not be asked ({type(exc).__name__})")
    if count < 1:
        return Line("worker", False, "none answered: checks and runs will wait")
    return Line("worker", True, f"{count} answered")


def _scheduler(redis_get: Callable[[str], bytes | str | None], now: datetime) -> Line:
    name = "scheduler"
    late = (
        "its task has not run in the last two minutes: schedules, retries and "
        "clean-up are not happening. Exactly one scheduler must be running"
    )
    try:
        seen = redis_get(deployment_check.SCHEDULER_KEY)
        if not seen:
            return Line(name, False, late)
        text = seen.decode() if isinstance(seen, bytes) else str(seen)
        age = (now - datetime.fromisoformat(text)).total_seconds()
    except Exception:
        return Line(name, False, late)
    if age > deployment_check.SCHEDULER_FRESH_SECONDS:
        return Line(name, False, late)
    return Line(name, True, f"its task ran {int(max(age, 0))} seconds ago")


def _sandbox(
    redis_get: Callable[[str], bytes | str | None],
    ask_sandbox: Callable[[str], None],
    sleep: Callable[[float], None],
    wait_s: int,
) -> list[Line]:
    """Ask a worker to look at the sandbox and wait for what it found."""
    report_id = uuid.uuid4().hex
    key = deployment_check.report_key(report_id)
    try:
        ask_sandbox(report_id)
        waited = 0.0
        while waited <= wait_s:
            found = redis_get(key)
            if found:
                return deployment_check.load(found)
            sleep(1.0)
            waited += 1.0
    except Exception as exc:
        return [Line("sandbox", False, f"could not be asked ({type(exc).__name__})")]
    return [
        Line(
            "sandbox",
            False,
            f"no worker said what it found within {wait_s} seconds",
        )
    ]


def _mail(env: Mapping[str, str]) -> Line:
    try:
        configured, sender = mail.is_configured(env)
    except mail.MailSettingsInvalid as exc:
        return Line("mail", False, str(exc))
    if not configured:
        return Line(
            "mail",
            False,
            "not set up: invitations are given as links, and a forgotten "
            "password needs `task-factory-admin reset-password`",
            required=False,
        )
    return Line(
        "mail",
        True,
        f"set up, from {sender}. `task-factory-admin send-test-email` sends one",
    )


def _backup(env: Mapping[str, str], now: datetime) -> Line:
    name = "backup"
    folder = (env.get("BACKUP_DIR") or "").strip()
    if not folder:
        return Line(name, False, "BACKUP_DIR is not set: nothing is being backed up")
    try:
        files = [path for path in Path(folder).glob(BACKUP_PATTERN) if path.is_file()]
        newest = max((path.stat().st_mtime for path in files), default=None)
    except OSError as exc:
        return Line(
            name, False, f"the backup folder cannot be read ({type(exc).__name__})"
        )
    if newest is None:
        return Line(name, False, "no backup has been made yet")
    age = now.timestamp() - newest
    hours = int(max(age, 0) // 3600)
    if age > BACKUP_FRESH_S:
        return Line(
            name, False, f"the newest is {hours} hours old: backups have stopped"
        )
    return Line(
        name,
        True,
        f"{len(files)} kept, the newest {hours} hours old. Copy them off this machine",
    )
