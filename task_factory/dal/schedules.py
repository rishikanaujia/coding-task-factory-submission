"""Schedules: when one is due, and starting its work
(docs/PLATFORM_SLICES.md, P10).

A schedule starts the same work a person starts, by the same rules
(`dal/starting.py`), as the person who made it. This module decides when a
schedule is due and what happens then; it adds no rule about what may start.

Used by the scheduler, in a worker, every minute, and by the API for "Run
now". Neither sends a job from here: `start` returns what was started, and
the caller sends the jobs after it has committed.

Each due time starts at most once: the next time is moved forward in the
transaction that claims the schedule, before anything is started.
"""

from __future__ import annotations

import calendar
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import notifications, starting, usage
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Evaluation,
    Membership,
    Repository,
    Role,
    Run,
    Schedule,
    Workspace,
)
from task_factory.dal.starting import CannotStart
from task_factory.utils.pricing import month_of

logger = logging.getLogger(__name__)

EVALUATION, RUN, RECHECK = "evaluation", "run", "recheck"
KINDS = (EVALUATION, RUN, RECHECK)
DAILY, WEEKLY, MONTHLY = "daily", "weekly", "monthly"
# Daily is the most frequent: a schedule that starts model work spends
# tokens with nobody watching.
FREQUENCIES = (DAILY, WEEKLY, MONTHLY)

STARTED, SKIPPED, REFUSED = "started", "skipped", "refused"

# What starts a schedule: its timetable, or a new commit on the branch of
# the repository it watches (docs/PLATFORM_SLICES.md, P13).
TIMETABLE, BRANCH = "timetable", "branch"
TRIGGERS = (TIMETABLE, BRANCH)
# A branch starts a re-check of its repository, which a run can follow. An
# evaluation attempts a frozen version, which no branch changes.
BRANCH_KINDS = (RECHECK, RUN)
# How often a watched branch is looked at. Short enough to follow a day's
# work; long enough that a host is asked four times an hour for each.
LOOK_EVERY = timedelta(minutes=15)

_CAN_START = (Role.OWNER, Role.EDITOR)
_CHECK_GOING = (CheckStatus.QUEUED, CheckStatus.RUNNING)


def next_time(
    frequency: str, weekday: int | None, hour: int, minute: int, after: datetime
) -> datetime:
    """The first time, strictly after `after`, that the timetable names. In
    UTC. Monthly is the first day of the month.
    """
    after = after.astimezone(UTC)
    at = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if frequency == DAILY:
        return at if at > after else at + timedelta(days=1)
    if frequency == WEEKLY:
        days = ((weekday or 0) - at.weekday()) % 7
        at += timedelta(days=days)
        return at if at > after else at + timedelta(days=7)
    if frequency == MONTHLY:
        at = at.replace(day=1)
        if at > after:
            return at
        year, month = (at.year + 1, 1) if at.month == 12 else (at.year, at.month + 1)
        return at.replace(year=year, month=month)
    raise ValueError(f"unknown frequency: {frequency}")


def in_words(frequency: str, weekday: int | None, hour: int, minute: int) -> str:
    """The timetable as a person would say it: "Every Monday, 03:00 UTC"."""
    time = f"{hour:02d}:{minute:02d} UTC"
    if frequency == WEEKLY:
        return f"Every {calendar.day_name[weekday or 0]}, {time}"
    if frequency == MONTHLY:
        return f"First day of the month, {time}"
    return f"Every day, {time}"


@dataclass
class Started:
    """What became of one due time, and the jobs to send for it."""

    outcome: str
    detail: str
    # (kind of job, record id): "run", "evaluation" or "check".
    jobs: list[tuple[str, uuid.UUID]] = field(default_factory=list)


def _record(schedule: Schedule, result: Started, now: datetime) -> Started:
    schedule.last_run_at = now
    schedule.last_outcome = result.outcome
    schedule.last_detail = result.detail
    return result


