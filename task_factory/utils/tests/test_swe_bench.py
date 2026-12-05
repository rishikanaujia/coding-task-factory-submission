"""Tests for writing a task as a record in the shape SWE-bench uses."""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from task_factory.utils import swe_bench
from task_factory.utils.swe_bench import (
    Item,
    LeftOut,
    export,
    patch_adding,
    record,
    repository_of,
)
from task_factory.utils.task_package import PackageInvalid

PATCH = "--- a/src/shop/cart.py\n+++ b/src/shop/cart.py\n@@ -1 +1 @@\n-a\n+b\n"
TOML = """\
[task]
format_version = 1
id = "001-add-discounts"
title = "Add discounts"
type = "feature"
size = "small"

[repository]
name = "shop"
source = "https://github.com/acme/shop.git"
base_commit = "672971d66a2ef9f85151e53283113f33d642dabd"

[environment]
runner = "docker"
python_version = "3.12"
install_cmd = "pip install -e ."
test_cmd = "python -m pytest"

[tests]
files = ["tests/test_discount.py"]
fail_to_pass = ["tests.test_discount::test_discount", "tests.test_discount::test_zero"]
pass_to_pass = ["tests.test_discount::test_already_true"]
"""
EVIDENCE = {
    "accepted": True,
    "baseline": {
        "reliably_passing": 2,
        "reliably_passing_tests": [
            "tests.test_cart::test_total",
            "tests.test_cart::test_empty",
        ],
    },
}
TEST_FILE = "def test_discount():\n    assert True\n"
WHEN = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)


def package(**changes) -> dict:
    files = {
        "instruction.md": "# Add discounts\n\nReduce an amount by a percentage.\n",
        "task.toml": TOML,
        "solution/patch.diff": PATCH,
        "evidence.json": json.dumps(EVIDENCE),
        "tests/tests/test_discount.py": TEST_FILE,
    }
    files.update(changes)
    return {path: content for path, content in files.items() if content is not None}


def item(files=None, task_id: str = "0f3a9c1e-aaaa-bbbb-cccc-000000000001", **values):
    return Item(
        task_id=task_id,
        revision=values.pop("revision", 2),
        title=values.pop("title", "Add discounts"),
        created_at=WHEN,
        files=package() if files is None else files,
    )


def _unzip(data: bytes) -> dict[str, str]:
    archive = zipfile.ZipFile(io.BytesIO(data))
    return {name: archive.read(name).decode() for name in archive.namelist()}


# --- a record --------------------------------------------------------------------


def test_a_record_has_swe_benchs_fields_each_from_the_package():
    """TSK-09. The field names are SWE-bench's; every value comes from the
    stored package, and the patch is the validated patch, byte for byte.
    """
    made = record(item())

    assert sorted(made) == sorted(
        [
            "instance_id",
            "repo",
            "base_commit",
            "problem_statement",
            "hints_text",
            "created_at",
            "patch",
            "test_patch",
            "FAIL_TO_PASS",
            "PASS_TO_PASS",
            "version",
            "environment_setup_commit",
            "task_factory",
        ]
    )
    assert made["instance_id"] == "acme__shop-0f3a9c1e-r2"
    assert made["repo"] == "acme/shop"
    assert made["base_commit"] == "672971d66a2ef9f85151e53283113f33d642dabd"
    assert made["environment_setup_commit"] == made["base_commit"]
    assert made["problem_statement"] == package()["instruction.md"]
    assert made["patch"] == PATCH
    assert made["created_at"] == "2026-11-28T10:00:00+00:00"
    assert (made["hints_text"], made["version"]) == ("", "")


def test_test_names_are_written_as_they_were_validated():
    """SWE-bench keeps the two lists as text holding a JSON list. The names
    are the report's own, not rewritten. Tests that must keep passing are
    the new ones that already passed and the existing ones that passed
    reliably; none is in both lists.
    """
    made = record(item())

    assert json.loads(made["FAIL_TO_PASS"]) == [
        "tests.test_discount::test_discount",
        "tests.test_discount::test_zero",
    ]
    assert json.loads(made["PASS_TO_PASS"]) == [
        "tests.test_cart::test_empty",
        "tests.test_cart::test_total",
        "tests.test_discount::test_already_true",
    ]
    assert isinstance(made["FAIL_TO_PASS"], str)
    assert made["task_factory"]["test_id_format"] == "junit: <classname>::<name>"


def test_a_record_carries_how_its_repository_is_installed_and_tested():
    """The official harness would not know. Kept apart, under one key."""
    assert record(item())["task_factory"] == {
        "task_id": "0f3a9c1e-aaaa-bbbb-cccc-000000000001",
        "revision": 2,
        "title": "Add discounts",
        "type": "feature",
        "size": "small",
        "python_version": "3.12",
        "install_cmd": "pip install -e .",
        "test_cmd": "python -m pytest",
        "test_files": ["tests/test_discount.py"],
        "test_id_format": "junit: <classname>::<name>",
    }


def test_the_same_package_always_gives_the_same_record_and_the_same_download():
    """Nothing in it depends on when it was asked for."""
    assert record(item()) == record(item())
    assert export([item()], {"task_set": "A"}) == export([item()], {"task_set": "A"})


@pytest.mark.parametrize(
    "source, expected",
    [
        ("https://github.com/acme/shop.git", ("acme/shop", "acme__shop")),
        ("https://github.com/acme/shop", ("acme/shop", "acme__shop")),
        ("https://gitlab.example.com/acme/shop.git", ("acme/shop", "acme__shop")),
        # A credential in an address never reaches a record.
        ("https://user:secret@github.com/acme/shop.git", ("acme/shop", "acme__shop")),
        (
            "https://user:secret@git.example.com/team/group/shop.git",
            ("https://git.example.com/team/group/shop.git", "shop"),
        ),
        ("/home/someone/code/shop", ("shop", "shop")),
    ],
)
def test_the_repository_is_named_without_anything_private(source, expected):
    """Owner and name where the address has them; otherwise the address
    with no credential; and for a local path only its name.
    """
    assert repository_of(source, "shop") == expected


