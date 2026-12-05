"""The Harbor grader and its image repeat parts of the engine's test runner,
because the grader runs on its own inside the task's container and
`utils` may not import the engine. This test may import both, and fails if
they ever differ: test names would then come out unlike the validated ones,
or the task's image would install the repository unlike the engine's.
"""

from __future__ import annotations

from task_factory.engine.runner import base, docker
from task_factory.utils import harbor, harbor_grade


def test_the_grader_runs_pytest_with_the_engines_flags():
    """The JUnit form of test names depends on them (junit_family=xunit1)."""
    assert harbor_grade.PYTEST_FLAGS == base.PYTEST_FLAGS


def test_the_tasks_image_starts_as_the_engines_test_image():
    """Same base image, system packages, Git setting and environment; the
    engine copies the repository in where the task clones it.
    """
    engine = docker.dockerfile_text("3.12", "INSTALL")
    task = harbor._DOCKERFILE.format(
        python_version="3.12",
        repository="r",
        source="https://example.com/r.git",
        base_commit="0" * 40,
        app="/app",
        install_cmd="INSTALL",
        state="/opt/task",
        user="agent",
    )
    shared = engine.split("WORKDIR")[0]

    assert task.startswith(shared)
    assert "RUN INSTALL\n" in task
