"""Run tests inside a container built for the repository.

The image holds the repository's dependencies, with the repository itself
installed in editable mode at /work. Each test run mounts a working copy over
/work, so one image tests the original code and every candidate change.

This is the sandbox: the code under test may have been written by a model.
A test run therefore has no network, no credentials, and limits on memory,
processors and processes (docs/TDD.md, section 8.4). The image build is allowed
network access, because dependencies have to come from somewhere.

A working copy reaches its container in one of two ways. Mounted by path,
which needs the Docker daemon to see this machine's disk: the command line
and development. Or copied in and the report copied out, which works with a
daemon on another machine that shares nothing with this one: the platform in
production, where the daemon is a sandbox host that holds no secrets
(docs/PLATFORM_SLICES.md, P17). Both run the same command under the same
limits, and both read the result only from the JUnit report: a report that
is missing, unreadable or not a plain file is a failed run.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from task_factory.engine.errors import RunnerError
from task_factory.engine.models import TestRun
from task_factory.engine.runner.base import PYTEST_FLAGS, parse_junit, tail

logger = logging.getLogger(__name__)

# Where the working copy and the report directory are mounted in the container.
WORK_DIR = "/work"
REPORT_DIR = "/tf-out"

# The two ways a working copy reaches a container.
MOUNT = "mount"
COPY = "copy"
FILES = (MOUNT, COPY)

# Where a copied working copy lands before it takes the place of the image's
# own. Copying straight over /work would leave behind files the working copy
# no longer has, and a mount hides those: the two ways must test the same
# files.
STAGING_DIR = "/tf-in"

# On every image and container this runner makes, so that clearing a sandbox
# removes what the product made and nothing else.
LABEL = "task-factory.sandbox=1"

# A cap on processes in one test container. Stops a fork bomb from taking the
# host down; ordinary test suites, including parallel ones, stay well below it.
PIDS_LIMIT = 512

_DOCKERFILE = """\
FROM python:{python_version}-slim
# git: many projects compute their version from it, and some tests call it.
# build-essential: needed by dependencies that compile C extensions.
# less: the pager some test suites page output through (click's does).
RUN apt-get update \\
    && apt-get install -y --no-install-recommends git build-essential less \\
    && rm -rf /var/lib/apt/lists/* \\
    && git config --system --add safe.directory '*'
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \\
    PIP_ROOT_USER_ACTION=ignore \\
    PYTHONDONTWRITEBYTECODE=1
WORKDIR {work_dir}
COPY . {work_dir}
RUN {install_cmd}
"""


def dockerfile_text(python_version: str, install_cmd: str) -> str:
    """The Dockerfile for a repository's test image."""
    return _DOCKERFILE.format(
        python_version=python_version, install_cmd=install_cmd, work_dir=WORK_DIR
    )


def _test_command(test_cmd: str, paths: Sequence[str]) -> str:
    """The test command as run inside the container, writing its report."""
    return " ".join(
        [
            test_cmd,
            shlex.join([*PYTEST_FLAGS, f"--junitxml={REPORT_DIR}/junit.xml", *paths]),
        ]
    )


def _isolation(container: str, memory: str, cpus: float) -> list[str]:
    """The flags every test container gets, whichever way its files arrive."""
    return [
        "--name", container,
        "--label", LABEL,
        # The code under test may be model-written: it gets no network at all.
        "--network", "none",
        "--memory", memory,
        "--cpus", str(cpus),
        "--pids-limit", str(PIDS_LIMIT),
    ]  # fmt: skip


def run_argv(
    *,
    container: str,
    image: str,
    workdir: Path,
    report_dir: Path,
    test_cmd: str,
    paths: Sequence[str],
    memory: str,
    cpus: float,
) -> list[str]:
    """The `docker run` command for one test run with mounted files.

    Kept as a pure function so the isolation flags can be tested without Docker.
    """
    return [
        "docker", "run", "--rm",
        *_isolation(container, memory, cpus),
        "-v", f"{workdir.resolve()}:{WORK_DIR}",
        "-v", f"{report_dir.resolve()}:{REPORT_DIR}",
        "-w", WORK_DIR,
        image,
        "sh", "-c", _test_command(test_cmd, paths),
    ]  # fmt: skip


def create_argv(
    *,
    container: str,
    image: str,
    test_cmd: str,
    paths: Sequence[str],
    memory: str,
    cpus: float,
) -> list[str]:
    """The `docker create` command for one test run with copied files.

    Nothing of this machine is mounted. When the container starts, the
    working copy that was copied to the staging folder takes the place of
    the image's own, so the tests see exactly the files a mount would show.
    """
    inner = (
        f"rm -rf {WORK_DIR} && mv {STAGING_DIR} {WORK_DIR} "
        f"&& mkdir -p {REPORT_DIR} && cd {WORK_DIR} "
        f"&& {_test_command(test_cmd, paths)}"
    )
    return [
        "docker", "create",
        *_isolation(container, memory, cpus),
        "-w", "/",
        image,
        "sh", "-c", inner,
    ]  # fmt: skip


def _report(path: Path) -> Path:
    """The report file, if it is a plain file. Fail closed: the code under
    test writes it, and a link in its place would have this machine read
    whatever it points at. Anything else is treated as no report.
    """
    if path.is_symlink() or not path.is_file():
        return path.with_name("no-report.xml")
    return path


class DockerRunner:
    name = "docker"

    def __init__(
        self, memory: str = "4g", cpus: float = 2.0, files: str = MOUNT
    ) -> None:
        if files not in FILES:
            raise RunnerError(f"unknown way to give a container its files: {files!r}")
        self.memory = memory
        self.cpus = cpus
        self.files = files

    def prepare(
        self, checkout: Path, install_cmd: str, python_version: str, tag: str
    ) -> str:
        """Build the image `tag` from `checkout`, unless it already exists.

        Raises `RunnerError` with the install command and the end of the build
        output if the build fails (ENG-07).
        """
        exists = subprocess.run(
            ["docker", "image", "inspect", tag], capture_output=True
        )
        if exists.returncode == 0:
            logger.info("reusing image %s", tag)
            return tag

        # The Dockerfile lives outside the build context so it is never copied
        # into the image or left in the checkout.
        with tempfile.TemporaryDirectory(prefix="tf-build-") as tmp:
            dockerfile = Path(tmp) / "Dockerfile"
            dockerfile.write_text(dockerfile_text(python_version, install_cmd))
            proc = subprocess.run(
                [
                    "docker",
                    "build",
                    "--label",
                    LABEL,
                    "-f",
                    str(dockerfile),
                    "-t",
                    tag,
                    str(checkout),
                ],  # fmt: skip
                capture_output=True,
                text=True,
            )
        if proc.returncode != 0:
            raise RunnerError(
                "The test environment could not be built.\n"
                f"Install command: {install_cmd}\n"
                f"End of the build output:\n{tail(proc.stdout + proc.stderr)}"
            )
        return tag

    def run_tests(
        self,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str] = (),
        timeout_s: int = 900,
    ) -> TestRun:
        container = f"tf-{uuid.uuid4().hex[:12]}"
        command = f"{test_cmd} {shlex.join(paths)}" if paths else test_cmd
        if self.files == COPY:
            return self._run_copied(
                container, command, workdir, image, test_cmd, paths, timeout_s
            )

        # The report directory sits beside the working copy (so Docker can mount
        # it) but outside it, so the code under test cannot see or replace it
        # through the repository.
        with tempfile.TemporaryDirectory(prefix="tf-junit-", dir=workdir.parent) as out:
            argv = run_argv(
                container=container,
                image=image,
                workdir=workdir,
                report_dir=Path(out),
                test_cmd=test_cmd,
                paths=paths,
                memory=self.memory,
                cpus=self.cpus,
            )
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    argv, capture_output=True, text=True, timeout=timeout_s
                )
            except subprocess.TimeoutExpired:
                # Killing the `docker run` client does not stop the container.
                subprocess.run(["docker", "kill", container], capture_output=True)
                logger.warning("test run %s timed out after %ss", container, timeout_s)
                return TestRun(
                    command=command,
                    exit_code=None,
                    timed_out=True,
                    duration_s=round(time.monotonic() - started, 2),
                    output_tail=f"timed out after {timeout_s}s",
                )
            outcomes, files = parse_junit(_report(Path(out) / "junit.xml"))

        return TestRun(
            command=command,
            exit_code=proc.returncode,
            duration_s=round(time.monotonic() - started, 2),
            outcomes=outcomes,
            files=files,
            output_tail=tail(proc.stdout + proc.stderr),
        )

    def _run_copied(
        self,
        container: str,
        command: str,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str],
        timeout_s: int,
    ) -> TestRun:
        """One test run on a daemon that shares no disk with this machine:
        create the container, copy the working copy in, run, copy the report
        out. The container is removed whatever happens.

        Raises `RunnerError` if the container cannot be made or given its
        files: that is the sandbox failing, not the tests.
        """
        argv = create_argv(
            container=container,
            image=image,
            test_cmd=test_cmd,
            paths=paths,
            memory=self.memory,
            cpus=self.cpus,
        )
        started = time.monotonic()
        try:
            for step in (
                argv,
                ["docker", "cp", str(workdir.resolve()), f"{container}:{STAGING_DIR}"],
            ):
                done = subprocess.run(step, capture_output=True, text=True)
                if done.returncode != 0:
                    raise RunnerError(
                        "The test container could not be prepared.\n"
                        f"{tail(done.stdout + done.stderr)}"
                    )
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    ["docker", "start", "-a", container],
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
            except subprocess.TimeoutExpired:
                # Stopping the client does not stop the container.
                subprocess.run(["docker", "kill", container], capture_output=True)
                logger.warning("test run %s timed out after %ss", container, timeout_s)
                return TestRun(
                    command=command,
                    exit_code=None,
                    timed_out=True,
                    duration_s=round(time.monotonic() - started, 2),
                    output_tail=f"timed out after {timeout_s}s",
                )
            duration = round(time.monotonic() - started, 2)
            with tempfile.TemporaryDirectory(prefix="tf-junit-") as out:
                report = Path(out) / "junit.xml"
                # A report that was not written leaves nothing here, and
                # that is read as a failed run.
                subprocess.run(
                    [
                        "docker",
                        "cp",
                        f"{container}:{REPORT_DIR}/junit.xml",
                        str(report),
                    ],
                    capture_output=True,
                )
                outcomes, files = parse_junit(_report(report))
        finally:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)

        return TestRun(
            command=command,
            exit_code=proc.returncode,
            duration_s=duration,
            outcomes=outcomes,
            files=files,
            output_tail=tail(proc.stdout + proc.stderr),
        )
