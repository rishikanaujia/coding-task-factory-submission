"""Tests for the container runner.

The command construction is tested without Docker, because the isolation flags
are the security boundary and must be checked on every run of the suite. The
tests that really build and run a container are opt-in: set
TASK_FACTORY_DOCKER_TESTS=1 where Docker is available.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import ConfigError, RunnerError
from task_factory.engine.runner import DockerRunner, LocalRunner, make_runner
from task_factory.engine.runner.base import parse_junit
from task_factory.engine.runner.docker import (
    LABEL,
    PIDS_LIMIT,
    _report,
    create_argv,
    dockerfile_text,
    run_argv,
)
from task_factory.engine.stages.environment import image_tag

needs_docker = pytest.mark.skipif(
    os.environ.get("TASK_FACTORY_DOCKER_TESTS") != "1",
    reason="set TASK_FACTORY_DOCKER_TESTS=1 to run tests that need Docker",
)


def _argv(paths: list[str] | None = None) -> list[str]:
    return run_argv(
        container="tf-test",
        image="task-factory/demo:abc",
        workdir=Path("/tmp/work"),
        report_dir=Path("/tmp/out"),
        test_cmd="python -m pytest",
        paths=paths or [],
        memory="4g",
        cpus=2.0,
    )


def _value_after(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_a_test_run_has_no_network():
    """SEC-01: the code under test may be model-written. This flag is the reason
    it cannot reach the internet, the host's network, or this application.
    """
    assert _value_after(_argv(), "--network") == "none"


def test_a_test_run_has_resource_limits():
    """A runaway or hostile test must not be able to exhaust the host."""
    argv = _argv()

    assert _value_after(argv, "--memory") == "4g"
    assert _value_after(argv, "--cpus") == "2.0"
    assert _value_after(argv, "--pids-limit") == str(PIDS_LIMIT)


def test_a_test_run_passes_no_environment_and_mounts_only_two_folders():
    """No `-e` and no `--env-file`: nothing from the host environment, where
    model keys live, reaches the container. Only the working copy and the report
    folder are mounted.
    """
    argv = _argv()

    assert "-e" not in argv
    assert "--env-file" not in argv
    assert "--privileged" not in argv
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert sorted(m.split(":")[1] for m in mounts) == ["/tf-out", "/work"]


def test_the_container_is_removed_afterwards_and_named_so_it_can_be_killed():
    """`--rm` so nothing accumulates; a name so a timed-out run can be killed."""
    argv = _argv()

    assert "--rm" in argv
    assert _value_after(argv, "--name") == "tf-test"


def test_test_paths_are_quoted_into_the_inner_command():
    """A path with a space or shell character must stay one argument."""
    inner = _argv(["tests/test new.py", "tests/test_a.py"])[-1]

    assert inner.startswith("python -m pytest -q -p no:cacheprovider")
    assert "--junitxml=/tf-out/junit.xml" in inner
    assert inner.endswith("'tests/test new.py' tests/test_a.py")


def test_the_dockerfile_installs_into_the_folder_that_is_later_mounted():
    """The project is installed in editable mode at /work, and each test run
    mounts a working copy over /work. If the two paths differed, tests would run
    against the code baked into the image, not the candidate.
    """
    text = dockerfile_text("3.12", "python -m pip install -e .")

    assert text.startswith("FROM python:3.12-slim\n")
    assert "WORKDIR /work\n" in text
    assert "COPY . /work\n" in text
    assert text.rstrip().endswith("RUN python -m pip install -e .")


def test_make_runner_builds_each_runner_from_settings():
    """The runner is chosen by name; limits come from settings."""
    settings = EngineSettings(container_memory="1g", container_cpus=0.5)

    docker = make_runner("docker", settings)

    assert isinstance(docker, DockerRunner)
    assert (docker.memory, docker.cpus) == ("1g", 0.5)
    assert isinstance(make_runner("local", settings), LocalRunner)
    with pytest.raises(ConfigError, match="podman"):
        make_runner("podman", settings)


@needs_docker
def test_a_real_container_run_reports_outcomes_and_blocks_the_network(
    make_repo, tmp_path: Path
):
    """Builds an image for a tiny repository and runs it. One test asserts from
    inside the container that the network is unreachable.
    """
    repo = make_repo(
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": (
                "import socket\n\nimport pytest\n\nfrom calc import add\n\n\n"
                "def test_adds():\n    assert add(1, 2) == 3\n\n\n"
                "def test_wrong():\n    assert add(1, 2) == 4\n\n\n"
                "def test_network_is_blocked():\n"
                "    with pytest.raises(OSError):\n"
                "        socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
            ),
        }
    )
    install = "python -m pip install --quiet pytest"
    runner = DockerRunner(memory="1g", cpus=1.0)
    tag = image_tag("tf-selftest", "0" * 40, install, "3.12")

    image = runner.prepare(repo, install, "3.12", tag)
    run = runner.run_tests(repo, image, "python -m pytest")

    assert run.outcomes == {
        "test_calc::test_adds": "passed",
        "test_calc::test_wrong": "failed",
        "test_calc::test_network_is_blocked": "passed",
    }


@needs_docker
def test_a_failed_build_raises_runner_error_with_the_build_output(make_repo):
    """ENG-07: the error names the install command and shows why it failed."""
    repo = make_repo({"calc.py": "x = 1\n"})
    install = "python -m pip install --quiet no-such-package-tf-selftest-xyz"
    tag = image_tag("tf-selftest-bad", "1" * 40, install, "3.12")

    with pytest.raises(RunnerError) as excinfo:
        DockerRunner().prepare(repo, install, "3.12", tag)

    assert "no-such-package-tf-selftest-xyz" in str(excinfo.value)
    assert "could not be built" in str(excinfo.value)


# --- files by copy, for a daemon on another machine (slice P17) --------------------


def _created(paths: list[str] | None = None) -> list[str]:
    return create_argv(
        container="tf-test",
        image="task-factory/demo:abc",
        test_cmd="python -m pytest",
        paths=paths or [],
        memory="4g",
        cpus=2.0,
    )


def test_a_copied_run_has_the_same_isolation_as_a_mounted_one():
    """No network and the same limits, whichever way the files arrive: the
    two commands share the flags, so one cannot lose a limit the other has.
    """
    created, mounted = _created(), _argv()

    for flag in ("--network", "--memory", "--cpus", "--pids-limit", "--name"):
        assert _value_after(created, flag) == _value_after(mounted, flag)
    assert _value_after(created, "--network") == "none"
    assert "--privileged" not in created
    assert "-e" not in created and "--env-file" not in created


def test_a_copied_run_mounts_nothing_of_this_machine():
    """The daemon may be on another machine, which must be given nothing of
    this one's disk: no `-v` and no `--mount` at all.
    """
    created = _created()

    assert "-v" not in created and "--mount" not in created
    assert not any(part.startswith("--volume") for part in created)


def test_a_copied_working_copy_takes_the_place_of_the_images_own():
    """Copying over /work would leave behind files the working copy no
    longer has, which a mount hides. The image's copy is removed first, so
    both ways test exactly the same files.
    """
    inner = _created(["tests/test_a.py"])[-1]

    assert inner.startswith("rm -rf /work && mv /tf-in /work && mkdir -p /tf-out")
    assert "cd /work && python -m pytest" in inner
    assert "--junitxml=/tf-out/junit.xml tests/test_a.py" in inner


def test_everything_the_runner_makes_is_labelled():
    """So that clearing a sandbox removes what the product made and nothing
    else: the label is on a mounted run and on a copied one.
    """
    assert _value_after(_argv(), "--label") == LABEL
    assert _value_after(_created(), "--label") == LABEL


def test_a_report_that_is_a_link_is_no_report(tmp_path: Path):
    """The code under test writes the report. A link in its place would
    have this machine read whatever it points at: it is treated as a
    missing report, which every caller reads as a failed run.
    """
    secret = tmp_path / "secret.xml"
    secret.write_text('<testsuite><testcase classname="x" name="y"/></testsuite>')
    link = tmp_path / "junit.xml"
    link.symlink_to(secret)

    assert parse_junit(_report(link)) == ({}, {})
    assert parse_junit(_report(tmp_path / "absent.xml")) == ({}, {})
    assert parse_junit(_report(secret))[0] == {"x::y": "passed"}


def test_an_unknown_way_to_give_files_is_refused():
    """Not silently a mount: a mount cannot reach another machine."""
    with pytest.raises(RunnerError, match="rsync"):
        DockerRunner(files="rsync")
    assert make_runner("docker", EngineSettings(), files="copy").files == "copy"
    assert make_runner("docker", EngineSettings()).files == "mount"


def _labelled_containers() -> set[str]:
    listed = subprocess.run(
        ["docker", "ps", "-a", "-q", "--filter", f"label={LABEL}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(listed.stdout.split())


@needs_docker
def test_a_copied_run_gives_the_same_results_as_a_mounted_one(make_repo, tmp_path):
    """The same repository, tested both ways. The working copy has lost a
    file the image was built with and gained one: both ways must see that,
    and neither may see the network. No container is left behind.
    """
    repo = make_repo(
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "old.py": "x = 1\n",
            "test_calc.py": (
                "import os\nimport socket\n\nimport pytest\n\n"
                "from calc import add\n\n\n"
                "def test_adds():\n    assert add(1, 2) == 3\n\n\n"
                "def test_wrong():\n    assert add(1, 2) == 4\n\n\n"
                "def test_the_removed_file_is_gone():\n"
                "    assert not os.path.exists('old.py')\n\n\n"
                "def test_the_new_file_is_there():\n"
                "    assert os.path.exists('new.py')\n\n\n"
                "def test_network_is_blocked():\n"
                "    with pytest.raises(OSError):\n"
                "        socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
            ),
        }
    )
    install = "python -m pip install --quiet pytest"
    tag = image_tag("tf-selftest-copy", "2" * 40, install, "3.12")
    image = DockerRunner().prepare(repo, install, "3.12", tag)
    (repo / "old.py").unlink()
    (repo / "new.py").write_text("y = 2\n")
    before = _labelled_containers()

    mounted = DockerRunner(memory="1g", cpus=1.0).run_tests(
        repo, image, "python -m pytest"
    )
    copied = DockerRunner(memory="1g", cpus=1.0, files="copy").run_tests(
        repo, image, "python -m pytest"
    )

    assert (
        copied.outcomes
        == mounted.outcomes
        == {
            "test_calc::test_adds": "passed",
            "test_calc::test_wrong": "failed",
            "test_calc::test_the_removed_file_is_gone": "passed",
            "test_calc::test_the_new_file_is_there": "passed",
            "test_calc::test_network_is_blocked": "passed",
        }
    )
    assert copied.exit_code == mounted.exit_code == 1
    assert _labelled_containers() == before


@needs_docker
def test_a_copied_run_that_times_out_is_stopped_and_removed(make_repo):
    """The container is killed and removed, and the run says it timed out."""
    repo = make_repo(
        {"test_slow.py": "import time\n\n\ndef test_slow():\n    time.sleep(60)\n"}
    )
    install = "python -m pip install --quiet pytest"
    tag = image_tag("tf-selftest-slow", "3" * 40, install, "3.12")
    runner = DockerRunner(memory="1g", cpus=1.0, files="copy")
    image = runner.prepare(repo, install, "3.12", tag)
    before = _labelled_containers()

    run = runner.run_tests(repo, image, "python -m pytest", timeout_s=3)

    assert run.timed_out and run.exit_code is None and run.outcomes == {}
    assert _labelled_containers() == before


@needs_docker
def test_a_copied_run_that_writes_no_report_is_a_failed_run(make_repo):
    """The command ends without a report: no outcome, so nothing passed."""
    repo = make_repo({"calc.py": "x = 1\n"})
    install = "python -m pip install --quiet pytest"
    tag = image_tag("tf-selftest-none", "4" * 40, install, "3.12")
    runner = DockerRunner(files="copy")
    image = runner.prepare(repo, install, "3.12", tag)

    run = runner.run_tests(repo, image, "true")

    assert run.outcomes == {} and not run.timed_out


@needs_docker
def test_a_built_image_carries_the_label(make_repo):
    """The label is what clearing a sandbox goes by."""
    repo = make_repo({"calc.py": "x = 1\n"})
    install = "python -m pip install --quiet pytest"
    tag = image_tag("tf-selftest-label", "5" * 40, install, "3.12")
    subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)

    DockerRunner().prepare(repo, install, "3.12", tag)

    shown = subprocess.run(
        ["docker", "image", "inspect", tag, "--format", "{{json .Config.Labels}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"task-factory.sandbox":"1"' in shown.stdout
