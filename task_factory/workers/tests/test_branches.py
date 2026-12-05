"""Tests for looking at the branches that schedules watch
(docs/PLATFORM_SLICES.md, P13).

No Git host is asked anything: the look is a scripted function that answers
with the commits given, in order, or raises what is given.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import schedules, usage
from task_factory.dal.models import (
    CheckStatus,
    Environment,
    Membership,
    Notification,
    Repository,
    Role,
    Run,
    Schedule,
    SourceCredential,
    User,
    Workspace,
)
from task_factory.utils.crypto import Keyring, credential_context, generate_key
from task_factory.utils.git_address import CloneFailed
from task_factory.utils.pricing import Price
from task_factory.workers.branches import BranchDeps, look_due

ONE, TWO, THREE = "1" * 40, "2" * 40, "3" * 40
SERVER_MODELS = ("writes", "designs")
KEYRING = Keyring.from_text(f"1:{generate_key()}")
SECRET = "tok-made-up-for-these-tests"


@pytest.fixture
def watched(db: DbSession) -> Schedule:
    """A workspace with an owner and a repository whose newest check is
    ready, and a schedule of the owner's that re-checks it when its branch
    changes.
    """
    workspace = Workspace(name="Acme", slug="acme")
    user = User(email="ada@example.com", name="Ada", password_hash="x")
    db.add_all([workspace, user])
    db.flush()
    db.add(Membership(user_id=user.id, workspace_id=workspace.id, role=Role.OWNER))
    repository = Repository(
        workspace_id=workspace.id,
        name="shop",
        address="https://github.com/acme/shop",
        ref="main",
    )
    db.add(repository)
    db.flush()
    db.add(
        Environment(
            workspace_id=workspace.id,
            repository_id=repository.id,
            status=CheckStatus.READY,
            queued_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    schedule = Schedule(
        workspace_id=workspace.id,
        name="On a push",
        kind=schedules.RECHECK,
        target={},
        trigger=schedules.BRANCH,
        repository_id=repository.id,
        enabled=True,
        created_by=user.id,
        created_at=datetime.now(UTC),
    )
    db.add(schedule)
    db.commit()
    return schedule


def _generates(db: DbSession, schedule: Schedule) -> None:
    """Make it a schedule that generates after the check."""
    schedule.kind = schedules.RUN
    schedule.target = {"repository_id": str(schedule.repository_id), "task_count": 2}
    db.commit()


class _Host:
    """A Git host, scripted: answers each look with the next thing given."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.asked: list[tuple] = []

    def __call__(self, address, ref, credential):
        self.asked.append((address, ref, credential))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _look(session_factory, host, minutes: int = 0, **changes) -> list:
    """One pass of the job, `minutes` from now. Returns the jobs it sent."""
    sent: list = []
    look_due(
        session_factory,
        BranchDeps(look=host, keyring=KEYRING),
        SERVER_MODELS,
        lambda kind, record_id: sent.append((kind, record_id)),
        now=datetime.now(UTC) + timedelta(minutes=minutes),
        **changes,
    )
    return sent


def _reload(db: DbSession, schedule: Schedule) -> Schedule:
    db.expire_all()
    return db.get(Schedule, schedule.id)


def _checks(db: DbSession) -> list[Environment]:
    db.expire_all()
    return list(
        db.scalars(select(Environment).where(Environment.status == CheckStatus.QUEUED))
    )


# --- noticing a change -------------------------------------------------------------


def test_the_first_look_only_records_the_commit(session_factory, db, watched):
    """Making a schedule starts nothing. The host is asked for the
    repository's own branch, at its own address.
    """
    host = _Host(ONE)

    sent = _look(session_factory, host)

    schedule = _reload(db, watched)
    assert sent == [] and _checks(db) == []
    assert (schedule.seen_commit, schedule.look_error) == (ONE, None)
    assert schedule.looked_at is not None and schedule.last_run_at is None
    assert host.asked == [("https://github.com/acme/shop", "main", None)]


