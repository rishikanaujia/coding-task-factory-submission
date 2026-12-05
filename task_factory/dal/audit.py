"""The audit log: the one place its entries are written
(docs/PLATFORM_SLICES.md, P14).

An entry says who did what in a workspace, to what, and when. `record` is
called inside the transaction that makes the change and does not commit:
the change and its entry are stored together or not at all. A change that
is refused, or that fails, leaves no entry.

Entries are never changed and never removed through the product. There is
no function here that updates one, and a trigger on the table refuses an
update or a delete from anywhere. `delete_expired` is the one exception,
for retention, and only when whoever runs the server has set a period.

An entry never holds a secret. Its facts come from a fixed list for each
action (`ACTIONS`), and a fact that is not on the list is an error, so
nothing a request sent can be copied into the log as it came. Names (a
task's title, a model's name) are stored as they were, to be shown as text.

This module is used by the API and by the starting rules alike, so a start
made by a schedule is recorded by the same code as a person's.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import AuditEntry, User

RUNS, EVALUATIONS, REVIEW, EXPORTS, SETTINGS = (
    "runs",
    "evaluations",
    "review",
    "exports",
    "settings",
)
# In the order the filter offers them.
KINDS = (RUNS, EVALUATIONS, REVIEW, EXPORTS, SETTINGS)

# Every action there is: its kind, and the facts an entry of it may hold.
ACTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "run.started": (RUNS, ("task_count",)),
    "run.stopped": (RUNS, ()),
    "repository.added": (RUNS, ()),
    "repository.changed": (RUNS, ("changed",)),
    "repository.removed": (RUNS, ()),
    "check.started": (RUNS, ()),
    "evaluation.started": (EVALUATIONS, ("models", "attempts")),
    "evaluation.stopped": (EVALUATIONS, ()),
    "task.approved": (REVIEW, ("revision",)),
    "task.rejected": (REVIEW, ("revision",)),
    "task.edit_submitted": (REVIEW, ("revision",)),
    "task.revision_restored": (REVIEW, ("revision",)),
    "task_set.created": (REVIEW, ("tasks",)),
    "task_set.changed": (REVIEW, ("changed",)),
    "task_set.tasks_added": (REVIEW, ("tasks",)),
    "task_set.task_removed": (REVIEW, ("task",)),
    "task_set.frozen": (REVIEW, ("version", "tasks")),
    "task_set.removed": (REVIEW, ()),
    "export.task": (EXPORTS, ("format", "left_out")),
    "export.tasks": (EXPORTS, ("tasks", "format", "left_out")),
    "export.version": (EXPORTS, ("version", "format", "left_out")),
    "export.comparison": (EXPORTS, ()),
    "export.audit_log": (EXPORTS, ("entries",)),
    "member.invited": (SETTINGS, ("role",)),
    "invitation.revoked": (SETTINGS, ()),
    "member.joined": (SETTINGS, ("role",)),
    "member.role_changed": (SETTINGS, ("role",)),
    "member.removed": (SETTINGS, ()),
    "model.saved": (SETTINGS, ("priced",)),
    "model.changed": (SETTINGS, ("changed",)),
    "model.key_replaced": (SETTINGS, ()),
    "model.removed": (SETTINGS, ()),
    "model.defaults_changed": (SETTINGS, ("author", "designer")),
    "credential.saved": (SETTINGS, ("host",)),
    "credential.changed": (SETTINGS, ("changed",)),
    "credential.secret_replaced": (SETTINGS, ()),
    "credential.removed": (SETTINGS, ()),
    "defaults.saved": (SETTINGS, ()),
    "defaults.reset": (SETTINGS, ()),
    "spending_limit.changed": (SETTINGS, ("limit", "stops")),
    "sandbox_limits.saved": (
        SETTINGS,
        ("time_limit_minutes", "memory_gb", "cpus", "python_versions"),
    ),
    "sandbox_limits.reset": (SETTINGS, ()),
    "export_settings.saved": (SETTINGS, ("changed",)),
    "export_settings.reset": (SETTINGS, ()),
    "token.created": (SETTINGS, ("level", "expires")),
    "token.revoked": (SETTINGS, ("owner",)),
    "token_rules.changed": (SETTINGS, ("changed",)),
    "schedule.created": (SETTINGS, ("kind", "trigger")),
    "schedule.changed": (SETTINGS, ("changed",)),
    "schedule.switched": (SETTINGS, ("on",)),
    "schedule.removed": (SETTINGS, ()),
}


def _count(facts: dict, key: str, one: str, many: str) -> str:
    number = facts.get(key)
    if not isinstance(number, int) or isinstance(number, bool):
        return many
    return f"{number} {one if number == 1 else many}"


def _listed(facts: dict, key: str = "changed") -> str:
    items = facts.get(key)
    if not isinstance(items, list) or not items:
        return "its settings"
    return ", ".join(str(item) for item in items)


_FORMATS = {
    "packages": "task packages",
    "swe-bench": "SWE-bench style records",
    "harbor": "Harbor tasks",
}


def _without(facts: dict) -> str:
    """ ", without the reference patch" for a download that left parts out."""
    parts = facts.get("left_out")
    if not isinstance(parts, list) or not parts:
        return ""
    return ", without the " + " and the ".join(str(part) for part in parts)


def _format(facts: dict) -> str:
    return _FORMATS.get(str(facts.get("format")), "files")


# What each action is called. Built by code from an entry's own facts.
_WORDS = {
    "run.started": lambda f: (
        f"Started a run of {_count(f, 'task_count', 'task', 'tasks')}"
    ),
    "run.stopped": lambda f: "Stopped a run",
    "repository.added": lambda f: "Added a repository",
    "repository.changed": lambda f: f"Changed a repository's {_listed(f)}",
    "repository.removed": lambda f: "Removed a repository",
    "check.started": lambda f: "Started an environment check",
    "evaluation.started": lambda f: (
        f"Started an evaluation of {_count(f, 'models', 'model', 'models')}"
    ),
    "evaluation.stopped": lambda f: "Stopped an evaluation",
    "task.approved": lambda f: f"Approved revision {f.get('revision')} of a task",
    "task.rejected": lambda f: (
        f"Rejected revision {f.get('revision')} of a task in review"
    ),
    "task.edit_submitted": lambda f: (
        f"Submitted an edit of revision {f.get('revision')} of a task"
    ),
    "task.revision_restored": lambda f: (
        f"Restored revision {f.get('revision')} of a task"
    ),
    "task_set.created": lambda f: (
        f"Created a task set with {_count(f, 'tasks', 'task', 'tasks')}"
    ),
    "task_set.changed": lambda f: f"Changed a task set's {_listed(f)}",
    "task_set.tasks_added": lambda f: (
        f"Added {_count(f, 'tasks', 'task', 'tasks')} to a task set"
    ),
    "task_set.task_removed": lambda f: (
        f"Took the task {f.get('task') or 'that is gone'} out of a task set"
    ),
    "task_set.frozen": lambda f: (
        f"Froze version {f.get('version')} of a task set, with "
        f"{_count(f, 'tasks', 'task', 'tasks')}"
    ),
    "task_set.removed": lambda f: "Removed a task set",
    "export.task": lambda f: f"Downloaded a task as {_format(f)}{_without(f)}",
    "export.tasks": lambda f: (
        f"Downloaded {_count(f, 'tasks', 'task', 'tasks')} as {_format(f)}{_without(f)}"
    ),
    "export.version": lambda f: (
        f"Downloaded version {f.get('version')} of a task set as "
        f"{_format(f)}{_without(f)}"
    ),
    "export.comparison": lambda f: "Downloaded a comparison of two evaluations",
    "export.audit_log": lambda f: (
        f"Downloaded the audit log ({_count(f, 'entries', 'entry', 'entries')})"
    ),
    "member.invited": lambda f: f"Invited someone as {f.get('role')}",
    "invitation.revoked": lambda f: "Revoked an invitation",
    "member.joined": lambda f: f"Joined the workspace as {f.get('role')}",
    "member.role_changed": lambda f: f"Made a member {f.get('role')}",
    "member.removed": lambda f: "Removed a member",
    "model.saved": lambda f: (
        "Saved a model" + (" with a price" if f.get("priced") else " without a price")
    ),
    "model.changed": lambda f: f"Changed a model's {_listed(f)}",
    "model.key_replaced": lambda f: "Replaced a model's key",
    "model.removed": lambda f: "Removed a model",
    "model.defaults_changed": lambda f: (
        f"Set the default models: {f.get('author')} for writing, "
        f"{f.get('designer')} for designing"
    ),
    "credential.saved": lambda f: f"Saved a source credential for {f.get('host')}",
    "credential.changed": lambda f: f"Changed a source credential's {_listed(f)}",
    "credential.secret_replaced": lambda f: "Replaced a source credential's secret",
    "credential.removed": lambda f: "Removed a source credential",
    "defaults.saved": lambda f: "Saved the generation defaults",
    "defaults.reset": lambda f: "Reset the generation defaults to the recommended ones",
    "spending_limit.changed": lambda f: (
        "Removed the monthly spending limit"
        if f.get("limit") is None
        else f"Set the monthly spending limit to {f.get('limit')}, "
        + (
            "stopping new work when it is reached"
            if f.get("stops")
            else "without stopping work"
        )
    ),
    "sandbox_limits.saved": lambda f: (
        f"Set the sandbox limits: {f.get('time_limit_minutes')} minutes, "
        f"{f.get('memory_gb')} GB, {_count(f, 'cpus', 'core', 'cores')}, Python "
        f"{_listed(f, 'python_versions')}"
    ),
    "sandbox_limits.reset": lambda f: (
        "Reset the sandbox limits to the recommended ones"
    ),
    "export_settings.saved": lambda f: f"Changed the export settings: {_listed(f)}",
    "export_settings.reset": lambda f: (
        "Reset the export settings to the recommended ones"
    ),
    "token.created": lambda f: (
        f"Created an API token with {f.get('level')} access, ending {f.get('expires')}"
    ),
    "token.revoked": lambda f: f"Revoked an API token ({f.get('owner')})",
    "token_rules.changed": lambda f: f"Changed the API token rules: {_listed(f)}",
    "schedule.created": lambda f: (
        "Made a schedule that watches a branch"
        if f.get("trigger") == "branch"
        else "Made a schedule with a timetable"
    ),
    "schedule.changed": lambda f: f"Changed a schedule's {_listed(f)}",
    "schedule.switched": lambda f: (
        "Switched a schedule on" if f.get("on") else "Switched a schedule off"
    ),
    "schedule.removed": lambda f: "Removed a schedule",
}


def describe(action: str, facts: dict | None) -> str:
    """What an entry says was done, in words. Built here from the entry's
    own stored facts, so the page and the download say the same thing. An
    action this version does not know is shown by its code, never hidden.
    """
    words = _WORDS.get(action)
    return words(facts or {}) if words else action


# The longest text a fact may be. A fact is a word or a number, not prose.
FACT_CHARS = 200


def _fact(value: Any) -> Any:
    """A fact as it is stored: a short text, a number, a truth value, none,
    or a short list of short texts. Anything else is a programming error.
    """
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, str):
        return value[:FACT_CHARS]
    if isinstance(value, list | tuple) and all(isinstance(v, str) for v in value):
        return [v[:FACT_CHARS] for v in value][:20]
    raise TypeError(f"not a fact an audit entry can hold: {type(value).__name__}")


def record(
    db: DbSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID | None,
    action: str,
    target: tuple[str, uuid.UUID | None, str] | None = None,
    *,
    token_name: str | None = None,
    schedule_name: str | None = None,
    at: datetime | None = None,
    **facts: Any,
) -> None:
    """Write one entry: this person did this, to this. Does not commit.

    `target` is (type, id, name as it is now). Raises for an action or a
    fact that is not in `ACTIONS`: fail closed, so that nothing reaches the
    log that was not meant to.
    """
    if action not in ACTIONS:
        raise ValueError(f"not an action the audit log knows: {action}")
    kind, allowed = ACTIONS[action]
    unknown = set(facts) - set(allowed)
    if unknown:
        raise ValueError(f"{action} may not hold: {', '.join(sorted(unknown))}")
    name = (
        db.scalar(select(User.name).where(User.id == user_id)) if user_id else None
    ) or (db.scalar(select(User.email).where(User.id == user_id)) if user_id else None)
    target_type, target_id, target_name = target or (None, None, "")
    db.add(
        AuditEntry(
            workspace_id=workspace_id,
            at=at or datetime.now(UTC),
            user_id=user_id,
            user_name=(name or "Someone who is no longer known")[:320],
            token_name=token_name[:100] if token_name else None,
            schedule_name=schedule_name[:200] if schedule_name else None,
            action=action,
            kind=kind,
            target_type=target_type,
            target_id=target_id,
            target_name=(target_name or "")[:500],
            facts={key: _fact(value) for key, value in facts.items()},
        )
    )


def delete_expired(db: DbSession, days: int | None, now: datetime | None = None) -> int:
    """Remove the entries older than `days`, for retention (DAT-03). With no
    period set, removes nothing: entries are kept. Returns how many went.
    Does not commit.

    The only deletion of entries there is. It says so to the database for
    this transaction, which is what lets the table's trigger allow it.
    """
    if not days or days < 1:
        return 0
    before = (now or datetime.now(UTC)) - timedelta(days=days)
    db.execute(text("SET LOCAL task_factory.audit_retention = 'on'"))
    try:
        result = db.execute(
            delete(AuditEntry).where(AuditEntry.at < before).returning(AuditEntry.id)
        )
        return len(result.all())
    finally:
        db.execute(text("SET LOCAL task_factory.audit_retention = 'off'"))


def retention_days(env) -> int | None:
    """How long audit entries are kept (`AUDIT_RETENTION_DAYS`), or None to
    keep them for as long as the workspace exists. Raises `ValueError` for
    anything that is not a whole number of days of at least one: a period
    that cannot be read must not be taken as "keep nothing" or "keep all".
    """
    text = (env.get("AUDIT_RETENTION_DAYS") or "").strip()
    if not text:
        return None
    days = int(text)
    if days < 1:
        raise ValueError("AUDIT_RETENTION_DAYS must be at least 1")
    return days
