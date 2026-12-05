"""Test runners: where a repository's tests are executed."""

from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import ConfigError
from task_factory.engine.runner.base import TestRunner
from task_factory.engine.runner.docker import DockerRunner
from task_factory.engine.runner.local import LocalRunner

RUNNERS = ("docker", "local")


def make_runner(
    name: str, settings: EngineSettings, files: str = "mount"
) -> TestRunner:
    """The runner called `name`, configured from `settings`. `files` is how
    a container is given its working copy: "mount", or "copy" for a Docker
    daemon on another machine.
    """
    if name == "docker":
        return DockerRunner(
            memory=settings.container_memory,
            cpus=settings.container_cpus,
            files=files,
        )
    if name == "local":
        return LocalRunner()
    raise ConfigError(f"unknown runner {name!r}; expected one of {RUNNERS}")


__all__ = ["RUNNERS", "DockerRunner", "LocalRunner", "TestRunner", "make_runner"]