def start(
    db: DbSession,
    schedule: Schedule,
    server_models: tuple[str | None, str | None],
    now: datetime | None = None,
    server_priced: tuple[bool, bool] = (False, False),
    check_is_ready: bool = False,
) -> Started:
    """Start a schedule's work now, as its maker, and record what happened
    on the schedule. Does not commit and does not move its next time.

    A schedule that watches a branch starts a check of its repository's new
    commit. If a run is to follow, it is started by a later call with
    `check_is_ready`, once that check has succeeded.

    Never raises for work that may not start: that is recorded and
    returned, in the words a person would have been shown.
    """
    now = now or datetime.now(UTC)
    workspace = db.get(Workspace, schedule.workspace_id)
    role = db.scalar(
        select(Membership.role).where(
            Membership.workspace_id == schedule.workspace_id,
            Membership.user_id == schedule.created_by,
        )
    )
    if schedule.created_by is None or role not in _CAN_START:
        # It runs with its maker's permissions (SCH-05), and its maker can
        # no longer start work here. Paused, so that it does not go on
        # failing every time.
        schedule.enabled = False
        schedule.paused_reason = (
            "Whoever made this schedule can no longer start work in this "
            "workspace. Switch it on to make it yours."
        )
        return _record(schedule, Started(REFUSED, schedule.paused_reason), now)

    try:
        if schedule.trigger == BRANCH and not check_is_ready:
            result = _start_check_of_branch(db, schedule)
        elif schedule.kind == RUN:
            result = _start_run(db, schedule, workspace, server_models, server_priced)
        elif schedule.kind == EVALUATION:
            result = _start_evaluation(db, schedule, server_models[0], server_priced[0])
        elif schedule.kind == RECHECK:
            result = _start_rechecks(db, schedule)
        else:
            result = Started(REFUSED, "This kind of schedule is not known.")
    except CannotStart as refused:
        if refused.code == usage.LIMIT_REACHED:
            # Skipped, not failed: it will start again when the limit is
            # changed or the month ends (SCH-03). Its maker is told once a
            # month.
            notifications.schedule_skipped(db, schedule, month_of(now))
            result = Started(SKIPPED, refused.message)
        else:
            result = Started(REFUSED, refused.message)
    except (KeyError, ValueError, TypeError):
        # What it stored can no longer be read as the form's choices.
        logger.exception("schedule %s has a target that cannot be used", schedule.id)
        result = Started(
            REFUSED, "What this schedule was set up to do can no longer be read."
        )
    return _record(schedule, result, now)


def _still_going(db: DbSession, table, record_id: uuid.UUID | None, active) -> bool:
    if record_id is None:
        return False
    status = db.scalar(select(table.status).where(table.id == record_id))
    return status in active


def _start_run(db, schedule, workspace, server_models, server_priced) -> Started:
    if _still_going(db, Run, schedule.last_run_id, starting.RUN_ACTIVE):
        # Never a second copy (SCH-04). Skipped, not queued behind it.
        return Started(SKIPPED, "The run it started last time is still going.")
    target = dict(schedule.target)
    run = starting.start_run(
        db,
        workspace,
        schedule.created_by,
        uuid.UUID(str(target.pop("repository_id"))),
        target,
        server_models,
        schedule_id=schedule.id,
        server_priced=server_priced,
    )
    schedule.last_run_id = run.id
    return Started(STARTED, "Started a run.", [("run", run.id)])


