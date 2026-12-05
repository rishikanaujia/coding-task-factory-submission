"""Putting a workspace's sandbox limits on a job
(docs/PLATFORM_SLICES.md, P16).

Every job that runs tests (an environment check, a generation run, the
validation of an edit, an evaluation) calls `limited` once, when it has
read which workspace it works for. It gets back what it needs to run with
that workspace's time limit, memory and processor cores, each held to the
server's ceiling.

Fail closed. If the workspace's limits cannot be read, or the Python
version a check would build on is not one the workspace allows, the job is
given a runner that refuses to build or run anything and says why. The
refusal then travels the path every job already has for a test environment
that cannot be built, so no job needs a second way to fail, and nothing
runs under limits nobody chose.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from task_factory.engine.errors import RunnerError
from task_factory.engine.models import TestRun
from task_factory.engine.runner import DockerRunner
from task_factory.utils import sandbox_limits

UNREADABLE = (
    "This workspace's sandbox limits can no longer be read. An owner must "
    "save them again in Settings before tests can run."
)


class _Refuses:
    """A runner that builds and runs nothing, and says why."""

    name = "refused"

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def prepare(
        self, checkout: Path, install_cmd: str, python_version: str, tag: str
    ) -> str:
        raise RunnerError(self.reason)

    def run_tests(
        self,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str] = (),
        timeout_s: int = 900,
    ) -> TestRun:
        raise RunnerError(self.reason)


def not_allowed(version: str, allowed: Sequence[str]) -> str:
    return (
        f"Python {version} is not one of the versions this workspace allows "
        f"({', '.join(allowed)}). An owner can allow it in Settings, or the "
        "check can be run with another version."
    )


def limited[Deps](
    deps: Deps,
    stored: Any,
    python_version: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Deps:
    """`deps` with the workspace's limits put on its engine settings and its
    runner. `stored` is the workspace's record, or a run's own copy of it.

    `python_version` is given by an environment check, which is where a
    container is first built: a version the workspace does not allow is
    refused there. Never raises: a problem comes back as a runner that
    refuses, saying why.
    """
    try:
        limits = sandbox_limits.in_force(
            stored, sandbox_limits.ceilings(os.environ if env is None else env)
        )
    except sandbox_limits.LimitsInvalid:
        return replace(deps, runner=_Refuses(UNREADABLE))
    if python_version is not None and python_version not in limits["python_versions"]:
        return replace(
            deps,
            runner=_Refuses(not_allowed(python_version, limits["python_versions"])),
        )
    memory = f"{limits['memory_gb']}g"
    cpus = float(limits["cpus"])
    runner = deps.runner
    if isinstance(runner, DockerRunner):
        # A runner of its own for this job: the limits are this workspace's.
        runner = DockerRunner(memory=memory, cpus=cpus, files=runner.files)
    return replace(
        deps,
        runner=runner,
        engine_settings=replace(
            deps.engine_settings,
            test_timeout_s=limits["time_limit_minutes"] * 60,
            container_memory=memory,
            container_cpus=cpus,
        ),
    )