def test_a_branch_is_looked_at_again_only_after_fifteen_minutes(
    session_factory, db, watched
):
    """Four times an hour, not every minute the job runs."""
    host = _Host(ONE, ONE)

    _look(session_factory, host)
    _look(session_factory, host, minutes=14)
    assert len(host.asked) == 1
    _look(session_factory, host, minutes=16)

    assert len(host.asked) == 2


def test_the_same_commit_starts_nothing_and_a_new_one_starts_a_check_once(
    session_factory, db, watched
):
    """SCH-01. Unchanged: nothing. Changed: a check of the repository, as
    the schedule's maker, with its job sent. Looked at again with the same
    new commit: nothing more.
    """
    host = _Host(ONE, ONE, TWO, TWO)

    _look(session_factory, host)
    unchanged = _look(session_factory, host, minutes=16)
    changed = _look(session_factory, host, minutes=32)
    again = _look(session_factory, host, minutes=48)

    (check,) = _checks(db)
    schedule = _reload(db, watched)
    assert unchanged == [] and again == []
    assert changed == [("check", check.id)]
    assert (check.repository_id, check.requested_by) == (
        watched.repository_id,
        watched.created_by,
    )
    assert schedule.seen_commit == TWO
    assert (schedule.last_outcome, schedule.last_detail) == (
        "started",
        "Started a check of shop.",
    )


def test_several_commits_between_two_looks_are_one_change(session_factory, db, watched):
    """The host only ever says the newest: one check, on that."""
    host = _Host(ONE, THREE)

    _look(session_factory, host)
    sent = _look(session_factory, host, minutes=16)

    assert len(sent) == 1 and len(_checks(db)) == 1
    assert _reload(db, watched).seen_commit == THREE


def test_a_schedule_that_is_off_or_has_a_timetable_is_not_looked_at(
    session_factory, db, watched
):
    """Only a branch schedule that is switched on."""
    watched.enabled = False
    db.add(
        Schedule(
            workspace_id=watched.workspace_id,
            name="Weekly",
            kind=schedules.RECHECK,
            target={},
            frequency="daily",
            hour=3,
            minute=0,
            enabled=True,
            created_by=watched.created_by,
            created_at=datetime.now(UTC),
        )
    )
    db.commit()
    host = _Host()

    assert _look(session_factory, host) == []
    assert host.asked == []


# --- a host that cannot be asked ---------------------------------------------------


def test_a_branch_that_cannot_be_read_starts_nothing_and_says_why(
    session_factory, db, watched
):
    """The reason is kept on the schedule and it is asked again next time.
    A later look that works clears the reason, and a change then starts.
    """
    host = _Host(ONE, CloneFailed("The repository's branch could not be read."), TWO)

    _look(session_factory, host)
    failed = _look(session_factory, host, minutes=16)
    problem = _reload(db, watched).look_error
    recovered = _look(session_factory, host, minutes=32)

    schedule = _reload(db, watched)
    assert failed == [] and problem == "The repository's branch could not be read."
    # What it saw before is kept, so the change is still noticed.
    assert len(recovered) == 1
    assert (schedule.seen_commit, schedule.look_error) == (TWO, None)