def _start_check_of_branch(db: DbSession, schedule: Schedule) -> Started:
    """Check the watched repository at its new commit. For a schedule that
    generates, the check is remembered, and the run follows it.
    """
    repository = db.get(Repository, schedule.repository_id)
    if repository is None:
        return Started(REFUSED, "The repository it watches is no longer there.")
    then_run = schedule.kind == RUN
    if then_run and _still_going(db, Run, schedule.last_run_id, starting.RUN_ACTIVE):
        # Never a second copy (SCH-04).
        return Started(SKIPPED, "The run it started last time is still going.")
    newest = db.execute(
        select(Environment.id, Environment.status)
        .where(Environment.repository_id == repository.id)
        .order_by(Environment.queued_at.desc(), Environment.id.desc())
        .limit(1)
    ).first()
    if newest is not None and newest.status in _CHECK_GOING:
        if not then_run:
            return Started(SKIPPED, f"{repository.name} is already being checked.")
        # The run follows the check that is already going.
        schedule.waiting_check_id = newest.id
        return Started(
            STARTED,
            f"{repository.name} is already being checked; a run follows when "
            "that check is ready.",
        )
    check = starting.start_check(
        db, repository, schedule.created_by, schedule_name=schedule.name
    )
    if then_run:
        schedule.waiting_check_id = check.id
    return Started(
        STARTED,
        f"Started a check of {repository.name}"
        + ("; a run follows when it is ready." if then_run else "."),
        [("check", check.id)],
    )


def start_waiting(
    factory,
    server_models: tuple[str | None, str | None],
    send: Callable[[str, uuid.UUID], None],
    now: datetime | None = None,
    server_priced: tuple[bool, bool] = (False, False),
) -> int:
    """Start the run of every schedule whose check of a new commit has
    ended: when it is ready, by the rules for starting a run; when it has
    failed, not at all, and the schedule says so. Returns how many were
    handled.

    One schedule at a time, each in its own transaction and under a lock
    another scheduler skips; what it was waiting for is cleared in that
    transaction, so a run is started at most once for a check.
    """
    handled = 0
    seen: set[uuid.UUID] = set()
    while True:
        moment = now or datetime.now(UTC)
        with factory() as db:
            found = db.execute(
                select(Schedule, Environment.status)
                .join(Environment, Environment.id == Schedule.waiting_check_id)
                .where(
                    Environment.status.notin_(_CHECK_GOING),
                    Schedule.id.notin_(seen),
                )
                .limit(1)
                .with_for_update(skip_locked=True, of=Schedule)
            ).first()
            if found is None:
                return handled
            schedule, status = found
            seen.add(schedule.id)
            schedule.waiting_check_id = None
            if not schedule.enabled:
                # Switched off while it waited: nothing follows.
                result = Started(SKIPPED, "It was switched off before the check ended.")
            elif status is CheckStatus.READY:
                result = start(db, schedule, server_models, moment, server_priced, True)
            else:
                result = _record(
                    schedule,
                    Started(
                        REFUSED,
                        "The check of the new commit did not succeed, so no run "
                        "was started.",
                    ),
                    moment,
                )
            schedule_id = schedule.id
            db.commit()
        logger.info("schedule %s: %s (%s)", schedule_id, result.outcome, result.detail)
        for kind, record_id in result.jobs:
            send(kind, record_id)
        handled += 1


def branch_in_words(repository_name: str, ref: str | None) -> str:
    """What a branch schedule waits for, as a person would say it."""
    branch = ref or "the default branch"
    return f"When {branch} of {repository_name} changes"


def _start_evaluation(db, schedule, server_model, server_priced) -> Started:
    if _still_going(
        db, Evaluation, schedule.last_evaluation_id, starting.EVALUATION_ACTIVE
    ):
        return Started(SKIPPED, "The evaluation it started last time is still going.")
    target = schedule.target
    evaluation = starting.start_evaluation(
        db,
        schedule.workspace_id,
        schedule.created_by,
        schedule.name,
        uuid.UUID(str(target["task_set_id"])),
        int(target["version"]),
        [uuid.UUID(str(m)) if m else None for m in target["model_ids"]],
        int(target.get("attempts", 1)),
        int(target.get("time_limit_minutes", 15)),
        server_model,
        schedule_id=schedule.id,
        server_priced=server_priced,
    )
    schedule.last_evaluation_id = evaluation.id
    return Started(STARTED, "Started an evaluation.", [("evaluation", evaluation.id)])


