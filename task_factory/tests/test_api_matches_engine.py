"""The API repeats a few of the engine's values, because it may not import
the engine (docs/TDD.md, section 3). This test may import both, and fails if
the two ever differ: a task type the engine gained and the API does not
accept, or a default on the new-run form that is not the engine's.
"""

from __future__ import annotations

import pkgutil
from pathlib import Path
from typing import get_args

import pytest

pytest.importorskip("fastapi", reason="needs the platform extra")

from task_factory.engine.config import EngineSettings  # noqa: E402
from task_factory.engine.models import TaskSize, TaskType  # noqa: E402
from task_factory.engine.runner import docker as docker_runner
from task_factory.server import jobs, schemas  # noqa: E402
from task_factory.utils import deployment, generation_defaults, sandbox_limits

ROOT = Path(__file__).resolve().parents[1]


def test_the_api_accepts_exactly_the_engines_task_types_and_sizes():
    """In the engine's order, which is the order the form shows them in."""
    assert list(get_args(schemas.TaskTypeName)) == [t.value for t in TaskType]
    assert list(get_args(schemas.TaskSizeName)) == [s.value for s in TaskSize]


def test_the_recommended_sandbox_limits_are_the_engines_own():
    """A workspace that has set no limits runs under the engine's. They are
    repeated in `utils/sandbox_limits.py`, which may not import the engine,
    and the engine's default Python version is one a workspace allows.
    """
    engine = EngineSettings()
    recommended = sandbox_limits.RECOMMENDED

    assert recommended["time_limit_minutes"] * 60 == engine.test_timeout_s
    assert f"{recommended['memory_gb']}g" == engine.container_memory
    assert float(recommended["cpus"]) == engine.container_cpus
    assert engine.python_version in recommended["python_versions"]
    assert recommended["python_versions"] == list(sandbox_limits.PYTHON_VERSIONS)


def test_the_recommended_defaults_are_the_engines_own_settings():
    """What a workspace starts from is what the command line would do. The
    recommended values are repeated outside the engine, because neither the
    API nor `utils` may import it.
    """
    engine = EngineSettings()
    recommended = generation_defaults.RECOMMENDED

    assert recommended["max_repairs"] == engine.max_repairs
    assert recommended["validation_runs"] == engine.validation_runs
    assert recommended["blind_solve"] == engine.blind_solve
    assert recommended["partial_patch"] == engine.partial_patch
    assert recommended["baseline_runs"] == engine.baseline_runs
    assert recommended["duplicate_percent"] == round(engine.duplicate_threshold * 100)
    assert recommended["types"] == [t.value for t in TaskType]
    assert recommended["sizes"] == [s.value for s in TaskSize]
    assert list(generation_defaults.TASK_TYPES) == [t.value for t in TaskType]
    assert list(generation_defaults.TASK_SIZES) == [s.value for s in TaskSize]


def test_a_run_and_the_defaults_have_the_same_limits():
    """A default that a run would refuse could never be used."""
    run = schemas.RunCreate.model_json_schema()["properties"]
    saved = schemas.GenerationDefaults.model_json_schema()["properties"]

    for name in ("task_count", "max_repairs", "validation_runs"):
        number = next(o for o in run[name]["anyOf"] if o.get("type") == "integer")
        lowest, highest = generation_defaults.LIMITS[name]
        assert (number["minimum"], number["maximum"]) == (lowest, highest)
        assert (saved[name]["minimum"], saved[name]["maximum"]) == (lowest, highest)
    assert set(schemas.GenerationDefaults.model_fields) == set(
        generation_defaults.RECOMMENDED
    )


def test_neither_a_run_nor_the_defaults_have_a_setting_for_a_hard_check():
    """Nor can a run set the duplicate threshold: it is the workspace's."""
    assert "duplicate_percent" not in schemas.RunCreate.model_fields
    assert "baseline_runs" not in schemas.RunCreate.model_fields
    assert schemas.GenerationDefaults.model_config["extra"] == "forbid"


def test_a_run_has_no_setting_for_a_hard_check():
    """The six hard checks cannot be switched off, so the request has no
    field named after one, and refuses fields it does not know.
    """
    from task_factory.engine import checks

    names = {
        name
        for _, name, _ in pkgutil.iter_modules(checks.__path__)
        if name not in ("base", "blind_solve", "partial_patch")
    }

    assert len(names) == 6
    assert names.isdisjoint(schemas.RunCreate.model_fields)
    assert names.isdisjoint(schemas.GenerationDefaults.model_fields)
    assert names.isdisjoint(generation_defaults.RECOMMENDED)
    assert schemas.RunCreate.model_config["extra"] == "forbid"


def test_the_api_and_the_worker_agree_on_the_names_of_jobs():
    """The two sides share nothing but these names. The worker's module is
    read, not imported: importing it starts a Celery application, which needs
    a worker's settings.
    """
    source = (ROOT / "workers" / "app.py").read_text(encoding="utf-8")

    assert f'CHECK_ENVIRONMENT = "{jobs.CHECK_ENVIRONMENT}"' in source
    assert f'GENERATE_RUN = "{jobs.GENERATE_RUN}"' in source
    assert f'VALIDATE_EDIT = "{jobs.VALIDATE_EDIT}"' in source
    assert f'TEST_MODEL = "{jobs.TEST_MODEL}"' in source
    assert f'RUN_EVALUATION = "{jobs.RUN_EVALUATION}"' in source
    assert f'SEND_EMAIL = "{jobs.SEND_EMAIL}"' in source
    assert f'CHECK_SANDBOX = "{jobs.CHECK_SANDBOX}"' in source


def test_the_platform_and_the_engine_name_the_two_ways_to_give_files_alike():
    """`SANDBOX_FILES` is read outside the engine, which may not be imported
    there, and handed to the engine's runner by name.
    """
    assert deployment.SANDBOX_FILES == docker_runner.FILES
    assert (deployment.MOUNT, deployment.COPY) == (
        docker_runner.MOUNT,
        docker_runner.COPY,
    )


def test_the_api_names_outcomes_and_the_solver_as_the_engine_does():
    """The API reads what the engine decided, by name, and may not import
    it. A name out of step would show a solved task as something else.
    """
    from task_factory.engine import evaluate
    from task_factory.server.routers import evaluations as api
    from task_factory.workers import evaluations as worker

    assert list(get_args(schemas.OutcomeName)) == list(evaluate.OUTCOMES)
    assert api.SOLVED == evaluate.SOLVED
    assert api.SOLVER == evaluate.SOLVER_SINGLE_REQUEST
    assert api.SERVER_MODEL == worker.SERVER_MODEL
