"""Tests for reading a package back and re-validating it (`task-factory validate`).

A real package is written by a run on the shop repository, then validated as
written and after being tampered with in different ways.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from task_factory.engine import cli, pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import EngineError, PackageError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import TaskSpecList
from task_factory.engine.report import new_run_dir
from task_factory.engine.runner import LocalRunner
from task_factory.engine.stages.package import read_package

pytestmark = pytest.mark.usefixtures("isolated_cli")


@pytest.fixture
def package(shop_repo: Path, tmp_path: Path, discount_spec, make_impl) -> Path:
    """A package on disk, written by a run."""
    out = new_run_dir(tmp_path / "runs")
    pipeline.run(
        str(shop_repo),
        None,
        1,
        EngineSettings(),
        FakeLLM([TaskSpecList(tasks=[discount_spec])]),
        FakeLLM([make_impl()]),
        LocalRunner(),
        tmp_path / "work",
        out,
    )
    return out / "tasks" / "001-add-percentage-discounts"


def _validate(package: Path, shop_repo: Path, *extra: str) -> int:
    return cli.main(
        [
            "validate",
            str(package),
            "--repo",
            str(shop_repo),
            "--runner",
            "local",
            *extra,
        ]
    )


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_a_package_reads_back_as_it_was_written(package: Path, shop_repo: Path):
    """Commit, commands, requirement, patch and tests all survive the round trip."""
    task = read_package(package)

    assert task.task_id == "001-add-percentage-discounts"
    assert task.title == "Add percentage discounts"
    assert len(task.base_commit) == 40
    assert task.test_cmd == "python -m pytest"
    assert "apply_discount" in task.instruction
    assert task.patch.startswith("diff --git a/src/shop/cart.py")
    assert list(task.tests) == ["tests/test_discount.py"]


def test_an_untouched_package_is_valid(package: Path, shop_repo: Path, capsys):
    """ENG-36: the six checks pass again, from the package's contents alone."""
    code = _validate(package, shop_repo)

    out = capsys.readouterr().out
    assert code == 0
    assert "Package:    001-add-percentage-discounts: Add percentage discounts" in out
    assert out.count("[pass]") == 6
    assert "VALID: every check passes." in out


def test_validation_does_not_rely_on_the_evidence_file(package: Path, shop_repo: Path):
    """The evidence is a claim; re-validation measures. With the evidence
    deleted, or rewritten to say everything failed, the result is the same.
    """
    (package / "evidence.json").write_text('{"accepted": false, "checks": []}')
    assert _validate(package, shop_repo) == 0

    (package / "evidence.json").unlink()
    assert _validate(package, shop_repo) == 0


def test_a_package_whose_patch_no_longer_solves_the_task_is_not_valid(
    package: Path, shop_repo: Path, capsys
):
    """The patch still applies, but its arithmetic was changed, so the new
    tests fail with it. Exit code 1 and the failing check named.
    """
    _edit(package / "solution" / "patch.diff", "(100 - percent)", "(100 + percent)")

    code = _validate(package, shop_repo, "--json")

    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["valid"] is False
    failed = [c["name"] for c in result["checks"] if not c["passed"]]
    assert failed == ["new_tests_pass_with_patch"]


def test_a_package_whose_tests_were_weakened_is_not_valid(
    package: Path, shop_repo: Path, capsys
):
    """The tests were replaced with ones that pass without the change, so they
    no longer show the task was done.
    """
    (package / "tests" / "tests" / "test_discount.py").write_text(
        "from shop.cart import total\n\n\n"
        "def test_total():\n    assert total([2]) == 2\n"
    )

    code = _validate(package, shop_repo)

    assert code == 1
    assert "[FAIL] new_tests_fail_without_patch" in capsys.readouterr().out


def test_a_package_whose_patch_does_not_apply_is_not_valid(
    package: Path, shop_repo: Path, capsys
):
    """The context lines no longer match the repository."""
    _edit(package / "solution" / "patch.diff", " def total(prices):", " def sum_of(p):")

    code = _validate(package, shop_repo)

    out = capsys.readouterr().out
    assert code == 1
    assert "[FAIL] patch_applies" in out
    assert "NOT VALID" in out


def test_a_package_for_a_commit_the_repository_lacks_is_an_error(
    package: Path, shop_repo: Path, capsys
):
    """Validated against the wrong repository, or a rewritten history."""
    task = read_package(package)
    _edit(package / "task.toml", task.base_commit, "0" * 40)

    code = _validate(package, shop_repo)

    assert code == 1
    assert "error:" in capsys.readouterr().err


def test_the_repository_recorded_in_the_package_is_the_default(
    package: Path, shop_repo: Path, capsys
):
    """Without --repo, the address in task.toml is used."""
    assert read_package(package).source == str(shop_repo)

    code = cli.main(["validate", str(package), "--runner", "local"])

    assert code == 0


def test_validate_uses_no_model(package: Path, shop_repo: Path, monkeypatch):
    """Re-validation is deterministic: building a model client is an error."""

    def no_models(name: str):
        raise AssertionError(f"validate asked for the {name} model")

    monkeypatch.setattr(cli, "client_for_agent", no_models)

    assert _validate(package, shop_repo) == 0


@pytest.mark.parametrize(
    "missing", ["task.toml", "instruction.md", "solution/patch.diff", "tests"]
)
def test_a_package_with_a_part_missing_is_refused(package: Path, missing: str):
    """Fail closed: an incomplete package is not validated as far as possible,
    it is refused.
    """
    target = package / missing
    if target.is_dir():
        for path in sorted(target.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        target.rmdir()
    else:
        target.unlink()

    with pytest.raises(PackageError):
        read_package(package)


def test_a_package_with_malformed_details_is_refused(package: Path):
    """task.toml that is not TOML, or lacks a required field."""
    original = (package / "task.toml").read_text()

    (package / "task.toml").write_text("this is [not toml")
    with pytest.raises(PackageError, match="not a readable task package"):
        read_package(package)

    (package / "task.toml").write_text(original.replace("base_commit", "other_key"))
    with pytest.raises(PackageError, match="base_commit is missing"):
        read_package(package)


def test_a_package_cannot_point_its_tests_outside_itself(package: Path):
    """Paths in a package are data from disk, checked like a model's: a test
    path that climbs out of the package, or is not a test file, is refused.
    """
    original = (package / "task.toml").read_text()

    (package / "task.toml").write_text(
        original.replace('"tests/test_discount.py"', '"../../../etc/passwd"')
    )
    with pytest.raises(EngineError):
        read_package(package)

    (package / "task.toml").write_text(
        original.replace('"tests/test_discount.py"', '"src/shop/cart.py"')
    )
    with pytest.raises(PackageError, match="is not a test file path"):
        read_package(package)


def test_validating_a_folder_that_is_not_a_package_reports_an_error(
    tmp_path: Path, capsys
):
    """A clear message and exit code 1, not a traceback."""
    code = cli.main(["validate", str(tmp_path), "--runner", "local"])

    assert code == 1
    assert "is not a readable task package" in capsys.readouterr().err