def _start_rechecks(db, schedule) -> Started:
    repositories = db.scalars(
        select(Repository)
        .where(Repository.workspace_id == schedule.workspace_id)
        .order_by(Repository.name)
    ).all()
    if not repositories:
        return Started(SKIPPED, "The workspace has no repository to check.")
    jobs: list[tuple[str, uuid.UUID]] = []
    going = 0
    for repository in repositories:
        newest = db.scalar(
            select(Environment.status)
            .where(Environment.repository_id == repository.id)
            .order_by(Environment.queued_at.desc(), Environment.id.desc())
            .limit(1)
        )
        if newest in _CHECK_GOING:
            # Never a second copy: this repository is being checked already.
            going += 1
            continue
        check = starting.start_check(
            db, repository, schedule.created_by, schedule_name=schedule.name
        )
        jobs.append(("check", check.id))
    if not jobs:
        return Started(SKIPPED, "Every repository is already being checked.")
    left = f"; {going} already being checked" if going else ""
    noun = "repository" if len(jobs) == 1 else "repositories"
    return Started(STARTED, f"Started a check of {len(jobs)} {noun}{left}.", jobs)


def run_due(
    factory,
    server_models: tuple[str | None, str | None],
    send: Callable[[str, uuid.UUID], None],
    now: datetime | None = None,
    server_priced: tuple[bool, bool] = (False, False),
) -> int:
    """Start every schedule that is due. Returns how many were handled.

    One schedule at a time, each in its own transaction: the schedule is
    claimed with a lock that another scheduler skips, its next time is
    moved forward first, then its work is started and the whole is
    committed. Only then are its jobs sent. A scheduler that runs twice, or
    dies part way, therefore cannot start a due time twice.

    Times missed while the product was down are not made up: the next time
    is counted from now, so a schedule starts once and then waits.
    """
    handled = 0
    seen: set[uuid.UUID] = set()
    while True:
        moment = now or datetime.now(UTC)
        with factory() as db:
            schedule = db.scalar(
                select(Schedule)
                .where(
                    Schedule.enabled.is_(True),
                    Schedule.next_run_at <= moment,
                    Schedule.id.notin_(seen),
                )
                .order_by(Schedule.next_run_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if schedule is None:
                return handled
            seen.add(schedule.id)
            schedule.next_run_at = next_time(
                schedule.frequency,
                schedule.weekday,
                schedule.hour,
                schedule.minute,
                moment,
            )
            try:
                result = start(db, schedule, server_models, moment, server_priced)
            except Exception:
                # A bug must not stop the other schedules, nor leave this
                # one due for ever. Its next time has moved on.
                logger.exception("schedule %s could not be started", schedule.id)
                db.rollback()
                with factory() as other:
                    other.execute(
                        update(Schedule)
                        .where(Schedule.id == schedule.id)
                        .values(
                            next_run_at=next_time(
                                schedule.frequency,
                                schedule.weekday,
                                schedule.hour,
                                schedule.minute,
                                moment,
                            ),
                            last_run_at=moment,
                            last_outcome=REFUSED,
                            last_detail="It could not be started, unexpectedly.",
                        )
                    )
                    other.commit()
                handled += 1
                continue
            if not schedule.enabled:
                schedule.next_run_at = None
            schedule_id = schedule.id
            db.commit()
        logger.info("schedule %s: %s (%s)", schedule_id, result.outcome, result.detail)
        for kind, record_id in result.jobs:
            send(kind, record_id)
        handled += 1


def pause_for(db: DbSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> int:
    """Pause the schedules a person made in a workspace: they have left it,
    and a schedule starts work as its maker (SCH-05). Does not commit.
    """
    paused = db.execute(
        update(Schedule)
        .where(
            Schedule.workspace_id == workspace_id,
            Schedule.created_by == user_id,
            Schedule.enabled.is_(True),
        )
        .values(
            enabled=False,
            next_run_at=None,
            paused_reason="Whoever made this schedule has left the workspace. "
            "Switch it on to make it yours.",
        )
        .returning(Schedule.id)
    ).all()
    return len(paused)
