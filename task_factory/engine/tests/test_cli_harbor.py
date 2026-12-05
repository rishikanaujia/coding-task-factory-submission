"""Tests for `task-factory harbor` (docs/SRS.md, TSK-14)."""

from __future__ import annotations

import json
from pathlib import Path

from task_factory.engine import cli

BASE = "672971d66a2ef9f85151e53283113f33d642dabd"
TOML = f"""\
[task]
format_version = 1
id = "{{id}}"
title = "Add discounts"
type = "{{type}}"
size = "small"

[repository]
name = "shop"
source = "https://github.com/acme/shop.git"
base_commit = "{BASE}"

[environment]
runner = "docker"
python_version = "3.12"
install_cmd = "pip install -e ."
test_cmd = "python -m pytest"

[tests]
files = ["tests/test_discount.py"]
fail_to_pass = ["tests.test_discount::test_discount"]
"""


PATCH = "--- a/src/shop.py\n+++ b/src/shop.py\n@@ -1 +1 @@\n-a\n+b\n"


def _package(folder: Path, task_id: str, task_type: str = "feature") -> Path:
    files = {
        "instruction.md": "# Add discounts\n",
        "task.toml": TOML.replace("{id}", task_id).replace("{type}", task_type),
        "solution/patch.diff": PATCH,
        "evidence.json": json.dumps({"baseline": {"reliably_passing_tests": []}}),
        "tests/tests/test_discount.py": "def test_discount():\n    pass\n",
    }
    for path, content in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(content)
    return folder


def test_a_runs_tasks_are_written_with_the_licence_given(tmp_path: Path, capsys):
    """Every package in the run's tasks folder; a bug fix is left out and
    said so; the exit code is 0 because something was written.
    """
    run = tmp_path / "run_1"
    _package(run / "tasks/001-add", "001-add")
    _package(run / "tasks/002-fix", "002-fix", "bug_fix")

    code = cli.main(
        ["harbor", str(run), "--out", str(tmp_path / "out"), "--license", "MIT"]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "WRITTEN" in out and "LEFT OUT  002-fix" in out
    assert "Licence: MIT." in out
    assert 'license = "MIT"' in (tmp_path / "out/001-add/task.toml").read_text()


def test_one_package_can_be_written_and_the_default_folder_is_named_after_it(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "pkg", "001-add")

    assert cli.main(["harbor", "pkg"]) == 0
    assert (tmp_path / "harbor/pkg/001-add/tests/test.sh").is_file()


def test_nothing_written_exits_one(tmp_path: Path, capsys):
    """As a run that accepts nothing: a script depending on it should fail."""
    _package(tmp_path / "run/tasks/001", "001", "bug_fix")

    code = cli.main(["harbor", str(tmp_path / "run"), "--out", str(tmp_path / "o")])

    assert code == 1
    assert "0 Harbor task(s)" in capsys.readouterr().out


def test_a_folder_that_is_not_a_run_or_a_package_is_an_error(tmp_path: Path, capsys):
    code = cli.main(["harbor", str(tmp_path), "--out", str(tmp_path / "o")])

    assert code == 1
    assert capsys.readouterr().err.startswith("error: ")


def test_writing_over_an_earlier_export_is_an_error(tmp_path: Path, capsys):
    """Never overwritten; said as an error, without a traceback."""
    _package(tmp_path / "pkg", "001-add")
    args = ["harbor", str(tmp_path / "pkg"), "--out", str(tmp_path / "o")]
    assert cli.main(args) == 0

    assert cli.main(args) == 1
    assert "already exists" in capsys.readouterr().err
