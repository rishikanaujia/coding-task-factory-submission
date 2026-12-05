"""Tests for the worker's look at the sandbox and for clearing it
(docs/PLATFORM_SLICES.md, P17), with the `docker` command replaced.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime

import pytest

from task_factory.engine.runner.docker import LABEL
from task_factory.workers import deployment

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
REMOTE = {
    "DOCKER_HOST": "tcp://sandbox.internal:2376",
    "DOCKER_TLS_VERIFY": "1",
    "DOCKER_CERT_PATH": "/certs",
    "SANDBOX_FILES": "copy",
}
GB = 1024**3


class Docker:
    """Answers `docker` commands from a table, and remembers each one."""

    def __init__(self, answers: dict[str, tuple[int, str]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        code, out = 0, ""
        if argv[1] == "version":
            out = "27.5.1\n"
        for start, answer in self.answers.items():
            if " ".join(argv[1:]).startswith(start):
                code, out = answer
        if isinstance(out, BaseException):
            raise out
        return subprocess.CompletedProcess(argv, code, out, "" if code == 0 else out)

    def said(self, start: str) -> list[list[str]]:
        return [c for c in self.calls if " ".join(c[1:]).startswith(start)]


def _names(lines) -> dict[str, bool]:
    return {line.name: line.passed for line in lines}


def test_a_separate_sandbox_that_answers_and_blocks_the_network_passes():
    """The worker reaches another machine over a verified connection, the
    daemon answers, the ceilings fit it, and a container started as a test
    run is started cannot reach out.
    """
    docker = Docker({"info": (0, f"8 {16 * GB}\n")})

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    assert _names(lines) == {
        "sandbox is a separate host": True,
        "sandbox answers": True,
        "limits fit the sandbox": True,
        "a test container has no network": True,
    }
    (probe,) = docker.said("run")
    assert probe[probe.index("--network") + 1] == "none"
    assert probe[probe.index("--label") + 1] == LABEL and "--rm" in probe


@pytest.mark.parametrize(
    "changes",
    [
        {"DOCKER_HOST": ""},
        {"DOCKER_HOST": "unix:///var/run/docker.sock"},
        {"DOCKER_TLS_VERIFY": ""},
        {"SANDBOX_FILES": "mount"},
    ],
)
def test_a_local_daemon_or_a_mounted_folder_is_not_a_separate_sandbox(changes):
    """As on a development machine. The rest is still asked."""
    docker = Docker({"info": (0, f"8 {16 * GB}\n")})

    lines = deployment.inspect_sandbox({**REMOTE, **changes}, run=docker)

    assert _names(lines)["sandbox is a separate host"] is False
    assert _names(lines)["sandbox answers"] is True


def test_a_sandbox_that_does_not_answer_fails_and_nothing_more_is_asked():
    """Docker's own last line is the reason; no container is started."""
    docker = Docker({"version": (1, "error during connect: certificate signed by x")})

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    assert _names(lines) == {
        "sandbox is a separate host": True,
        "sandbox answers": False,
    }
    assert "certificate" in lines[-1].detail and docker.said("run") == []


def test_a_sandbox_that_hangs_fails_rather_than_waiting_for_ever():
    """The question has a time limit."""
    docker = Docker({"version": (0, subprocess.TimeoutExpired("docker", 20))})

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    assert _names(lines)["sandbox answers"] is False


def test_a_stopped_sandbox_is_not_mistaken_for_one_with_no_cores():
    """Mirrors a real failure (29 November 2026): with the sandbox stopped,
    `docker info` printed "0 0" and exited with success, so the check said
    the daemon had answered and that the ceilings were too high. The
    daemon is asked for its version first, and that fails.
    """
    docker = Docker(
        {
            "version": (1, "Cannot connect to the Docker daemon at tcp://sandbox"),
            "info": (0, "0 0\n"),
        }
    )

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    assert _names(lines) == {
        "sandbox is a separate host": True,
        "sandbox answers": False,
    }
    assert "Cannot connect" in lines[-1].detail
    assert docker.said("info") == [] and docker.said("run") == []


