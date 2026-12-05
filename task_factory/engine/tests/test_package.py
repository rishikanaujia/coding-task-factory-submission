"""Tests for stage 6: the task package.

Packages are built from a real accepted task (the discount task on the shop
repository, validated with the local runner), then read back from disk.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from task_factory.engine import pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import PackageError, UnsafePathError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import FileContent
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.environment import prepare_environment
from task_factory.engine.stages.package import (
    model_identity,
    package_files,
    task_id,
    toml_text,
    write_package,
)

MODELS = {
    "designer": {"provider": "fake", "model": "scripted", "requests": 1},
    "author": {
        "provider": "openai-compatible",
        "role": "REASONING",
        "endpoint": "https://gateway.invalid/v1",
        "model": "some-model",
        "structured_output": "tool_auto",
        "requests": 4,
        "input_tokens": 100,
        "output_tokens": 50,
    },
}


@pytest.fixture
def accepted(shop_repo: Path, tmp_path: Path, discount_spec, make_impl):
    """An accepted task and the environment it was validated in."""
    work = tmp_path / "work"
    runner = LocalRunner()
    settings = EngineSettings()
    env = prepare_environment(str(shop_repo), None, settings, runner, work)
    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        FakeLLM([make_impl()]),
        runner,
        settings,
        work / "task",
        ["tests/test_cart.py"],
    )
    assert outcome.accepted
    outcome.task_id = task_id(1, discount_spec.title)
    return outcome, env, settings


@pytest.fixture
def package(accepted, tmp_path: Path) -> Path:
    outcome, env, settings = accepted
    return write_package(tmp_path / "run", outcome, env, settings, MODELS)


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_a_package_has_exactly_the_documented_files(package: Path, tmp_path: Path):
    """ENG-30 and ENG-32: the five parts, and nothing else. In particular no
    copy of the repository's source, and no leftover temporary folder.
    """
    assert package == tmp_path / "run" / "tasks" / "001-add-percentage-discounts"
    assert _files(package) == [
        "evidence.json",
        "instruction.md",
        "solution/patch.diff",
        "task.toml",
        "tests/tests/test_discount.py",
    ]
    assert [p.name for p in package.parent.iterdir()] == [package.name]


def test_the_packaged_patch_is_the_validated_patch(package: Path, accepted):
    """ENG-24: byte for byte the patch that built the after state."""
    outcome, _, _ = accepted

    assert (package / "solution" / "patch.diff").read_text() == outcome.validation.patch


def test_task_toml_records_how_to_reproduce_the_task(package: Path, accepted):
    """The file is valid TOML and holds the commit, the commands and the tests."""
    _, env, _ = accepted

    task = tomllib.loads((package / "task.toml").read_text())

    assert task["task"] == {
        "format_version": 1,
        "id": "001-add-percentage-discounts",
        "title": "Add percentage discounts",
        "type": "feature",
        "size": "small",
        "area": "src/shop/cart.py",
        "summary": task["task"]["summary"],
    }
    assert task["repository"]["base_commit"] == env.commit
    assert task["environment"]["test_cmd"] == "python -m pytest"
    assert task["environment"]["install_cmd"] == env.install_cmd
    assert task["tests"] == {
        "files": ["tests/test_discount.py"],
        "fail_to_pass": [
            "tests.test_discount::test_discount_reduces_amount",
            "tests.test_discount::test_discount_rejects_out_of_range_percent",
        ],
        "pass_to_pass": [],
        "existing_count": 2,
    }


def test_the_evidence_lists_every_check_and_how_it_was_run(package: Path):
    """ENG-31: checks with name, result, detail and data; the commands; the
    baseline; the attempt count; the models and settings.
    """
    evidence = json.loads((package / "evidence.json").read_text())

    assert evidence["accepted"] is True
    assert [c["name"] for c in evidence["checks"]] == [
        "patch_applies",
        "new_tests_pass_with_patch",
        "new_tests_fail_without_patch",
        "existing_tests_still_pass",
        "new_tests_stable_across_runs",
        "instruction_has_no_solution_code",
        "partial_patch",
    ]
    for check in evidence["checks"]:
        assert check["passed"] is True
        assert check["hard"] is (check["name"] != "partial_patch")
        assert check["detail"] and isinstance(check["data"], dict)
    assert len(evidence["commands"]) == 2
    assert evidence["repetitions"] == {
        "original_code_with_new_tests": 1,
        "patched_code_whole_suite": 2,
    }
    assert evidence["baseline"]["reliably_passing"] == 2
    assert evidence["baseline"]["reliably_passing_tests"] == [
        "tests.test_cart::test_total",
        "tests.test_cart::test_total_of_nothing",
    ]
    assert evidence["attempts"] == 1
    assert evidence["change"]["files_changed"] == 1
    assert evidence["settings"]["validation_runs"] == 2
    assert "out_dir" not in evidence["settings"]


def test_the_evidence_names_the_models_but_not_where_they_are(package: Path):
    """Packages are shared. The gateway address is private to whoever ran the
    engine, and run-wide usage counters do not describe one task.
    """
    text = (package / "evidence.json").read_text()
    evidence = json.loads(text)

    assert evidence["models"]["author"] == {
        "provider": "openai-compatible",
        "role": "REASONING",
        "model": "some-model",
        "structured_output": "tool_auto",
    }
    assert "gateway.invalid" not in text
    assert model_identity({"endpoint": "x", "requests": 3, "model": "m"}) == {
        "model": "m"
    }


def test_a_package_reproduces_the_task_from_its_own_contents(
    package: Path, shop_repo: Path, tmp_path: Path
):
    """The rule in the package specification: base commit, patch, tests and the
    recorded command are enough. The new tests fail on the base commit and pass
    once the patch is applied, in a fresh clone.
    """
    task = tomllib.loads((package / "task.toml").read_text())
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(shop_repo), str(clone)], check=True)
    subprocess.run(
        ["git", "checkout", "-q", task["repository"]["base_commit"]],
        cwd=clone,
        check=True,
    )
    for rel in task["tests"]["files"]:
        (clone / rel).parent.mkdir(parents=True, exist_ok=True)
        (clone / rel).write_text((package / "tests" / rel).read_text())
    command = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    env = {"PYTHONPATH": str(clone / "src"), "PATH": __import__("os").environ["PATH"]}

    before = subprocess.run(command, cwd=clone, env=env, capture_output=True)
    subprocess.run(
        ["git", "apply", str(package / "solution" / "patch.diff")],
        cwd=clone,
        check=True,
    )
    after = subprocess.run(command, cwd=clone, env=env, capture_output=True)

    assert before.returncode != 0
    assert after.returncode == 0, after.stdout.decode()


# --- refusing to write --------------------------------------------------------


def test_a_rejected_task_is_never_packaged(accepted, tmp_path: Path):
    """The rule that matters most here: no package without every hard check
    passing. Nothing is written, not even the folder.
    """
    outcome, env, settings = accepted
    outcome.accepted = False

    with pytest.raises(PackageError, match="was not accepted"):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)
    assert not (tmp_path / "run").exists()


def test_a_task_marked_accepted_with_a_failed_check_is_not_packaged(
    accepted, tmp_path: Path
):
    """Fail closed: the flag is not trusted; the recorded checks are read too."""
    outcome, env, settings = accepted
    outcome.validation.checks[2].passed = False

    with pytest.raises(PackageError, match="checks did not all pass"):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)
    assert not (tmp_path / "run").exists()


def test_a_task_with_no_recorded_checks_is_not_packaged(accepted, tmp_path: Path):
    """An empty list of checks is not "nothing failed"."""
    outcome, env, settings = accepted
    outcome.validation.checks = []

    with pytest.raises(PackageError):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)


@pytest.mark.parametrize("bad", ["", "../escape", "a/b", "Has Spaces", ".hidden"])
def test_an_id_that_is_not_a_plain_folder_name_is_refused(
    accepted, tmp_path: Path, bad: str
):
    """The id names a folder, so it can never be a path."""
    outcome, env, settings = accepted
    outcome.task_id = bad

    with pytest.raises(PackageError, match="not usable as a folder"):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)


def test_a_test_file_path_outside_the_repository_is_refused(accepted, tmp_path: Path):
    """Model output is data: a path that climbs out is refused here as well as
    when the answer is planned, and nothing is written.
    """
    outcome, env, settings = accepted
    outcome.implementation.test_files = [
        FileContent(path="../../tests/test_x.py", content="x = 1\n")
    ]

    with pytest.raises(UnsafePathError):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)
    assert not (tmp_path / "run").exists()


def test_an_existing_package_is_not_overwritten(package: Path, accepted, tmp_path):
    """Evidence already written is never silently replaced."""
    outcome, env, settings = accepted
    before = (package / "evidence.json").read_text()

    with pytest.raises(PackageError, match="already exists"):
        write_package(tmp_path / "run", outcome, env, settings, MODELS)
    assert (package / "evidence.json").read_text() == before


# --- ids and TOML --------------------------------------------------------------


def test_task_ids_are_ordered_folder_safe_and_bounded():
    """Position first, so folders sort in run order; the title made safe."""
    assert task_id(1, "Add percentage discounts") == "001-add-percentage-discounts"
    assert task_id(12, "Support `--flag` / paths!") == "012-support-flag-paths"
    assert task_id(3, "???") == "003"
    long = task_id(2, "word " * 40)
    assert len(long) <= 52 and long.endswith("-word")
    # A long title is cut between words, not through one.
    assert (
        task_id(2, "Add custom digest algorithm support to HMACAlgorithm")
        == "002-add-custom-digest-algorithm-support-to"
    )
    assert task_id(4, "x" * 80) == "004-" + "x" * 48


def test_toml_strings_survive_quotes_newlines_and_non_ascii():
    """Titles and commands come from models and repositories, so they can hold
    anything. Every value must read back exactly.
    """
    values = {
        "quote": 'say "hi"',
        "backslash": "a\\b",
        "newline": "one\ntwo",
        "unicode": "naïve café 🎉",
        "control": "bell\x07 del\x7f",
        "list": ["a::b[c]", 'x"y'],
        "empty": [],
        "count": 3,
        "flag": True,
    }

    assert tomllib.loads(toml_text({"t": values}))["t"] == values


def test_the_package_as_files_is_exactly_what_is_written_to_disk(
    package: Path, accepted
):
    """A caller that stores packages somewhere else stores `package_files`.
    It must be the same package, file for file, as the one on disk. Only the
    evidence's time of writing may differ.
    """
    outcome, env, settings = accepted

    files = package_files(outcome, env, settings, MODELS)

    on_disk = {
        path.relative_to(package).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(package.rglob("*"))
        if path.is_file()
    }
    assert sorted(files) == sorted(on_disk)

    def without_time(text: str) -> dict:
        return {k: v for k, v in json.loads(text).items() if k != "generated_at"}

    for name in files:
        if name == "evidence.json":
            assert without_time(files[name]) == without_time(on_disk[name])
        else:
            assert files[name] == on_disk[name]


def test_the_package_as_files_is_refused_for_a_rejected_task(accepted):
    """The same refusal as writing to disk: fail closed."""
    outcome, env, settings = accepted
    outcome.accepted = False

    with pytest.raises(PackageError, match="was not accepted"):
        package_files(outcome, env, settings, MODELS)


def test_a_package_can_record_where_it_came_from(accepted):
    """ENG-56. A package that was not written by a run's author says so: an
    edit of an earlier one, say. A generated package has no such record.
    """
    outcome, env, settings = accepted

    plain = json.loads(package_files(outcome, env, settings, MODELS)["evidence.json"])
    edited = json.loads(
        package_files(
            outcome, env, settings, {}, provenance={"origin": "edit", "based_on": 1}
        )["evidence.json"]
    )

    assert "provenance" not in plain
    assert edited["provenance"] == {"origin": "edit", "based_on": 1}
    assert edited["models"] == {}
    assert edited["accepted"] is True
