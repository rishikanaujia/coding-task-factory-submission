"""Tests for the audit log (docs/PLATFORM_SLICES.md, P14): what is recorded
and by whom, that nothing secret reaches it, that an entry cannot be changed
or removed, and reading and downloading it.

Each test does something through the API and reads the entries from the
database, as the next request would find them.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session as DbSession

from task_factory.dal import audit, schedules
from task_factory.dal.models import AuditEntry, Membership, Role
from task_factory.server import admin
from task_factory.server.routers import audit as audit_routes
from task_factory.server.tests.conftest import PASSWORD, add_member, sign_in_as
from task_factory.server.tests.test_credentials import _save as _save_credential
from task_factory.server.tests.test_evaluations import _frozen
from task_factory.server.tests.test_evaluations import _start as _start_evaluation
from task_factory.server.tests.test_members import NEW, _accept, _fresh, _invite
from task_factory.server.tests.test_runs import _repository
from task_factory.server.tests.test_runs import _start as _start_run
from task_factory.server.tests.test_schedules import (
    _evaluation_schedule,
    _recheck,
)
from task_factory.server.tests.test_schedules import _url as _schedules
from task_factory.server.tests.test_task_history import _submit
from task_factory.server.tests.test_task_sets import _freeze, _made
from task_factory.server.tests.test_tasks import _run, _task
from task_factory.server.tests.test_tokens import _make as _make_token
from task_factory.server.tests.test_tokens import _script

# Marked values, so that one found anywhere in the log is certainly a leak.
KEY = "sk-AUDIT-MARKED-model-key"
NEW_KEY = "sk-AUDIT-MARKED-replacement-key"
GIT_SECRET = "ghp-AUDIT-MARKED-access-token"
ENDPOINT = "https://api.example.com/v1"


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _log(db: DbSession, workspace=None) -> list[AuditEntry]:
    db.expire_all()
    query = select(AuditEntry).order_by(AuditEntry.at, AuditEntry.id)
    if workspace is not None:
        query = query.where(AuditEntry.workspace_id == workspace.id)
    return list(db.scalars(query))


def _said(db: DbSession, workspace=None) -> list[tuple[str, str]]:
    """Each entry as (its words, what it was done to)."""
    return [
        (audit.describe(e.action, e.facts), e.target_name) for e in _log(db, workspace)
    ]


def _model(client, owner, **changes):
    body = {"name": "Main model", "endpoint": ENDPOINT, "model": "model-a", "key": KEY}
    return client.post(f"{_base(owner)}/models", json={**body, **changes})


# --- what is recorded: runs and evaluations ----------------------------------------


def test_adding_checking_changing_and_removing_a_repository_are_recorded(
    signed_in, owner, db
):
    """STG-10. Adding is one entry, not two: the first check belongs to it.
    A change says which things changed. A save that changes nothing is not
    an act.
    """
    repository_id = _repository(signed_in, owner, db)
    url = f"{_base(owner)}/repositories/{repository_id}"

    signed_in.patch(url, json={"ref": "release"})
    signed_in.patch(url, json={"ref": "release"})
    signed_in.post(f"{url}/check", json={})
    signed_in.delete(url)

    assert _said(db) == [
        ("Added a repository", "itsdangerous"),
        ("Changed a repository's branch", "itsdangerous"),
        ("Started an environment check", "itsdangerous"),
        ("Removed a repository", "itsdangerous"),
    ]
    first = _log(db)[0]
    assert (first.user_id, first.user_name, first.kind) == (owner[0].id, "Ada", "runs")
    assert (first.target_type, str(first.target_id)) == ("repository", repository_id)
    assert first.token_name is None and first.schedule_name is None


def test_starting_and_stopping_a_run_and_an_evaluation_are_recorded(
    signed_in, owner, db
):
    """Each once. Asking to stop something that has already stopped changes
    nothing and is not recorded.
    """
    repository_id = _repository(signed_in, owner, db)
    set_id, _ = _frozen(signed_in, owner, db)
    run_id = _start_run(signed_in, owner, repository_id, task_count=4).json()["id"]
    evaluation_id = _start_evaluation(signed_in, owner, set_id).json()["id"]

    for _ in range(2):
        signed_in.post(f"{_base(owner)}/runs/{run_id}/stop")
        signed_in.post(f"{_base(owner)}/evaluations/{evaluation_id}/stop")

    said = [entry for entry in _said(db) if "repository" not in entry[0]]
    assert [s for s in said if "run" in s[0] or "evaluation" in s[0]] == [
        ("Started a run of 4 tasks", "itsdangerous"),
        ("Started an evaluation of 1 model", "Storefront benchmark"),
        ("Stopped a run", "itsdangerous"),
        ("Stopped an evaluation", "Storefront benchmark"),
    ]
    kinds = {e.action: e.kind for e in _log(db)}
    assert (kinds["run.started"], kinds["evaluation.stopped"]) == (
        "runs",
        "evaluations",
    )


def test_work_started_with_an_api_token_or_by_a_schedule_says_so(
    signed_in, owner, jobs, db
):
    """The person is the token's owner or the schedule's maker; what acted
    for them is named beside them.
    """
    repository_id = _repository(signed_in, owner, db)
    value = _make_token(signed_in, owner).json()["token"]
    _start_run(_script(signed_in, value), owner, repository_id)
    schedule_id = _recheck(signed_in, owner).json()["id"]

    signed_in.post(f"{_schedules(owner)}/{schedule_id}/run")

    by_action = {e.action: e for e in _log(db)}
    started = by_action["run.started"]
    assert (started.user_name, started.token_name) == ("Ada", "CI pipeline")
    checked = [e for e in _log(db) if e.action == "check.started"][-1]
    assert (checked.user_name, checked.schedule_name) == ("Ada", "Re-check")
    assert checked.token_name is None


def test_a_schedules_own_start_is_recorded_by_the_same_code(
    signed_in, owner, session_factory, db
):
    """A due schedule starts an evaluation with nobody signed in. It is in
    the log all the same, under its maker and its own name.
    """
    set_id, _ = _frozen(signed_in, owner, db)
    schedule_id = _evaluation_schedule(signed_in, owner, set_id).json()["id"]
    db.execute(text("UPDATE schedules SET next_run_at = now() - interval '1 minute'"))
    db.commit()

    schedules.run_due(session_factory, ("m", "m"), lambda kind, record_id: None)

    (entry,) = [e for e in _log(db) if e.action == "evaluation.started"]
    assert (entry.user_id, entry.schedule_name) == (owner[0].id, "Weekly benchmark")
    assert schedule_id


# --- what is recorded: review and exports ------------------------------------------


def test_review_decisions_edits_and_restores_are_recorded(signed_in, owner, db):
    """With the revision they were about. A rejection's note is not copied:
    it is prose, and stays with the review.
    """
    run = _run(db, owner[1])
    task = _task(db, run, 1, title="Add discounts")
    base = f"{_base(owner)}/tasks/{task.id}"

    signed_in.post(f"{base}/reject", json={"revision": 1, "note": "Too easy, see PR"})
    signed_in.post(f"{base}/approve", json={"revision": 1})
    edited = _submit(
        signed_in, owner[1], task, instruction="# Add discounts\n\nReworded.\n"
    )
    assert edited.status_code == 202, edited.text
    # Another task, edited once so that there is an earlier revision to
    # go back to.
    from task_factory.server.tests.test_task_sets import _edit

    other = _task(db, run, 2, title="Count items")
    _edit(db, other)
    restored = signed_in.post(f"{_base(owner)}/tasks/{other.id}/revisions/1/restore")
    assert restored.status_code in (200, 201), restored.text

    assert _said(db) == [
        ("Rejected revision 1 of a task in review", "Add discounts"),
        ("Approved revision 1 of a task", "Add discounts"),
        ("Submitted an edit of revision 1 of a task", "Add discounts"),
        ("Restored revision 1 of a task", "Count items"),
    ]
    assert all("Too easy" not in str(e.facts) for e in _log(db))
    assert {e.kind for e in _log(db)} == {"review"}


def test_task_sets_are_recorded_from_made_to_frozen(signed_in, owner, db):
    """Made, added to, a task taken out, renamed, frozen; and one that was
    never frozen removed.
    """
    run = _run(db, owner[1])
    one, two, three = (_task(db, run, n, title=f"Task {n}") for n in (1, 2, 3))
    sets = f"{_base(owner)}/task-sets"
    set_id = _made(signed_in, owner, [one, two])

    signed_in.post(f"{sets}/{set_id}/tasks", json={"task_ids": [str(three.id)]})
    signed_in.delete(f"{sets}/{set_id}/tasks/{two.id}")
    signed_in.patch(f"{sets}/{set_id}", json={"name": "Renamed"})
    assert _freeze(signed_in, owner, set_id).status_code == 201
    other = _made(signed_in, owner, [], name="Scratch")
    signed_in.delete(f"{sets}/{other}")

    assert _said(db) == [
        ("Created a task set with 2 tasks", "Storefront benchmark"),
        ("Added 1 task to a task set", "Storefront benchmark"),
        ("Took the task Task 2 out of a task set", "Storefront benchmark"),
        ("Changed a task set's name", "Renamed"),
        ("Froze version 1 of a task set, with 2 tasks", "Renamed"),
        ("Created a task set with 0 tasks", "Scratch"),
        ("Removed a task set", "Scratch"),
    ]


def test_every_download_is_recorded_with_what_it_was(signed_in, owner, db):
    """One task, a selection, a frozen version in both formats, and a
    comparison. Reading a page is not recorded.
    """
    from task_factory.server.tests.test_swe_bench_export import _tasks

    one, two = _tasks(db, owner, {}, {})
    set_id = _made(signed_in, owner, [one, two])
    _freeze(signed_in, owner, set_id)
    before = len(_log(db))
    tasks = f"{_base(owner)}/tasks"
    version = f"{_base(owner)}/task-sets/{set_id}/versions/1/download"

    signed_in.get(f"{tasks}/{one.id}")
    signed_in.get(tasks)
    signed_in.get(f"{tasks}/{one.id}/package")
    signed_in.get(f"{tasks}/{one.id}/package", params={"format": "swe-bench"})
    signed_in.post(f"{tasks}/export", json={"task_ids": [str(one.id), str(two.id)]})
    signed_in.get(version)
    signed_in.get(version, params={"format": "swe-bench"})

    assert _said(db)[before:] == [
        ("Downloaded a task as task packages", "Task 1"),
        ("Downloaded a task as SWE-bench style records", "Task 1"),
        ("Downloaded 2 tasks as task packages", ""),
        ("Downloaded version 1 of a task set as task packages", "Storefront benchmark"),
        (
            "Downloaded version 1 of a task set as SWE-bench style records",
            "Storefront benchmark",
        ),
    ]
    assert {e.kind for e in _log(db)[before:]} == {"exports"}


# --- what is recorded: settings and access -----------------------------------------


def test_members_and_invitations_are_recorded(signed_in, owner, client, db):
    """Invited, revoked, invited again, joined (by the person who joined),
    made a viewer, removed. The person removed is still named afterwards.
    """
    first = _invite(signed_in, owner).json()
    signed_in.delete(f"{_base(owner)}/invitations/{first['id']}")
    token = _invite(signed_in, owner).json()["token"]
    joined = _accept(_fresh(client), token, name="Nadia", password=PASSWORD)
    assert joined.status_code == 200, joined.text
    nadia = db.scalar(select(Membership.user_id).where(Membership.role == Role.EDITOR))

    signed_in.patch(f"{_base(owner)}/members/{nadia}", json={"role": "viewer"})
    signed_in.delete(f"{_base(owner)}/members/{nadia}")

    assert _said(db) == [
        ("Invited someone as editor", NEW),
        ("Revoked an invitation", NEW),
        ("Invited someone as editor", NEW),
        ("Joined the workspace as editor", "Nadia"),
        ("Made a member viewer", "Nadia"),
        ("Removed a member", "Nadia"),
    ]
    by_action = {e.action: e for e in _log(db)}
    assert by_action["member.joined"].user_name == "Nadia"
    assert by_action["member.removed"].user_name == "Ada"
    # The link's secret is not in the log.
    assert token not in str([(e.facts, e.target_name) for e in _log(db)])


def test_models_credentials_and_the_settings_around_them_are_recorded(
    signed_in, owner, db
):
    """What happened, and which things changed by name. Each kind of
    change is told apart: a rename, a price, a key replaced.
    """
    model_id = _model(signed_in, owner, price_input="3", price_output="15").json()["id"]
    models = f"{_base(owner)}/models"
    signed_in.patch(f"{models}/{model_id}", json={"name": "Renamed", "key": NEW_KEY})
    signed_in.patch(
        f"{models}/{model_id}", json={"price_input": None, "price_output": None}
    )
    signed_in.put(
        f"{models}/defaults",
        json={"author_model_id": model_id, "designer_model_id": None},
    )
    signed_in.put(
        f"{models}/defaults", json={"author_model_id": None, "designer_model_id": None}
    )
    signed_in.delete(f"{models}/{model_id}")
    credential_id = _save_credential(signed_in, owner, secret=GIT_SECRET).json()["id"]
    credentials = f"{_base(owner)}/source-credentials/{credential_id}"
    signed_in.patch(credentials, json={"name": "Deploy key", "secret": GIT_SECRET})
    signed_in.delete(credentials)

    assert _said(db) == [
        ("Saved a model with a price", "Main model"),
        ("Changed a model's name", "Renamed"),
        ("Replaced a model's key", "Renamed"),
        ("Changed a model's price", "Renamed"),
        (
            "Set the default models: Renamed for writing, the server's model "
            "for designing",
            "",
        ),
        (
            "Set the default models: the server's model for writing, the "
            "server's model for designing",
            "",
        ),
        ("Removed a model", "Renamed"),
        ("Saved a source credential for github.com", "Acme read-only"),
        ("Changed a source credential's name", "Deploy key"),
        ("Replaced a source credential's secret", "Deploy key"),
        ("Removed a source credential", "Deploy key"),
    ]
    assert {e.kind for e in _log(db)} == {"settings"}


def test_limits_defaults_tokens_and_schedules_are_recorded(signed_in, owner, db):
    """The spending limit with what it was set to; the token rules with
    which changed; a token with what it may do, never its value.
    """
    from task_factory.utils.generation_defaults import RECOMMENDED

    base = _base(owner)
    signed_in.put(f"{base}/spending-limit", json={"limit": "50", "stops": True})
    signed_in.put(f"{base}/spending-limit", json={"limit": None, "stops": False})
    signed_in.put(f"{base}/generation-defaults", json=RECOMMENDED)
    signed_in.delete(f"{base}/generation-defaults")
    rules = {"max_days": 30, "members_may_create": True, "revoke_unused": True}
    signed_in.put(f"{base}/token-rules", json=rules)
    signed_in.put(f"{base}/token-rules", json=rules)
    made = _make_token(signed_in, owner).json()
    signed_in.delete(f"/api/v1/account/tokens/{made['id']}")
    schedule_id = _recheck(signed_in, owner).json()["id"]
    signed_in.patch(f"{_schedules(owner)}/{schedule_id}", json={"enabled": False})
    signed_in.patch(f"{_schedules(owner)}/{schedule_id}", json={"name": "Nightly"})
    signed_in.delete(f"{_schedules(owner)}/{schedule_id}")

    said = _said(db)
    expires = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    assert said == [
        (
            "Set the monthly spending limit to 50.00, stopping new work when "
            "it is reached",
            "",
        ),
        ("Removed the monthly spending limit", ""),
        ("Saved the generation defaults", ""),
        ("Reset the generation defaults to the recommended ones", ""),
        ("Changed the API token rules: longest lifetime", ""),
        (f"Created an API token with write access, ending {expires}", "CI pipeline"),
        ("Revoked an API token (their own)", "CI pipeline"),
        ("Made a schedule with a timetable", "Re-check"),
        ("Switched a schedule off", "Re-check"),
        ("Changed a schedule's name", "Nightly"),
        ("Removed a schedule", "Nightly"),
    ]
    assert made["token"] not in str([(e.facts, e.target_name) for e in _log(db)])


def test_an_owner_revoking_another_members_token_says_whose(
    signed_in, owner, client, db
):
    """Done by the owner, to a token that is not theirs."""
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    edith = sign_in_as(_fresh(client), "edith@example.com")
    made = _make_token(edith, owner, name="Hers").json()

    signed_in.delete(f"{_base(owner)}/tokens/{made['id']}")

    last = _log(db)[-1]
    assert audit.describe(last.action, last.facts) == (
        "Revoked an API token (another member's)"
    )
    assert (last.user_name, last.target_name) == ("Ada", "Hers")


# --- what is not recorded ----------------------------------------------------------


def test_a_request_that_is_refused_or_changes_nothing_leaves_no_entry(
    signed_in, owner, client, db
):
    """The log is of what was done. A viewer refused, a body that is not
    valid, a thing that is not there, a model that cannot be saved, a
    rename to a name that is taken: nothing.
    """
    _model(signed_in, owner)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    viewer = sign_in_as(_fresh(client), "vera@example.com")
    before = len(_log(db))
    base = _base(owner)

    assert (
        viewer.put(
            f"{base}/spending-limit", json={"limit": "5", "stops": True}
        ).status_code
        == 403
    )
    assert (
        signed_in.put(
            f"{base}/spending-limit", json={"limit": "-5", "stops": True}
        ).status_code
        == 422
    )
    assert signed_in.delete(f"{base}/models/{uuid.uuid4()}").status_code == 404
    assert _model(signed_in, owner).status_code == 409
    assert _model(signed_in, owner, name="Half", price_input="3").status_code == 422
    assert _start_run(signed_in, owner, str(uuid.uuid4())).status_code == 422

    assert len(_log(db)) == before


def test_no_secret_reaches_the_log(signed_in, owner, client, db):
    """Every route that takes a secret is called with a marked value. None
    of them, and no endpoint, is anywhere in any entry.
    """
    model_id = _model(signed_in, owner).json()["id"]
    signed_in.patch(
        f"{_base(owner)}/models/{model_id}", json={"key": NEW_KEY, "endpoint": ENDPOINT}
    )
    credential_id = _save_credential(signed_in, owner, secret=GIT_SECRET).json()["id"]
    signed_in.patch(
        f"{_base(owner)}/source-credentials/{credential_id}",
        json={"secret": GIT_SECRET + "-2"},
    )
    link = _invite(signed_in, owner).json()["token"]
    token = _make_token(signed_in, owner).json()["token"]
    _accept(_fresh(client), link, name="Nadia", password=PASSWORD)

    entries = _log(db)
    everything = " ".join(
        f"{e.action} {e.user_name} {e.token_name} {e.target_name} {e.facts}"
        for e in entries
    )
    assert len(entries) >= 7
    for secret in (KEY, NEW_KEY, GIT_SECRET, link, token, PASSWORD, "AUDIT-MARKED"):
        assert secret not in everything
    assert "api.example.com" not in everything


def test_a_fact_that_is_not_on_an_actions_list_cannot_be_recorded(db, owner):
    """Fail closed: nothing reaches the log that was not meant to. An
    action nobody declared is refused too.
    """
    with pytest.raises(ValueError, match="may not hold: key"):
        audit.record(db, owner[1].id, owner[0].id, "model.key_replaced", key=KEY)
    with pytest.raises(ValueError, match="not an action"):
        audit.record(db, owner[1].id, owner[0].id, "model.exploded")
    with pytest.raises(TypeError):
        audit.record(
            db, owner[1].id, owner[0].id, "spending_limit.changed", limit={"a": 1}
        )
    assert _log(db) == []


def test_every_action_has_its_words_and_an_unknown_one_is_shown_not_hidden():
    """The page and the download say the same thing, from one place."""
    assert set(audit._WORDS) == set(audit.ACTIONS)
    assert {kind for kind, _ in audit.ACTIONS.values()} == set(audit.KINDS)
    for action in audit.ACTIONS:
        assert audit.describe(action, {}).strip()
    assert audit.describe("something.new", {"a": 1}) == "something.new"


# --- it cannot be changed ----------------------------------------------------------


def _entry(db: DbSession, owner, at: datetime | None = None) -> None:
    audit.record(db, owner[1].id, owner[0].id, "defaults.saved", at=at)
    db.flush()


@pytest.mark.parametrize(
    "statement",
    [
        update(AuditEntry).values(user_name="Someone else"),
        delete(AuditEntry),
        text("TRUNCATE audit_entries"),
    ],
)
def test_the_database_refuses_to_change_or_remove_an_entry(db, owner, statement):
    """SEC-09. Not only the product: an update, a delete and a truncate of
    the table itself are each refused, whoever sends them.
    """
    _entry(db, owner)

    with pytest.raises(DBAPIError, match="cannot be changed or removed"):
        with db.begin_nested():
            db.execute(statement)

    (kept,) = _log(db)
    assert kept.user_name == "Ada"


def test_removing_a_person_does_not_touch_what_they_did(db, owner):
    """An entry names a person by a plain id and by their name as it was,
    so their account can go and the entry stays as it was written.
    """
    user_id = owner[0].id
    _entry(db, owner)
    db.execute(delete(Membership))
    db.execute(text("DELETE FROM users"))
    db.flush()

    (kept,) = _log(db)
    assert (kept.user_id, kept.user_name) == (user_id, "Ada")


def test_nothing_in_the_product_changes_or_removes_an_entry():
    """A scan of the source: the only statement that deletes entries is the
    one for retention, and nothing updates one.
    """
    root = Path(__file__).resolve().parents[2]
    found = []
    for path in root.rglob("*.py"):
        if "/tests/" in str(path):
            continue
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(
            r"(delete|update)\(\s*AuditEntry"
            r"|(DELETE FROM|UPDATE|TRUNCATE)\s+audit_entries",
            source,
        ):
            found.append((path.relative_to(root).as_posix(), match.group(0)))

    assert found == [("dal/audit.py", "delete(AuditEntry")]


def test_entries_are_kept_unless_a_retention_period_is_set(db, owner):
    """DAT-03. With no period, nothing is removed, however old. With one,
    only the entries older than it go, and the rest stay.
    """
    now = datetime.now(UTC)
    _entry(db, owner, now - timedelta(days=400))
    _entry(db, owner, now - timedelta(days=10))

    assert audit.delete_expired(db, None) == 0
    assert audit.delete_expired(db, 0) == 0
    assert len(_log(db)) == 2
    assert audit.delete_expired(db, 365) == 1

    (kept,) = _log(db)
    assert kept.at > now - timedelta(days=11)
    # The permission to delete ended with that call.
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(delete(AuditEntry))


def test_a_retention_period_that_cannot_be_read_stops_the_server():
    """Not taken as "keep nothing" or as "keep all"."""
    from task_factory.server.settings import Settings, SettingsError

    env = {"DATABASE_URL": "x", "REDIS_URL": "y", "APP_ORIGIN": "https://a.example"}

    assert Settings.from_env(env).audit_retention_days is None
    assert (
        Settings.from_env({**env, "AUDIT_RETENTION_DAYS": "90"}).audit_retention_days
        == 90
    )
    for bad in ("forever", "0", "-3", "1.5"):
        with pytest.raises(SettingsError, match="AUDIT_RETENTION_DAYS"):
            Settings.from_env({**env, "AUDIT_RETENTION_DAYS": bad})


# --- reading it --------------------------------------------------------------------


def _fill(db: DbSession, owner, count: int, action: str = "defaults.saved", **values):
    """Entries a minute apart, the newest last."""
    start = datetime.now(UTC) - timedelta(minutes=count)
    for n in range(count):
        audit.record(
            db,
            owner[1].id,
            values.get("user_id", owner[0].id),
            action,
            values.get("target"),
            token_name=values.get("token_name"),
            at=start + timedelta(minutes=n),
        )
    db.flush()


def _read(client, owner, **params):
    return client.get(f"{_base(owner)}/audit", params=params)


def test_the_log_is_read_newest_first_a_page_at_a_time(signed_in, owner, db):
    """Fifty at a time, with how many match and whether there are more. The
    next page starts after the last entry of this one, and none is shown
    twice or missed.
    """
    _fill(db, owner, 120)

    first = _read(signed_in, owner).json()
    second = _read(signed_in, owner, before=first["entries"][-1]["id"]).json()
    third = _read(signed_in, owner, before=second["entries"][-1]["id"]).json()

    pages = [first, second, third]
    assert [len(p["entries"]) for p in pages] == [50, 50, 20]
    assert [p["more"] for p in pages] == [True, True, False]
    assert {p["total"] for p in pages} == {120}
    ids = [e["id"] for p in pages for e in p["entries"]]
    assert len(set(ids)) == 120
    times = [e["at"] for p in pages for e in p["entries"]]
    assert times == sorted(times, reverse=True)
    assert first["first_at"] == times[-1]
    assert first["retention_days"] is None
    assert _read(signed_in, owner, before=str(uuid.uuid4())).status_code == 422


def test_an_entry_is_shown_in_words_with_who_and_what_it_was_done_to(
    signed_in, owner, db
):
    """Built from stored facts. It leads to what it was done to only while
    that exists; a thing that is gone is still named.
    """
    repository_id = _repository(signed_in, owner, db)
    _start_run(signed_in, owner, repository_id, task_count=2)

    started = _read(signed_in, owner).json()["entries"][0]
    signed_in.post(f"{_base(owner)}/runs/{started['target']['id']}/stop")
    signed_in.delete(f"{_base(owner)}/repositories/{repository_id}")
    after = {e["action"]: e for e in _read(signed_in, owner).json()["entries"]}

    assert started == {
        "id": started["id"],
        "at": started["at"],
        "user": {"id": str(owner[0].id), "name": "Ada"},
        "user_name": "Ada",
        "token_name": None,
        "schedule_name": None,
        "action": "run.started",
        "kind": "runs",
        "text": "Started a run of 2 tasks",
        "target": {
            "type": "run",
            "id": started["target"]["id"],
            "name": "itsdangerous",
            "exists": True,
        },
    }
    # The repository went, and its runs with it: still named, no longer led to.
    assert after["run.started"]["target"]["exists"] is False
    assert after["run.started"]["target"]["name"] == "itsdangerous"
    assert after["repository.removed"]["target"]["exists"] is False


def test_the_log_is_filtered_by_person_token_kind_and_period(
    signed_in, owner, client, db
):
    """Each filter alone, and together. The people offered are everyone in
    the log, also someone who has since left.
    """
    edith = add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    now = datetime.now(UTC)
    _fill(db, owner, 3)
    _fill(db, owner, 2, "run.stopped", user_id=edith.id)
    _fill(db, owner, 1, "run.started", token_name="CI pipeline")
    audit.record(
        db, owner[1].id, owner[0].id, "task.approved", at=now - timedelta(days=20)
    )
    db.execute(delete(Membership).where(Membership.user_id == edith.id))
    db.flush()
    today, long_ago = now.date().isoformat(), (now - timedelta(days=30)).date()

    def count(**params) -> int:
        return _read(signed_in, owner, **params).json()["total"]

    assert count() == 7
    assert count(user_id=str(edith.id)) == 2
    assert count(tokens=True) == 1
    assert count(kind="runs") == 3
    assert count(kind="review") == 1
    assert count(kind="settings", user_id=str(edith.id)) == 0
    assert count(since=today) == 6
    assert count(until=(now - timedelta(days=1)).date().isoformat()) == 1
    assert count(since=long_ago.isoformat(), until=today) == 7
    people = _read(signed_in, owner).json()["people"]
    assert sorted(p["name"] for p in people) == ["Ada", "edith@example.com"]
    assert _read(signed_in, owner, kind="everything").status_code == 422
    assert (
        _read(signed_in, owner, since=today, until=long_ago.isoformat()).json()[
            "error"
        ]["code"]
        == "invalid_period"
    )


# --- downloading it ----------------------------------------------------------------


def _rows(response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    return list(csv.reader(io.StringIO(response.text)))


def test_the_log_downloads_as_what_the_filters_match_and_records_itself(
    signed_in, owner, db
):
    """STG-10. A CSV, newest first, saved and never opened in place. The
    download is the next entry in the log.
    """
    _fill(db, owner, 2)
    _fill(db, owner, 1, "run.started", token_name="CI pipeline")
    url = f"{_base(owner)}/audit/download"

    everything = signed_in.get(url)
    runs = signed_in.get(url, params={"kind": "runs"})

    rows = _rows(everything)
    assert rows[0] == ["When (UTC)", "Who", "Through", "Kind", "Action", "On"]
    assert len(rows) == 4
    assert rows[1][1:5] == [
        "Ada",
        "API token: CI pipeline",
        "runs",
        "Started a run of tasks",
    ]
    assert len(_rows(runs)) == 2
    assert everything.headers["content-type"].startswith("text/csv")
    assert everything.headers["x-content-type-options"] == "nosniff"
    assert 'filename="audit-log.csv"' in everything.headers["content-disposition"]
    said = _said(db)
    assert said[-2:] == [
        ("Downloaded the audit log (3 entries)", ""),
        ("Downloaded the audit log (1 entry)", ""),
    ]


def test_a_name_that_begins_like_a_formula_is_written_as_text(signed_in, owner, db):
    """A task's title is model-written. A spreadsheet must show it, not
    run it.
    """
    run = _run(db, owner[1])
    task = _task(db, run, 1, title='=HYPERLINK("https://evil.example","x")')
    signed_in.post(f"{_base(owner)}/tasks/{task.id}/approve", json={"revision": 1})

    rows = _rows(signed_in.get(f"{_base(owner)}/audit/download"))

    assert rows[1][5] == '\'=HYPERLINK("https://evil.example","x")'


def test_a_download_too_large_to_hold_is_refused_not_cut_short(
    signed_in, owner, db, monkeypatch
):
    """It says how many there are and what to do, and records nothing."""
    monkeypatch.setattr(audit_routes, "DOWNLOAD_MAX", 3)
    _fill(db, owner, 4)

    response = signed_in.get(f"{_base(owner)}/audit/download")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "too_many_entries"
    assert "4 entries" in response.json()["error"]["message"]
    assert len(_log(db)) == 4


# --- who may -----------------------------------------------------------------------


def test_the_log_needs_a_session(client, owner):
    """Both routes answer 401 without one."""
    assert client.get(f"{_base(owner)}/audit").status_code == 401
    assert client.get(f"{_base(owner)}/audit/download").status_code == 401


@pytest.mark.parametrize("role", [Role.EDITOR, Role.VIEWER])
def test_the_log_is_the_owners_to_read(signed_in, owner, client, db, role):
    """Who did what is for whoever answers for the workspace. A refused
    read is not recorded either.
    """
    add_member(db, owner[1], "member@example.com", role)
    member = sign_in_as(_fresh(client), "member@example.com")

    assert member.get(f"{_base(owner)}/audit").status_code == 403
    assert member.get(f"{_base(owner)}/audit/download").status_code == 403
    assert _log(db) == []


def test_another_workspaces_log_does_not_exist_and_is_never_mixed_in(
    signed_in, owner, client, db
):
    """The same 404 as a workspace that is not there. Each workspace reads
    only its own entries, and a page marker from another's is refused.
    """
    _fill(db, owner, 3)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    bob = sign_in_as(_fresh(client), "bob@example.com")
    theirs = f"/api/v1/workspaces/{other[1].id}/audit"
    marker = str(_log(db)[0].id)

    assert bob.get(f"{_base(owner)}/audit").status_code == 404
    assert bob.get(f"{_base(owner)}/audit/download").status_code == 404
    body = bob.get(theirs).json()
    assert (body["entries"], body["total"], body["people"]) == ([], 0, [])
    assert bob.get(theirs, params={"before": marker}).status_code == 422
    assert len(_rows(bob.get(f"{theirs}/download"))) == 1
    # Bob's download is in Bob's log, not in Ada's.
    assert len(_log(db, owner[1])) == 3 and len(_log(db, other[1])) == 1


# --- every route that changes something is accounted for ---------------------------

# Each route that changes something in a workspace, and why it writes no
# entry of its own if it does not. A new route must be added here, which is
# what makes someone decide.
NOT_RECORDED = {
    ("POST", "/notifications/read"): "a person marking their own notifications read",
    ("POST", "/models/{model_id}/test"): "sends one small request; keeps nothing",
    ("POST", "/schedules/{schedule_id}/run"): "recorded by what it starts",
}
RECORDED = {
    ("POST", "/repositories"),
    ("PATCH", "/repositories/{repository_id}"),
    ("DELETE", "/repositories/{repository_id}"),
    ("POST", "/repositories/{repository_id}/check"),
    ("POST", "/runs"),
    ("POST", "/runs/{run_id}/stop"),
    ("POST", "/evaluations"),
    ("POST", "/evaluations/{evaluation_id}/stop"),
    ("POST", "/tasks/export"),
    ("POST", "/tasks/{task_id}/approve"),
    ("POST", "/tasks/{task_id}/reject"),
    ("POST", "/tasks/{task_id}/edits"),
    ("POST", "/tasks/{task_id}/revisions/{number}/restore"),
    ("POST", "/task-sets"),
    ("PATCH", "/task-sets/{set_id}"),
    ("DELETE", "/task-sets/{set_id}"),
    ("POST", "/task-sets/{set_id}/tasks"),
    ("DELETE", "/task-sets/{set_id}/tasks/{task_id}"),
    ("POST", "/task-sets/{set_id}/versions"),
    ("PATCH", "/members/{user_id}"),
    ("DELETE", "/members/{user_id}"),
    ("POST", "/invitations"),
    ("DELETE", "/invitations/{invitation_id}"),
    ("POST", "/models"),
    ("PATCH", "/models/{model_id}"),
    ("DELETE", "/models/{model_id}"),
    ("PUT", "/models/defaults"),
    ("POST", "/source-credentials"),
    ("PATCH", "/source-credentials/{credential_id}"),
    ("DELETE", "/source-credentials/{credential_id}"),
    ("PUT", "/generation-defaults"),
    ("DELETE", "/generation-defaults"),
    ("PUT", "/spending-limit"),
    ("PUT", "/sandbox-limits"),
    ("DELETE", "/sandbox-limits"),
    ("PUT", "/export-settings"),
    ("DELETE", "/export-settings"),
    ("DELETE", "/tokens/{token_id}"),
    ("PUT", "/token-rules"),
    ("POST", "/schedules"),
    ("PATCH", "/schedules/{schedule_id}"),
    ("DELETE", "/schedules/{schedule_id}"),
}


def test_every_route_that_changes_a_workspace_is_recorded_or_says_why_not(client):
    """A scan of the API: each route under a workspace that is not a read
    is either recorded or listed with the reason it is not. Adding a route
    without deciding fails here.
    """
    prefix = "/api/v1/workspaces/{workspace_id}"
    changing = {
        (method.upper(), path.removeprefix(prefix))
        for path, methods in client.app.openapi()["paths"].items()
        if path.startswith(prefix)
        for method in methods
        if method.upper() not in ("GET", "HEAD", "OPTIONS")
    }

    assert changing == RECORDED | set(NOT_RECORDED)
    assert not RECORDED & set(NOT_RECORDED)
