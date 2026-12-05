"""Run tests with the current Python interpreter, without a container.

For the engine's own tests, and for repositories whose dependencies are already
installed in the current environment. It gives no isolation at all: the code
under test runs as the current user with network access. Never use it for a
repository or a change that is not trusted; that is what the container runner
is for.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from task_factory.engine.models import TestRun
from task_factory.engine.runner.base import PYTEST_FLAGS, parse_junit, tail

logger = logging.getLogger(__name__)


class LocalRunner:
    name = "local"

    def prepare(
        self, checkout: Path, install_cmd: str, python_version: str, tag: str
    ) -> str:
        """Nothing to build: the current environment is used as it is."""
        return "local"

    def run_tests(
        self,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str] = (),
        timeout_s: int = 900,
    ) -> TestRun:
        argv = shlex.split(test_cmd)
        # "python" in a test command means "the interpreter that has the
        # dependencies", which here is the one running the engine.
        if argv and argv[0] in ("python", "python3"):
            argv[0] = sys.executable

        # The report goes outside the working copy so it cannot be mistaken for,
        # or overwritten by, anything the code under test writes.
        with tempfile.TemporaryDirectory(prefix="tf-junit-") as out:
            report = Path(out) / "junit.xml"
            argv += [*PYTEST_FLAGS, f"--junitxml={report}", *paths]

            env = dict(os.environ)
            # Make the working copy importable, as an editable install would.
            src = workdir / "src"
            roots = [str(src)] if src.is_dir() else []
            env["PYTHONPATH"] = os.pathsep.join([*roots, str(workdir)])
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            started = time.monotonic()
            try:
                proc = subprocess.run(
                    argv,
                    cwd=workdir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired:
                logger.warning("test run in %s timed out after %ss", workdir, timeout_s)
                return TestRun(
                    command=_describe(test_cmd, paths),
                    exit_code=None,
                    timed_out=True,
                    duration_s=round(time.monotonic() - started, 2),
                    output_tail=f"timed out after {timeout_s}s",
                )
            outcomes, files = parse_junit(report)

        return TestRun(
            command=_describe(test_cmd, paths),
            exit_code=proc.returncode,
            duration_s=round(time.monotonic() - started, 2),
            outcomes=outcomes,
            files=files,
            output_tail=tail(proc.stdout + proc.stderr),
        )


def _describe(test_cmd: str, paths: Sequence[str]) -> str:
    """The command as a person would type it, for evidence and reports."""
    return f"{test_cmd} {shlex.join(paths)}" if paths else test_cmd