def test_an_unexpected_failure_is_recorded_without_its_text_and_the_others_go_on(
    session_factory, db, watched
):
    """Its text may hold anything. The next schedule is still looked at."""
    other = Schedule(
        workspace_id=watched.workspace_id,
        name="Another",
        kind=schedules.RECHECK,
        target={},
        trigger=schedules.BRANCH,
        repository_id=watched.repository_id,
        enabled=True,
        created_by=watched.created_by,
        created_at=datetime.now(UTC),
        # Looked at long ago, so it comes second.
        looked_at=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(other)
    db.commit()
    host = _Host(RuntimeError(f"connection reset with {SECRET}"), ONE)

    _look(session_factory, host)

    assert _reload(db, watched).look_error == (
        "The branch could not be read, unexpectedly."
    )
    assert _reload(db, other).seen_commit == ONE


def test_a_private_repositorys_credential_is_opened_for_the_look_and_stored_nowhere(
    session_factory, db, watched
):
    """Decrypted here, handed to the look, and taken out of a refusal that
    quotes it before that is stored.
    """
    credential_id = uuid.uuid4()
    blob, version = KEYRING.encrypt(
        SECRET, credential_context(watched.workspace_id, credential_id)
    )
    db.add(
        SourceCredential(
            id=credential_id,
            workspace_id=watched.workspace_id,
            name="Deploy",
            host="github.com",
            username="",
            secret=blob,
            key_version=version,
        )
    )
    db.get(Repository, watched.repository_id).credential_id = credential_id
    db.commit()
    host = _Host(CloneFailed(f"Git said: bad credentials for {SECRET}"))

    _look(session_factory, host)

    schedule = _reload(db, watched)
    assert host.asked[0][2].secret == SECRET
    assert SECRET not in schedule.look_error
    assert schedule.look_error.startswith("Git said: bad credentials for")


def test_a_credential_that_cannot_be_read_stops_the_look_before_the_host_is_asked(
    session_factory, db, watched
):
    """Fail closed: never asked without the credential it was meant to use."""
    credential_id = uuid.uuid4()
    db.add(
        SourceCredential(
            id=credential_id,
            workspace_id=watched.workspace_id,
            name="Deploy",
            host="github.com",
            username="",
            secret=b"not something this keyring made",
            key_version=1,
        )
    )
    db.get(Repository, watched.repository_id).credential_id = credential_id
    db.commit()
    host = _Host()

    _look(session_factory, host)

    assert host.asked == []
    assert "can no longer be read" in _reload(db, watched).look_error


# --- a check, then a run -----------------------------------------------------------


def _waiting(session_factory, **changes) -> list:
    sent: list = []
    schedules.start_waiting(
        session_factory,
        SERVER_MODELS,
        lambda kind, record_id: sent.append((kind, record_id)),
        **changes,
    )
    return sent


def test_a_run_follows_the_check_of_the_new_commit_once_it_is_ready(
    session_factory, db, watched
):
    """The change starts a check, not a run. While the check is going,
    nothing more. When it is ready, a run of the tasks asked for starts on
    it, as the schedule's maker and marked as the schedule's; and only one.
    """
    _generates(db, watched)
    host = _Host(ONE, TWO)
    _look(session_factory, host)

    changed = _look(session_factory, host, minutes=16)
    (check,) = _checks(db)
    while_going = _waiting(session_factory)
    check.status = CheckStatus.READY
    db.commit()
    ready = _waiting(session_factory)
    again = _waiting(session_factory)

    run = db.scalars(select(Run)).one()
    schedule = _reload(db, watched)
    assert changed == [("check", check.id)]
    assert while_going == [] and again == []
    assert ready == [("run", run.id)]
    assert (run.environment_id, run.started_by, run.schedule_id) == (
        check.id,
        watched.created_by,
        watched.id,
    )
    assert run.settings["task_count"] == 2
    assert schedule.waiting_check_id is None
    assert (schedule.last_outcome, schedule.last_run_id) == ("started", run.id)


def test_no_run_follows_a_check_that_failed(session_factory, db, watched):
    """The new commit does not build. The schedule says so and waits for
    the next change.
    """
    _generates(db, watched)
    host = _Host(ONE, TWO)
    _look(session_factory, host)
    _look(session_factory, host, minutes=16)
    (check,) = _checks(db)
    check.status = CheckStatus.FAILED
    db.commit()

    sent = _waiting(session_factory)

    schedule = _reload(db, watched)
    assert sent == [] and db.scalars(select(Run)).all() == []
    assert schedule.waiting_check_id is None
    assert (schedule.last_outcome, schedule.last_detail) == (
        "refused",
        "The check of the new commit did not succeed, so no run was started.",
    )


def test_the_run_is_started_by_the_rules_a_person_is_held_to(
    session_factory, db, watched
):
    """At the spending limit when the check becomes ready: skipped, in the
    words a person is refused in, and its maker told (SCH-03).
    """
    _generates(db, watched)
    workspace = db.get(Workspace, watched.workspace_id)
    workspace.spending_limit, workspace.spending_limit_stops = Decimal("5"), True
    unit = Price(Decimal("1"), Decimal("1"))
    usage.record(db, workspace.id, usage.RUN, "author", "m", 5_000_000, 0, unit)
    db.commit()
    host = _Host(ONE, TWO)
    _look(session_factory, host)
    _look(session_factory, host, minutes=16)
    (check,) = _checks(db)
    check.status = CheckStatus.READY
    db.commit()

    sent = _waiting(session_factory, server_priced=(True, True))

    schedule = _reload(db, watched)
    assert sent == [] and db.scalars(select(Run)).all() == []
    assert schedule.last_outcome == "skipped"
    assert "reached the workspace's spending limit" in schedule.last_detail
    assert [
        n.kind
        for n in db.scalars(
            select(Notification).where(Notification.kind == "schedule_skipped")
        )
    ] == ["schedule_skipped"]


def test_a_change_while_the_last_run_is_still_going_is_skipped(
    session_factory, db, watched
):
    """SCH-04. Never a second copy: no check and no run for this change."""
    _generates(db, watched)
    host = _Host(ONE, TWO, THREE)
    _look(session_factory, host)
    _look(session_factory, host, minutes=16)
    (check,) = _checks(db)
    check.status = CheckStatus.READY
    db.commit()
    _waiting(session_factory)

    sent = _look(session_factory, host, minutes=32)

    schedule = _reload(db, watched)
    assert sent == [] and _checks(db) == []
    assert (schedule.last_outcome, schedule.last_detail) == (
        "skipped",
        "The run it started last time is still going.",
    )
    # The change was seen: it is not started later by surprise.
    assert schedule.seen_commit == THREE


# --- whose work it is --------------------------------------------------------------


def test_a_change_after_its_maker_left_pauses_the_schedule(
    session_factory, db, watched
):
    """SCH-05. It starts nothing, is switched off with the reason, and is
    not looked at again.
    """
    host = _Host(ONE, TWO)
    _look(session_factory, host)
    db.delete(db.scalars(select(Membership)).one())
    db.commit()

    sent = _look(session_factory, host, minutes=16)
    later = _look(session_factory, host, minutes=32)

    schedule = _reload(db, watched)
    assert sent == [] and later == [] and _checks(db) == []
    assert schedule.enabled is False
    assert "can no longer start work" in schedule.paused_reason
    assert len(host.asked) == 2


def test_a_repository_already_being_checked_is_not_checked_twice(
    session_factory, db, watched
):
    """Someone started a check by hand. The re-check is skipped; a schedule
    that generates waits for that check instead of starting another.
    """
    host = _Host(ONE, TWO)
    _look(session_factory, host)
    going = Environment(
        workspace_id=watched.workspace_id,
        repository_id=watched.repository_id,
        status=CheckStatus.RUNNING,
        queued_at=datetime.now(UTC),
    )
    db.add(going)
    db.commit()

    sent = _look(session_factory, host, minutes=16)

    schedule = _reload(db, watched)
    assert sent == [] and _checks(db) == []
    assert (schedule.last_outcome, schedule.last_detail) == (
        "skipped",
        "shop is already being checked.",
    )

    _generates(db, schedule)
    schedule.seen_commit = ONE
    schedule.looked_at = None
    db.commit()
    sent = _look(session_factory, _Host(THREE), minutes=16)

    schedule = _reload(db, watched)
    assert sent == [] and _checks(db) == []
    assert schedule.waiting_check_id == going.id
