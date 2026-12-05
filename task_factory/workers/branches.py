"""Looking at the branches that schedules watch
(docs/PLATFORM_SLICES.md, P13).

A schedule can start when a repository's branch gets a new commit. Nothing
tells the product that this has happened, so a worker asks: every fifteen
minutes it asks each watched repository's host for the branch's newest
commit, without cloning, and compares the answer with the commit the
schedule saw last.

- The first look only records the commit. Making a schedule starts nothing.
- Several commits between two looks are one change.
- A change starts at most once: the commit seen is moved forward under a
  lock on the schedule, in the transaction that starts its work, and the
  comparison is made under that lock. Two workers that look at the same
  moment therefore start one piece of work.
- A host that cannot be asked starts nothing. Why is recorded on the
  schedule, in words that hold no secret, and it is asked again next time.

Asking is held to the rules a clone is held to (`utils/git_address.py`): the
address is checked again, and a credential is decrypted only here, for this
one question, after it has been checked against the host.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal import schedules
from task_factory.dal.models import Repository, Schedule
from task_factory.utils.crypto import Keyring
from task_factory.utils.git_address import (
    AddressRefused,
    CloneFailed,
    GitCredential,
    remote_commit,
    scrub,
)
from task_factory.workers.cloning import open_credential, stored_credential

logger = logging.getLogger(__name__)

# The most of a failed look's reason that is kept. One line explains it.
ERROR_CHARS = 500

# Ask a host for the newest commit of a branch: (address, ref, credential).
Look = Callable[[str, str | None, GitCredential | None], str]


@dataclass(frozen=True)
class BranchDeps:
    """What looking at branches needs from outside this module."""

    look: Look = remote_commit
    keyring: Keyring = Keyring()


def _due(
    db: DbSession, now: datetime, seen: set[uuid.UUID]
) -> tuple[Schedule, Repository] | None:
    found = db.execute(
        select(Schedule, Repository)
        .join(Repository, Repository.id == Schedule.repository_id)
        .where(
            Schedule.trigger == schedules.BRANCH,
            Schedule.enabled.is_(True),
            or_(
                Schedule.looked_at.is_(None),
                Schedule.looked_at <= now - schedules.LOOK_EVERY,
            ),
            Schedule.id.notin_(seen),
        )
        .order_by(Schedule.looked_at.asc().nulls_first())
        .limit(1)
    ).first()
    return None if found is None else (found[0], found[1])


def look_due(
    factory: sessionmaker[DbSession],
    deps: BranchDeps,
    server_models: tuple[str | None, str | None],
    send: Callable[[str, uuid.UUID], None],
    now: datetime | None = None,
    server_priced: tuple[bool, bool] = (False, False),
) -> int:
    """Look at every watched branch that is due, and start the work of each
    that has changed. Returns how many were looked at.

    Never raises for a branch that cannot be read: that is recorded on its
    schedule, and the others are looked at.
    """
    looked = 0
    seen: set[uuid.UUID] = set()
    while True:
        moment = now or datetime.now(UTC)
        with factory() as db:
            due = _due(db, moment, seen)
            if due is None:
                return looked
            schedule, repository = due
            schedule_id = schedule.id
            address, ref = repository.address, repository.ref
            stored = stored_credential(repository.credential)
        seen.add(schedule_id)

        # The question itself, with no transaction open: it can take a
        # minute, and nothing should be held for that long.
        commit, problem = None, None
        credential: GitCredential | None = None
        try:
            credential = open_credential(stored, address, deps.keyring)
            commit = deps.look(address, ref, credential)
        except (AddressRefused, CloneFailed) as exc:
            problem = scrub(str(exc), credential).strip() or "It could not be read."
        except Exception:
            # A bug must not stop the other branches from being looked at.
            # Its text may hold anything, so it is logged and replaced.
            logger.exception("schedule %s: the look failed unexpectedly", schedule_id)
            problem = "The branch could not be read, unexpectedly."

        jobs = _record(
            factory, schedule_id, commit, problem, moment, server_models, server_priced
        )
        for kind, record_id in jobs:
            send(kind, record_id)
        looked += 1


def _record(
    factory: sessionmaker[DbSession],
    schedule_id: uuid.UUID,
    commit: str | None,
    problem: str | None,
    now: datetime,
    server_models: tuple[str | None, str | None],
    server_priced: tuple[bool, bool],
) -> list[tuple[str, uuid.UUID]]:
    """Store what a look found, and start the schedule's work if the branch
    has changed. One transaction, under a lock on the schedule.
    """
    with factory() as db:
        schedule = db.scalar(
            select(Schedule)
            .where(
                Schedule.id == schedule_id,
                Schedule.trigger == schedules.BRANCH,
                Schedule.enabled.is_(True),
            )
            .with_for_update()
        )
        if schedule is None:
            # Deleted or switched off while the host was being asked.
            return []
        schedule.looked_at = now
        jobs: list[tuple[str, uuid.UUID]] = []
        if problem is not None:
            schedule.look_error = problem[:ERROR_CHARS]
            logger.info("schedule %s: the branch could not be read", schedule_id)
        else:
            schedule.look_error = None
            # Compared here, under the lock: another worker that asked at
            # the same moment finds the commit already seen.
            if schedule.seen_commit is None:
                schedule.seen_commit = commit
            elif schedule.seen_commit != commit:
                schedule.seen_commit = commit
                result = schedules.start(
                    db, schedule, server_models, now, server_priced
                )
                jobs = result.jobs
                logger.info(
                    "schedule %s: the branch changed: %s (%s)",
                    schedule_id,
                    result.outcome,
                    result.detail,
                )
        db.commit()
        return jobs
