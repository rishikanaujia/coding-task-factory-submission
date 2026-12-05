"""A migration that moves data is tested on data.

The schema test proves the migrations build the right tables. It says nothing
about rows that existed before a migration ran, so a migration that carries
rows over is run here against a database that has such rows: a throwaway one,
created for the test and dropped after it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from task_factory.dal.session import make_engine


@pytest.fixture
def scratch(engine: Engine) -> Iterator[tuple[Engine, Config]]:
    """An empty database of its own, and the migrations pointed at it."""
    name = f"tf_migration_{uuid.uuid4().hex[:12]}"
    admin = engine.execution_options(isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = engine.url.set(database=name)
    config = Config("alembic.ini")
    # The password is masked when a URL is printed, so render it in full.
    config.set_main_option(
        "sqlalchemy.url", make_url(url).render_as_string(hide_password=False)
    )
    scratch_engine = make_engine(url.render_as_string(hide_password=False))
    try:
        yield scratch_engine, config
    finally:
        scratch_engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))


PACKAGE = {"instruction.md": "Add discounts.\n", "solution/patch.diff": "+b\n"}


def _before_review(connection) -> dict[str, uuid.UUID]:
    """A workspace with one run and tasks in every state, as slice P4 left
    them: the package on the task.
    """
    ids = {name: uuid.uuid4() for name in ("ws", "repo", "env", "run")}
    connection.execute(
        text("INSERT INTO workspaces (id, name, slug) VALUES (:ws, 'Acme', 'acme')"),
        ids,
    )
    connection.execute(
        text(
            "INSERT INTO repositories (id, workspace_id, name, address) "
            "VALUES (:repo, :ws, 'shop', 'https://github.com/acme/shop')"
        ),
        ids,
    )
    connection.execute(
        text(
            "INSERT INTO environments (id, workspace_id, repository_id, status) "
            "VALUES (:env, :ws, :repo, 'ready')"
        ),
        ids,
    )
    connection.execute(
        text(
            "INSERT INTO runs (id, workspace_id, repository_id, environment_id, "
            "status, settings) VALUES (:run, :ws, :repo, :env, 'completed', '{}')"
        ),
        ids,
    )
    tasks = {
        "accepted": ("accepted", json.dumps(PACKAGE), "2026-11-28T10:00:00Z"),
        "rejected": ("rejected", None, "2026-11-28T10:01:00Z"),
        "skipped": ("skipped", None, None),
    }
    for position, (name, (status, package, finished)) in enumerate(
        tasks.items(), start=1
    ):
        ids[name] = uuid.uuid4()
        connection.execute(
            text(
                "INSERT INTO tasks (id, workspace_id, run_id, repository_id, "
                "position, slug, title, type, size, area, spec, status, package, "
                "finished_at) VALUES (:id, :ws, :run, :repo, :position, 'x', "
                ":title, 'feature', 'small', 'a', '{}', :status, "
                "CAST(:package AS JSONB), :finished)"
            ),
            {
                **ids,
                "id": ids[name],
                "position": position,
                "title": name,
                "status": status,
                "package": package,
                "finished": finished,
            },
        )
    return ids


def test_tasks_from_before_review_get_a_first_revision_and_await_review(scratch):
    """Migration 0006. An accepted task's package becomes its revision 1,
    dated when the task was accepted, and the task awaits review. A task the
    checks did not accept gets no revision and no review status.
    """
    engine, config = scratch
    command.upgrade(config, "0005")
    with engine.begin() as connection:
        ids = _before_review(connection)

    command.upgrade(config, "0006")

    with engine.connect() as connection:
        tasks = {
            row.title: row
            for row in connection.execute(
                text("SELECT title, current_revision, review_status FROM tasks")
            )
        }
        revisions = connection.execute(
            text(
                "SELECT task_id, workspace_id, number, origin, package, created_by, "
                "created_at FROM task_revisions"
            )
        ).all()
        columns = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'tasks'"
                )
            )
        }

    assert (tasks["accepted"].current_revision, tasks["accepted"].review_status) == (
        1,
        "awaiting",
    )
    for other in ("rejected", "skipped"):
        assert (tasks[other].current_revision, tasks[other].review_status) == (
            None,
            None,
        )
    (revision,) = revisions
    assert (revision.task_id, revision.workspace_id) == (ids["accepted"], ids["ws"])
    assert (revision.number, revision.origin, revision.created_by) == (
        1,
        "generated",
        None,
    )
    assert revision.package == PACKAGE
    assert revision.created_at.isoformat().startswith("2026-11-28T10:00:00")
    assert "package" not in columns


def test_going_back_puts_the_current_package_on_the_task_again(scratch):
    """The downgrade loses review decisions, which the older schema has no
    place for, but not the task's package.
    """
    engine, config = scratch
    command.upgrade(config, "0005")
    with engine.begin() as connection:
        _before_review(connection)
    command.upgrade(config, "0006")

    command.downgrade(config, "0005")

    with engine.connect() as connection:
        packages = dict(
            connection.execute(text("SELECT title, package FROM tasks")).all()
        )
    assert packages == {"accepted": PACKAGE, "rejected": None, "skipped": None}


def test_tasks_from_before_search_are_found_by_their_current_revision(scratch):
    """Migration 0011. A task that exists already gets the requirement and
    test names of its current revision, not of an earlier one; a task with
    no revision gets nothing; and going back removes the columns.
    """
    engine, config = scratch
    command.upgrade(config, "0005")
    with engine.begin() as connection:
        ids = _before_review(connection)
    command.upgrade(config, "0010")
    newer = {
        "instruction.md": "Add vouchers.\n",
        "tests/tests/test_voucher.py": "def test_voucher():\n    pass\n",
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO task_revisions (id, workspace_id, task_id, number, "
                "origin, package, created_at) VALUES (:id, :ws, :task, 2, 'edit', "
                "CAST(:package AS jsonb), now())"
            ),
            {
                "id": uuid.uuid4(),
                "ws": ids["ws"],
                "task": ids["accepted"],
                "package": json.dumps(newer),
            },
        )
        connection.execute(
            text("UPDATE tasks SET current_revision = 2 WHERE id = :id"),
            {"id": ids["accepted"]},
        )

    command.upgrade(config, "0011")

    with engine.connect() as connection:
        found = {
            row.title: (row.search_requirement, row.search_tests)
            for row in connection.execute(
                text("SELECT title, search_requirement, search_tests FROM tasks")
            )
        }
    assert found["accepted"] == (
        "Add vouchers.\n",
        "tests/test_voucher.py\ntest_voucher",
    )
    assert found["rejected"] == ("", "") and found["skipped"] == ("", "")

    command.downgrade(config, "0010")

    with engine.connect() as connection:
        columns = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'tasks'"
                )
            )
        }
    assert not {"search_requirement", "search_tests"} & columns


def test_usage_from_before_the_ledger_is_carried_into_it_with_no_cost(scratch):
    """Migration 0017. What runs and evaluation attempts recorded before
    there was a ledger becomes lines of it: the tokens as they were
    reported, dated when the work was done, and no cost, because no price
    was in force. Work that reported nothing gets no line. Going back
    removes the ledger and leaves the runs as they were.
    """
    engine, config = scratch
    command.upgrade(config, "0005")
    with engine.begin() as connection:
        ids = _before_review(connection)
    command.upgrade(config, "0016")
    models = {
        "author": {
            "model": "writes",
            "requests": 4,
            "input_tokens": 900,
            "output_tokens": 80,
        },
        "designer": {
            "model": "designs",
            "requests": 1,
            "input_tokens": None,
            "output_tokens": None,
        },
        # Made no request: nothing to carry.
        "solver": {
            "model": "writes",
            "requests": 0,
            "input_tokens": None,
            "output_tokens": None,
        },
    }
    ids.update(
        {name: uuid.uuid4() for name in ("silent", "set", "version", "evaluation")}
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE runs SET models = CAST(:models AS jsonb), "
                "finished_at = '2026-11-20T10:00:00Z' WHERE id = :run"
            ),
            {**ids, "models": json.dumps(models)},
        )
        # A run that recorded no usage at all.
        connection.execute(
            text(
                "INSERT INTO runs (id, workspace_id, repository_id, environment_id, "
                "status, settings) VALUES (:silent, :ws, :repo, :env, 'failed', '{}')"
            ),
            ids,
        )
        connection.execute(
            text(
                "INSERT INTO task_sets (id, workspace_id, name, created_at) "
                "VALUES (:set, :ws, 'Benchmark', now())"
            ),
            ids,
        )
        connection.execute(
            text(
                "INSERT INTO task_set_versions (id, task_set_id, number, added, "
                "removed, changed, frozen_at) "
                "VALUES (:version, :set, 1, 1, 0, 0, now())"
            ),
            ids,
        )
        connection.execute(
            text(
                "INSERT INTO evaluations (id, workspace_id, version_id, name, status, "
                "settings, models, queued_at) VALUES (:evaluation, :ws, :version, "
                "'Benchmark', 'completed', '{}', CAST(:models AS jsonb), now())"
            ),
            {
                **ids,
                "models": json.dumps(
                    [
                        {
                            "key": "server",
                            "model_id": None,
                            "name": "x",
                            "model": "solves",
                        }
                    ]
                ),
            },
        )
        for attempt, (used_in, used_out) in enumerate([(500, 60), (None, None)], 1):
            connection.execute(
                text(
                    "INSERT INTO evaluation_results (id, evaluation_id, task_id, "
                    "revision, model_key, attempt, outcome, new_tests_not_passing, "
                    "existing_tests_broken, files_changed, input_tokens, "
                    "output_tokens, created_at) VALUES (:id, :evaluation, :task, 1, "
                    "'server', :attempt, 'tests_failed', '[]', '[]', '[]', :used_in, "
                    ":used_out, '2026-11-21T09:00:00Z')"
                ),
                {
                    **ids,
                    "id": uuid.uuid4(),
                    "task": ids["accepted"],
                    "attempt": attempt,
                    "used_in": used_in,
                    "used_out": used_out,
                },
            )

    command.upgrade(config, "0017")

    with engine.connect() as connection:
        lines = {
            (row.kind, row.agent): row
            for row in connection.execute(text("SELECT * FROM usage_lines"))
        }
    assert sorted(lines) == [
        ("evaluation", "solver"),
        ("run", "author"),
        ("run", "designer"),
    ]
    author = lines[("run", "author")]
    assert (author.model, author.requests) == ("writes", 4)
    assert (author.input_tokens, author.output_tokens) == (900, 80)
    assert (author.run_id, author.repository_id) == (ids["run"], ids["repo"])
    assert author.repository_name == "shop"
    assert author.at.isoformat().startswith("2026-11-20T10:00:00")
    # Asked once and reported no tokens: the request is kept, unknown stays so.
    designer = lines[("run", "designer")]
    assert (designer.requests, designer.input_tokens) == (1, None)
    solved = lines[("evaluation", "solver")]
    assert (solved.model, solved.input_tokens, solved.output_tokens) == (
        "solves",
        500,
        60,
    )
    assert (solved.evaluation_id, solved.run_id) == (ids["evaluation"], None)
    assert solved.at.isoformat().startswith("2026-11-21T09:00:00")
    # No price was in force: no cost, and not nought.
    assert all(
        line.cost is None and line.price_input is None for line in lines.values()
    )
    assert {line.workspace_id for line in lines.values()} == {ids["ws"]}

    command.downgrade(config, "0016")

    with engine.connect() as connection:
        kept = connection.execute(
            text("SELECT models FROM runs WHERE id = :run"), ids
        ).scalar_one()
        tables = connection.execute(
            text("SELECT to_regclass('public.usage_lines')")
        ).scalar_one()
    assert kept == models and tables is None