def test_ceilings_above_what_the_sandbox_has_fail_saying_which():
    """A workspace could ask for more than the machine has."""
    docker = Docker({"info": (0, f"2 {4 * GB}\n")})

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    fit = next(line for line in lines if line.name == "limits fit the sandbox")
    assert not fit.passed
    assert "SANDBOX_MAX_CPUS allows 8 cores and the host has 2" in fit.detail
    assert "SANDBOX_MAX_MEMORY_GB allows 16 GB and the host has 4.0" in fit.detail
    lowered = {**REMOTE, "SANDBOX_MAX_CPUS": "2", "SANDBOX_MAX_MEMORY_GB": "4"}
    assert _names(deployment.inspect_sandbox(lowered, run=docker))[
        "limits fit the sandbox"
    ]


@pytest.mark.parametrize(
    ("code", "says"),
    [(1, "reached the internet"), (125, "could not be run")],
)
def test_a_container_that_reaches_out_or_cannot_run_fails(code, says):
    """Exit 1 is the probe saying the connection was made; anything else
    is the container not running at all. Neither passes.
    """
    docker = Docker({"info": (0, f"8 {16 * GB}\n"), "run": (code, "docker: no")})

    lines = deployment.inspect_sandbox(REMOTE, run=docker)

    network = next(line for line in lines if "no network" in line.name)
    assert not network.passed and says in network.detail


def test_clearing_removes_only_what_carries_the_label():
    """Every question and every removal is filtered by the label, and
    images by how long ago they were built.
    """
    docker = Docker()

    cleared = deployment.clear_sandbox(14, NOW, run=docker)

    assert cleared.ok and cleared.containers_ended == 0
    for start in ("ps", "container prune", "image prune"):
        (call,) = docker.said(start)
        assert f"label={LABEL}" in call
    (images,) = docker.said("image prune")
    assert "until=336h" in images and "-a" in images


def test_a_container_that_outlived_any_test_run_is_ended():
    """Its worker died and the time limit died with it. One started three
    hours ago is removed; one started ten minutes ago is left alone.
    """
    docker = Docker(
        {
            "ps": (0, "old\nnew\n"),
            "inspect --format {{.State.StartedAt}} old": (
                0,
                "2026-11-29T09:00:00.123456789Z\n",
            ),
            "inspect --format {{.State.StartedAt}} new": (
                0,
                "2026-11-29T11:50:00.123456789Z\n",
            ),
        }
    )

    cleared = deployment.clear_sandbox(14, NOW, run=docker)

    assert cleared.containers_ended == 1
    assert [call[-1] for call in docker.said("rm -f")] == ["old"]


def test_a_start_time_that_cannot_be_read_ends_nothing():
    """Nothing is removed on a guess."""
    docker = Docker({"ps": (0, "odd\n"), "inspect": (0, "some time last week\n")})

    cleared = deployment.clear_sandbox(14, NOW, run=docker)

    assert cleared.containers_ended == 0 and docker.said("rm -f") == []


def test_a_sandbox_that_cannot_be_reached_is_not_cleared_and_does_not_raise():
    """Logged, and tried again the next hour: nothing is pruned blind."""
    docker = Docker({"ps": (1, "cannot connect to the Docker daemon")})

    cleared = deployment.clear_sandbox(14, NOW, run=docker)

    assert not cleared.ok and docker.said("image prune") == []


@pytest.mark.parametrize("value", ["0", "366", "a fortnight", "1.5"])
def test_an_image_age_that_cannot_be_read_is_an_error_not_for_ever(value):
    """Keeping images for ever is how the disk filled."""
    with pytest.raises(deployment.ImageDaysInvalid, match="SANDBOX_IMAGE_DAYS"):
        deployment.image_days({"SANDBOX_IMAGE_DAYS": value})
    assert deployment.image_days({}) == 14
    assert deployment.image_days({"SANDBOX_IMAGE_DAYS": "30"}) == 30
