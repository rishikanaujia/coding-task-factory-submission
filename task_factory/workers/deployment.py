"""The worker's part of looking after an installation
(docs/PLATFORM_SLICES.md, P17): looking at the sandbox for an installation
check, and clearing what the product left there.

Only a worker can do either: it is the one process that holds the way to
the sandbox's Docker daemon. Everything here goes through the `docker`
command, as the engine's runner does, so it speaks to whatever daemon the
worker is pointed at.

Clearing touches only what carries the runner's label. An image or a
container that the product did not make is never removed.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from task_factory.engine.runner.docker import LABEL
from task_factory.utils import deployment, sandbox_limits
from task_factory.utils.deployment_check import Line

logger = logging.getLogger(__name__)

Run = Callable[..., subprocess.CompletedProcess]

# The image a no-network container is started from for the check: the one
# the engine builds test images on, so the check also proves it can be had.
PROBE_IMAGE = "python:3.12-slim"
# A connection out, tried from inside a container with no network. It must
# fail: exit 0 when it does, 1 if the connection was made.
_PROBE = (
    "import socket, sys\n"
    "try:\n"
    "    socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
    "except OSError:\n"
    "    sys.exit(0)\n"
    "sys.exit(1)\n"
)

# A container the product started is ended after this long whatever it is
# doing. A test run's time limit is at most an hour and is enforced by the
# worker that started it; a container still running after two has lost
# that worker.
CONTAINER_MAX = timedelta(hours=2)

# How long built test images are kept (SANDBOX_IMAGE_DAYS). An image that
# is removed is built again when it is next needed.
IMAGE_DAYS_DEFAULT = 14
IMAGE_DAYS_RANGE = (1, 365)


class ImageDaysInvalid(ValueError):
    """SANDBOX_IMAGE_DAYS cannot be read."""


def image_days(env: Mapping[str, str]) -> int:
    """How many days a built test image is kept. Raises `ImageDaysInvalid`
    for a value that is not a whole number in range: not "keep for ever",
    which is how the disk filled.
    """
    text = (env.get("SANDBOX_IMAGE_DAYS") or "").strip()
    if not text:
        return IMAGE_DAYS_DEFAULT
    lowest, highest = IMAGE_DAYS_RANGE
    try:
        days = int(text)
    except ValueError:
        raise ImageDaysInvalid("SANDBOX_IMAGE_DAYS must be a whole number") from None
    if not lowest <= days <= highest:
        raise ImageDaysInvalid(f"SANDBOX_IMAGE_DAYS must be from {lowest} to {highest}")
    return days


def _docker(run: Run, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def _said(done: subprocess.CompletedProcess) -> str:
    """The last line Docker said, for a failed step. Docker's own words
    name hosts and files, never a key.
    """
    lines = (done.stderr or done.stdout or "").strip().splitlines()
    return lines[-1][:300] if lines else "no output"


def inspect_sandbox(env: Mapping[str, str], run: Run = subprocess.run) -> list[Line]:
    """What an installation check needs to know about the sandbox, as this
    worker finds it. Never raises: something that cannot be asked is a
    failed line saying so.
    """
    lines: list[Line] = []
    files = deployment.sandbox_files(env)
    host = (env.get("DOCKER_HOST") or "").strip()
    remote = host.startswith("tcp://")
    verified = (env.get("DOCKER_TLS_VERIFY") or "").strip() == "1"
    lines.append(
        Line(
            "sandbox is a separate host",
            remote and verified and files == deployment.COPY,
            (
                "the worker reaches a Docker daemon on another machine over a "
                "verified connection and copies files to it"
                if remote and verified and files == deployment.COPY
                else "the worker uses a local Docker daemon or a mounted folder: "
                "code under test runs on the machine that holds the database "
                "and the keys (docs/DEPLOYMENT.md)"
            ),
        )
    )
    # Asked of the daemon itself. `docker info` is no use for this: with no
    # daemon to ask it prints zeros and still exits with success, which was
    # read as a sandbox with no cores (found in the running product on
    # 29 November 2026).
    try:
        version = _docker(run, "version", "--format", "{{.Server.Version}}", timeout=20)
        answered = version.returncode == 0 and version.stdout.strip()
        info = (
            _docker(run, "info", "--format", "{{.NCPU}} {{.MemTotal}}", timeout=20)
            if answered
            else None
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        why = f"Docker did not answer: {type(exc).__name__}"
        lines.append(Line("sandbox answers", False, why))
        return lines
    if info is None or info.returncode != 0:
        lines.append(Line("sandbox answers", False, _said(info or version)))
        return lines
    lines.append(Line("sandbox answers", True, "the Docker daemon answered"))
    lines.append(_capacity(info.stdout, env))
    lines.append(_no_network(run))
    return lines


def _capacity(text: str, env: Mapping[str, str]) -> Line:
    """Whether the ceilings a workspace may ask for fit the sandbox host."""
    name = "limits fit the sandbox"
    try:
        cores, memory = (int(part) for part in text.split())
        ceilings = sandbox_limits.ceilings(env)
    except (ValueError, sandbox_limits.LimitsInvalid):
        return Line(name, False, "the sandbox's size or the ceilings cannot be read")
    gigabytes = memory / 1024**3
    over = []
    if ceilings["cpus"] > cores:
        over.append(
            f"SANDBOX_MAX_CPUS allows {ceilings['cpus']} cores and the host has {cores}"
        )
    if ceilings["memory_gb"] > gigabytes:
        over.append(
            f"SANDBOX_MAX_MEMORY_GB allows {ceilings['memory_gb']} GB and the host "
            f"has {gigabytes:.1f}"
        )
    if over:
        return Line(name, False, "; ".join(over) + ": lower the ceilings")
    return Line(name, True, f"the host has {cores} cores and {gigabytes:.1f} GB")


def _no_network(run: Run) -> Line:
    """Start a container as a test run is started and try to reach out."""
    name = "a test container has no network"
    try:
        done = _docker(
            run,
            "run", "--rm", "--label", LABEL, "--network", "none",
            PROBE_IMAGE, "python", "-c", _PROBE,
            timeout=240,
        )  # fmt: skip
    except (subprocess.TimeoutExpired, OSError) as exc:
        return Line(name, False, f"the container did not finish: {type(exc).__name__}")
    if done.returncode == 0:
        return Line(name, True, "a connection out from inside one was refused")
    if done.returncode == 1:
        return Line(name, False, "a container with no network reached the internet")
    return Line(name, False, f"the container could not be run: {_said(done)}")


@dataclass(frozen=True)
class Cleared:
    containers_ended: int
    ok: bool


def clear_sandbox(
    days: int, now: datetime | None = None, run: Run = subprocess.run
) -> Cleared:
    """Remove what the product left on the sandbox: containers it started
    that have outlived any test run, containers that have stopped, and
    images it built more than `days` ago. Only what carries the label.

    An image is judged by when it was built, because Docker does not record
    when one was last used: one still wanted is built again when next
    needed. Never raises: a sandbox that cannot be reached is logged, and
    the next hour tries again.
    """
    now = now or datetime.now(UTC)
    label = f"label={LABEL}"
    ended = 0
    try:
        running = _docker(run, "ps", "-q", "--filter", label)
        if running.returncode != 0:
            logger.warning("the sandbox could not be cleared: %s", _said(running))
            return Cleared(0, False)
        for container in running.stdout.split():
            started = _docker(
                run, "inspect", "--format", "{{.State.StartedAt}}", container
            )
            if started.returncode == 0 and _older(started.stdout, now, CONTAINER_MAX):
                _docker(run, "rm", "-f", container)
                ended += 1
        _docker(run, "container", "prune", "-f", "--filter", label)
        _docker(
            run,
            "image", "prune", "-a", "-f",
            "--filter", label,
            "--filter", f"until={days * 24}h",
            timeout=600,
        )  # fmt: skip
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("the sandbox could not be cleared: %s", type(exc).__name__)
        return Cleared(ended, False)
    if ended:
        logger.warning("ended %d test container(s) that outlived their run", ended)
    return Cleared(ended, True)


def _older(started: str, now: datetime, limit: timedelta) -> bool:
    """Whether a container's start time, as Docker writes it, is more than
    `limit` ago. A time that cannot be read is not old: nothing is removed
    on a guess.
    """
    try:
        # Docker writes UTC with nanoseconds, which Python does not read:
        # the seconds are enough here.
        when = datetime.fromisoformat(started.strip()[:19]).replace(tzinfo=UTC)
    except ValueError:
        return False
    return now - when > limit
