"""Notifications: the one place they are written
(docs/PLATFORM_SLICES.md, P6d).

The worker (when a run or an edit ends) and the API (when a member joins or
is removed) both record them, so what a notification says, who gets it and
the rule that it is written once live here. Each function is called inside
the transaction that records the event and does not commit: the event and
its notifications are stored together or not at all.

Text is built here from stored facts: a repository's name, a person's name,
counts. Nothing a model wrote is put in a notification. A link is a path
inside the application built from ids.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import mail
from task_factory.dal.models import (
    EditStatus,
    Evaluation,
    EvaluationResult,
    EvaluationStatus,
    Membership,
    Notification,
    NotificationPreference,
    Repository,
    Role,
    Run,
    RunStatus,
    Schedule,
    Task,
    TaskEdit,
    TaskSetVersionItem,
    TaskStatus,
    User,
    Workspace,
)

RUN_ENDED = "run_ended"
REVIEW_WAITING = "review_waiting"
EDIT_ENDED = "edit_ended"
MEMBER_JOINED = "member_joined"
MEMBER_LEFT = "member_left"
EVALUATION_ENDED = "evaluation_ended"
MODEL_WORSE = "model_worse"
SPEND_LIMIT = "spend_limit"
SCHEDULE_SKIPPED = "schedule_skipped"

# In the order the preferences are shown.
KINDS = (
    RUN_ENDED,
    EVALUATION_ENDED,
    MODEL_WORSE,
    REVIEW_WAITING,
    EDIT_ENDED,
    MEMBER_JOINED,
    MEMBER_LEFT,
    SPEND_LIMIT,
    SCHEDULE_SKIPPED,
)

# How long a notification is kept. Long enough to come back from a holiday
# to; short enough that the list stays a list of news.
KEEP_DAYS = 90

_ROLE_WORDS = {
    Role.OWNER: "an owner",
    Role.EDITOR: "an editor",
    Role.VIEWER: "a viewer",
}


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def notify(
    db: DbSession,
    workspace_id: uuid.UUID,
    user_ids: Iterable[uuid.UUID | None],
    kind: str,
    subject: str,
    title: str,
    body: str,
    link: str,
) -> int:
    """Tell each of these people once. Returns how many were told.

    Someone who switched this kind off is not told. Someone already told of
    this subject is not told again. Does not commit.
    """
    wanted = {user_id for user_id in user_ids if user_id is not None}
    if not wanted:
        return 0
    off = set(
        db.scalars(
            select(NotificationPreference.user_id).where(
                NotificationPreference.user_id.in_(wanted),
                NotificationPreference.kind == kind,
                NotificationPreference.in_app.is_(False),
            )
        )
    )
    # Only people who are in the workspace now.
    members = set(
        db.scalars(
            select(Membership.user_id).where(
                Membership.workspace_id == workspace_id,
                Membership.user_id.in_(wanted - off),
            )
        )
    )
    if not members:
        return 0
    # Set here, not left to the database: its default is the time the
    # transaction started, which ties for notifications written together.
    now = datetime.now(UTC)
    result = db.execute(
        insert(Notification)
        .values(
            [
                {
                    "id": uuid.uuid4(),
                    "workspace_id": workspace_id,
                    "user_id": user_id,
                    "kind": kind,
                    "subject": subject,
                    "title": title[:300],
                    "body": body[:500],
                    "link": link,
                    "created_at": now,
                }
                for user_id in sorted(members, key=str)
            ]
        )
        .on_conflict_do_nothing(index_elements=["user_id", "kind", "subject"])
        # Counted from what was written: the driver reports no row count
        # for an insert of several rows.
        .returning(Notification.user_id)
    )
    told = [row[0] for row in result.all()]
    _mail(db, workspace_id, told, kind, title[:300], body[:500], link)
    return len(told)


def _mail(
    db: DbSession,
    workspace_id: uuid.UUID,
    user_ids: list[uuid.UUID],
    kind: str,
    title: str,
    body: str,
    link: str,
) -> None:
    """Queue a mail of this notification for each person just told who chose
    email for this kind (NTF-03). In the same transaction as the
    notification: both or neither. A worker sends it within a minute.

    The words are the notification's own, built by code from stored facts.
    Email is off until a person switches it on.
    """
    if not user_ids:
        return
    wanted = db.execute(
        select(User.email)
        .join(NotificationPreference, NotificationPreference.user_id == User.id)
        .where(
            User.id.in_(user_ids),
            NotificationPreference.kind == kind,
            NotificationPreference.email.is_(True),
        )
    ).all()
    if not wanted:
        return
    workspace = db.scalar(select(Workspace.name).where(Workspace.id == workspace_id))
    text = (
        f"{title}\n\n{body}\n\nOpen it: {mail.LINK}\n\n"
        f"You are sent this because you chose email for this kind of "
        f"notification in {workspace}. Change what you are emailed: "
        f"{mail.ORIGIN}/notifications\n"
    )
    for (address,) in wanted:
        mail.queue(db, mail.NOTIFICATION, address, title, text, link_path=link)


def _with_role(db: DbSession, workspace_id: uuid.UUID, *roles: Role) -> set[uuid.UUID]:
    return set(
        db.scalars(
            select(Membership.user_id).where(
                Membership.workspace_id == workspace_id, Membership.role.in_(roles)
            )
        )
    )


def run_ended(db: DbSession, run_id: uuid.UUID) -> None:
    """A run has reached its end: tell whoever started it, and tell the
    people who review that tasks are waiting, if any were accepted.

    Call after the run's end has been written in this transaction. Safe to
    call again for the same run: nobody is told twice.
    """
    run = db.execute(
        select(
            Run.workspace_id,
            Run.status,
            Run.started_by,
            Run.failed_stage,
            Repository.name,
        )
        .join(Repository, Repository.id == Run.repository_id)
        .where(Run.id == run_id)
    ).one_or_none()
    if run is None or run.status not in (
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.STOPPED,
    ):
        return
    counts = dict(
        db.execute(
            select(Task.status, func.count())
            .where(Task.run_id == run_id)
            .group_by(Task.status)
        ).all()
    )
    accepted = counts.get(TaskStatus.ACCEPTED, 0)
    decided = accepted + counts.get(TaskStatus.REJECTED, 0)
    kept = f"{_plural(accepted, 'task', 'tasks')} accepted"
    if run.status is RunStatus.COMPLETED:
        title = (
            f"Run finished: {accepted} of {_plural(decided, 'task', 'tasks')} accepted"
        )
    elif run.status is RunStatus.STOPPED:
        title = f"Run stopped: {kept} before the stop"
    else:
        title = f"Run failed: {kept} before it failed"
    waiting = (
        f" {_plural(accepted, 'task is', 'tasks are')} waiting for review."
        if accepted
        else ""
    )
    link = f"/runs/{run_id}"
    notify(
        db,
        run.workspace_id,
        [run.started_by],
        RUN_ENDED,
        str(run_id),
        title,
        f"{run.name}.{waiting}",
        link,
    )
    if accepted:
        reviewers = _with_role(db, run.workspace_id, Role.OWNER, Role.EDITOR)
        notify(
            db,
            run.workspace_id,
            # Whoever started the run is told by the notification above.
            reviewers - {run.started_by},
            REVIEW_WAITING,
            str(run_id),
            f"{_plural(accepted, 'task is', 'tasks are')} waiting for review",
            f"From a run on {run.name}.",
            "/review",
        )


def edit_ended(db: DbSession, edit_id: uuid.UUID) -> None:
    """An edit has passed or failed: tell whoever made it. Call after the
    edit's end has been written in this transaction.
    """
    edit = db.execute(
        select(
            TaskEdit.workspace_id,
            TaskEdit.task_id,
            TaskEdit.status,
            TaskEdit.revision,
            TaskEdit.created_by,
            Task.position,
            Repository.name,
        )
        .join(Task, Task.id == TaskEdit.task_id)
        .join(Repository, Repository.id == Task.repository_id)
        .where(TaskEdit.id == edit_id)
    ).one_or_none()
    if edit is None or edit.status in (EditStatus.QUEUED, EditStatus.RUNNING):
        return
    if edit.status is EditStatus.VALID:
        title = f"Your edit passed and is now revision {edit.revision}"
        body = "The task awaits review again."
    elif edit.status is EditStatus.INVALID:
        title = "Your edit did not pass the checks"
        body = "The task is as it was. The edit's page shows which check failed."
    else:
        title = "Your edit could not be validated"
        body = "The task is as it was. The edit's page says why."
    notify(
        db,
        edit.workspace_id,
        [edit.created_by],
        EDIT_ENDED,
        str(edit_id),
        title,
        f"Task {edit.position} of a run on {edit.name}. {body}",
        f"/tasks/{edit.task_id}",
    )


def evaluation_ended(db: DbSession, evaluation_id: uuid.UUID) -> None:
    """An evaluation has reached its end: tell whoever started it. Call
    after its end has been written in this transaction.
    """
    row = db.execute(
        select(
            Evaluation.workspace_id,
            Evaluation.status,
            Evaluation.started_by,
            Evaluation.name,
            Evaluation.models,
        ).where(Evaluation.id == evaluation_id)
    ).one_or_none()
    if row is None or row.status not in (
        EvaluationStatus.COMPLETED,
        EvaluationStatus.FAILED,
        EvaluationStatus.STOPPED,
    ):
        return
    word = {
        EvaluationStatus.COMPLETED: "finished",
        EvaluationStatus.FAILED: "failed",
        EvaluationStatus.STOPPED: "was stopped",
    }[row.status]
    notify(
        db,
        row.workspace_id,
        [row.started_by],
        EVALUATION_ENDED,
        str(evaluation_id),
        f"Evaluation {word}: {row.name}",
        f"{_plural(len(row.models), 'model', 'models')}. The results are on its page.",
        f"/evaluations/{evaluation_id}",
    )
    if row.status is EvaluationStatus.COMPLETED:
        _models_that_got_worse(db, evaluation_id)


def _solved(db: DbSession, evaluation_id: uuid.UUID) -> dict[str, int]:
    """model key -> tasks it solved, by the rule of the results page: a task
    is solved if any attempt solved it.
    """
    return dict(
        db.execute(
            select(
                EvaluationResult.model_key,
                func.count(func.distinct(EvaluationResult.task_id)),
            )
            .where(
                EvaluationResult.evaluation_id == evaluation_id,
                EvaluationResult.outcome == "solved",
            )
            .group_by(EvaluationResult.model_key)
        ).all()
    )


def _models_that_got_worse(db: DbSession, evaluation_id: uuid.UUID) -> None:
    """A scheduled evaluation has completed: if a model solved fewer tasks
    than in the last completed evaluation of the same schedule and version,
    tell the people who asked to hear (NTF-02).

    It says what was measured: how many before and now. It does not say
    what that means; one task's difference can be chance, and the
    comparison it leads to says so.
    """
    evaluation = db.get(Evaluation, evaluation_id)
    if evaluation is None or evaluation.schedule_id is None:
        return
    before = db.scalar(
        select(Evaluation)
        .where(
            Evaluation.schedule_id == evaluation.schedule_id,
            # The same version, or the two cannot be compared.
            Evaluation.version_id == evaluation.version_id,
            Evaluation.status == EvaluationStatus.COMPLETED,
            Evaluation.id != evaluation.id,
            Evaluation.queued_at < evaluation.queued_at,
        )
        .order_by(Evaluation.queued_at.desc())
        .limit(1)
    )
    if before is None:
        return
    was, now = _solved(db, before.id), _solved(db, evaluation.id)
    earlier = {str(m.get("key")) for m in before.models if isinstance(m, dict)}
    tasks = db.scalar(
        select(func.count())
        .select_from(TaskSetVersionItem)
        .where(TaskSetVersionItem.version_id == evaluation.version_id)
    )
    maker = db.scalar(
        select(Schedule.created_by).where(Schedule.id == evaluation.schedule_id)
    )
    listeners = _with_role(db, evaluation.workspace_id, Role.OWNER, Role.EDITOR)
    for model in evaluation.models:
        if not isinstance(model, dict) or str(model.get("key")) not in earlier:
            continue
        key = str(model["key"])
        if now.get(key, 0) >= was.get(key, 0):
            continue
        notify(
            db,
            evaluation.workspace_id,
            listeners | {maker},
            MODEL_WORSE,
            f"{evaluation.id}:{key}",
            f"{model.get('name')} solved fewer tasks than last time",
            f"{evaluation.name}: solved {now.get(key, 0)} of {tasks}, down from "
            f"{was.get(key, 0)}.",
            f"/evaluations/compare?a={before.id}&b={evaluation.id}",
        )


def spend_at_limit(
    db: DbSession, workspace_id: uuid.UUID, month: str, reached: bool
) -> None:
    """Tell the owners that the month's model spend is near the workspace's
    limit, or has reached it: once a month each (STG-06).
    """
    stops = db.scalar(
        select(Workspace.spending_limit_stops).where(Workspace.id == workspace_id)
    )
    if reached:
        title = "This month's model spend has reached the limit"
        body = (
            "New runs and evaluations are refused until the limit is changed "
            "or the month ends. Work already going is not stopped."
            if stops
            else "Nothing is stopped: the limit is set to tell you, not to "
            "refuse new work."
        )
    else:
        title = "This month's model spend has passed 80% of the limit"
        body = (
            "New runs and evaluations will be refused once the limit is reached."
            if stops
            else "Nothing will be stopped when the limit is reached."
        )
    notify(
        db,
        workspace_id,
        _with_role(db, workspace_id, Role.OWNER),
        SPEND_LIMIT,
        f"{workspace_id}:{month}:{'reached' if reached else 'near'}",
        title,
        body,
        "/settings/usage",
    )


def schedule_skipped(db: DbSession, schedule: Schedule, month: str) -> None:
    """Tell a schedule's maker, once a month, that it was skipped because
    the spending limit has been reached (SCH-03).
    """
    notify(
        db,
        schedule.workspace_id,
        [schedule.created_by],
        SCHEDULE_SKIPPED,
        f"{schedule.id}:{month}",
        f"A schedule was skipped: {schedule.name}",
        "This month's model spend has reached the workspace's limit. It will "
        "be skipped until the limit is changed or the month ends.",
        "/schedules",
    )


def _name(db: DbSession, user_id: uuid.UUID) -> str:
    user = db.get(User, user_id)
    return (user.name or user.email) if user else "Someone"


def member_joined(
    db: DbSession, workspace_id: uuid.UUID, user_id: uuid.UUID, role: Role
) -> None:
    """Someone accepted an invitation: tell the owners, other than them."""
    notify(
        db,
        workspace_id,
        _with_role(db, workspace_id, Role.OWNER) - {user_id},
        MEMBER_JOINED,
        f"{user_id}:{datetime.now(UTC):%Y%m%d%H%M%S}",
        f"{_name(db, user_id)} joined the workspace",
        f"Accepted an invitation as {_ROLE_WORDS[role]}.",
        "/settings/members",
    )


def member_left(
    db: DbSession, workspace_id: uuid.UUID, user_id: uuid.UUID, removed_by: uuid.UUID
) -> None:
    """A member was removed: tell the owners, other than whoever did it and
    the person removed.
    """
    notify(
        db,
        workspace_id,
        _with_role(db, workspace_id, Role.OWNER) - {user_id, removed_by},
        MEMBER_LEFT,
        f"{user_id}:{datetime.now(UTC):%Y%m%d%H%M%S}",
        f"{_name(db, user_id)} was removed from the workspace",
        f"Removed by {_name(db, removed_by)}.",
        "/settings/members",
    )


def delete_old(db: DbSession, now: datetime | None = None) -> int:
    """Delete notifications older than `KEEP_DAYS`. Returns how many."""
    now = now or datetime.now(UTC)
    result = db.execute(
        delete(Notification).where(
            Notification.created_at < now - timedelta(days=KEEP_DAYS)
        )
    )
    db.commit()
    return result.rowcount or 0