# --- the tests as a patch ----------------------------------------------------------


def test_the_test_patch_adds_exactly_the_packages_test_files(tmp_path: Path):
    """Applied by Git to an empty tree, it leaves the test files as the
    package has them: several files, one without a final newline, one
    empty, in folders that do not exist yet.
    """
    tests = {
        "tests/test_discount.py": TEST_FILE,
        "tests/deep/test_more.py": "import x\n\n\ndef test_b():\n    pass",
        "tests/deep/__init__.py": "",
        "tests/one_line.py": "X = 1\n",
    }
    patch = patch_adding(tests)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "t.patch").write_text(patch, encoding="utf-8")

    subprocess.run(["git", "apply", "t.patch"], cwd=tmp_path, check=True)

    for path, content in tests.items():
        assert (tmp_path / path).read_text(encoding="utf-8") == content
    assert patch == patch_adding(dict(reversed(tests.items())))
    assert patch.count("new file mode 100644") == 4


def test_the_record_holds_the_test_patch_for_its_own_files():
    """Paths as they are in the repository, not as the package stores them."""
    made = record(item())

    assert made["test_patch"] == (
        "diff --git a/tests/test_discount.py b/tests/test_discount.py\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/tests/test_discount.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_discount():\n"
        "+    assert True\n"
    )


# --- what cannot be a record -------------------------------------------------------


def test_a_bug_fix_task_is_left_out_and_says_why():
    """Its starting state is the base commit plus a planted defect, which
    the shape has no place for.
    """
    files = package(**{"setup/bug.diff": PATCH})

    with pytest.raises(LeftOut, match="planted defect"):
        record(item(files))


@pytest.mark.parametrize(
    "changes",
    [
        {"task.toml": "not toml ["},
        {"task.toml": '[task]\nid = "x"\n'},
        {
            "task.toml": TOML.replace(
                'base_commit = "672971d66a2ef9f85151e53283113f33d642dabd"\n', ""
            )
        },
        {"task.toml": TOML.replace("fail_to_pass = [", "fail_to_pass_x = [")},
        {"task.toml": TOML.split("fail_to_pass")[0] + "fail_to_pass = []\n"},
        {"evidence.json": json.dumps({"accepted": True})},
        {"evidence.json": json.dumps({"baseline": {"reliably_passing_tests": "many"}})},
        {"solution/patch.diff": None},
        {"tests/tests/test_discount.py": None},
    ],
)
def test_a_package_that_does_not_say_what_a_record_needs_is_refused(changes):
    """Fail closed: never a record with a field made up or left empty."""
    with pytest.raises(PackageInvalid):
        record(item(package(**changes)))


# --- the download ------------------------------------------------------------------


def test_the_download_is_the_records_a_readme_and_a_manifest():
    """One record a line; the README says what the records are not; the
    manifest says what the download was made from and what is in it.
    """
    other = "1b2c3d4e-aaaa-bbbb-cccc-000000000002"
    files = _unzip(
        export(
            [item(), item(task_id=other, title="Count items")],
            {"task_set": "Storefront", "version": 3},
        )
    )

    assert sorted(files) == ["README.md", "manifest.json", "tasks.jsonl"]
    lines = files["tasks.jsonl"].splitlines()
    assert [json.loads(line)["instance_id"] for line in lines] == [
        "acme__shop-0f3a9c1e-r2",
        "acme__shop-1b2c3d4e-r2",
    ]
    assert json.loads(lines[0]) == record(item())
    assert (
        "not a claim that the\nofficial SWE-bench harness runs them"
        in files["README.md"]
    )
    manifest = json.loads(files["manifest.json"])
    assert (manifest["task_set"], manifest["version"]) == ("Storefront", 3)
    assert [r["title"] for r in manifest["records"]] == ["Add discounts", "Count items"]
    assert manifest["left_out"] == []
    assert manifest["format"] == "SWE-bench style records"


def test_a_task_that_does_not_fit_is_left_out_and_listed_with_the_reason():
    """The others are exported, and the download says what is missing."""
    bug = item(
        package(**{"setup/bug.diff": PATCH}),
        task_id="9z-bug-fix",
        title="Fix rounding",
    )

    files = _unzip(export([item(), bug], {}))

    assert len(files["tasks.jsonl"].splitlines()) == 1
    (left_out,) = json.loads(files["manifest.json"])["left_out"]
    assert (left_out["task_id"], left_out["title"]) == ("9z-bug-fix", "Fix rounding")
    assert left_out["reason"] == swe_bench.BUG_FIX_LEFT_OUT


def test_a_download_is_never_empty_and_never_partial_for_a_package_it_cannot_read():
    """Every task left out: refused, saying why. One unreadable package:
    nothing at all, not the rest.
    """
    bug = item(package(**{"setup/bug.diff": PATCH}))

    with pytest.raises(PackageInvalid, match="none of these tasks"):
        export([bug], {})
    with pytest.raises(PackageInvalid, match="there are none"):
        export([], {})
    with pytest.raises(PackageInvalid):
        export(
            [item(), item(package(**{"task.toml": "broken ["}), task_id="other-id")], {}
        )


def test_two_tasks_may_not_share_an_instance_id():
    """An id names one record."""
    with pytest.raises(PackageInvalid, match="same instance_id"):
        export([item(), item()], {})
