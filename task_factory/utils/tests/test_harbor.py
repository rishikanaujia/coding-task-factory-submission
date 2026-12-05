"""Tests for writing a task as a Harbor task (docs/SRS.md, TSK-14)."""

from __future__ import annotations

import json
import stat
import tomllib
from pathlib import Path

import pytest

from task_factory.utils import harbor
from task_factory.utils.harbor import (
    LeftOut,
    export,
    patched_paths,
    public_address,
    task_files,
    write_task,
)
from task_factory.utils.task_package import PackageInvalid

BASE = "672971d66a2ef9f85151e53283113f33d642dabd"
PATCH = "--- a/src/shop/cart.py\n+++ b/src/shop/cart.py\n@@ -1 +1 @@\n-a\n+b\n"
TOML = f"""\
[task]
format_version = 1
id = "001-add-discounts"
title = "Add discounts"
type = "feature"
size = "small"
area = "src/shop"

[repository]
name = "shop"
source = "https://github.com/acme/shop.git"
base_commit = "{BASE}"

[environment]
runner = "docker"
python_version = "3.12"
install_cmd = "pip install -e . && pip install pytest"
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


def package(toml: str = TOML, **changes) -> dict:
    files = {
        "instruction.md": "# Add discounts\n\nReduce an amount by a percentage.\n",
        "task.toml": toml,
        "solution/patch.diff": PATCH,
        "evidence.json": json.dumps(EVIDENCE),
        "tests/tests/test_discount.py": TEST_FILE,
    }
    files.update(changes)
    return {path: content for path, content in files.items() if content is not None}


def write_package(folder: Path, files: dict) -> Path:
    for path, content in files.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return folder


# --- one task ---------------------------------------------------------------------


def test_a_task_has_harbors_layout_and_the_packages_own_content():
    """The requirement and the validated patch are copied unchanged; the new
    tests go under tests/files at their paths in the repository.
    """
    folder, files = task_files(package(), "BSD-3-Clause")

    assert folder == "001-add-discounts"
    assert sorted(files) == sorted(
        [
            "instruction.md",
            "task.toml",
            "environment/Dockerfile",
            "environment/grade.py",
            "solution/patch.diff",
            "solution/solve.sh",
            "tests/test.sh",
            "tests/grade.py",
            "tests/fail_to_pass.json",
            "tests/pass_to_pass.json",
            "tests/files/tests/test_discount.py",
        ]
    )
    assert files["instruction.md"] == package()["instruction.md"]
    assert files["solution/patch.diff"] == PATCH
    assert files["tests/files/tests/test_discount.py"] == TEST_FILE
    assert files["environment/grade.py"] == files["tests/grade.py"]
    assert files["tests/grade.py"] == harbor.grader_text()


def test_task_toml_is_harbors_with_the_repository_and_licence_in_metadata():
    """Harbor's own fields, and under [metadata] what the hackathon asks for:
    the repository, the full base commit and the licence as given.
    """
    toml = tomllib.loads(task_files(package(), "BSD-3-Clause")[1]["task.toml"])

    assert toml["schema_version"] == "1.4"
    assert toml["task"]["name"] == "task-factory/shop-001-add-discounts"
    assert toml["verifier"]["environment_mode"] == "shared"
    assert toml["agent"]["user"] == "agent"
    metadata = toml["metadata"]
    assert metadata["repository"] == "https://github.com/acme/shop.git"
    assert metadata["base_commit"] == BASE
    assert metadata["license"] == "BSD-3-Clause"
    assert (metadata["type"], metadata["size"]) == ("feature", "small")


@pytest.mark.parametrize("license", [None, "", "   "])
def test_without_a_licence_the_task_says_not_recorded(license):
    """The package does not record a licence, and none is guessed."""
    toml = tomllib.loads(task_files(package(), license)[1]["task.toml"])

    assert toml["metadata"]["license"] == "not recorded"


def test_test_names_are_written_as_they_were_validated():
    """The same lists as the SWE-bench export: names unchanged; the tests that
    must keep passing are the reliable baseline and the new tests that
    already passed; none is in both lists.
    """
    files = task_files(package())[1]

    assert json.loads(files["tests/fail_to_pass.json"]) == [
        "tests.test_discount::test_discount",
        "tests.test_discount::test_zero",
    ]
    assert json.loads(files["tests/pass_to_pass.json"]) == [
        "tests.test_cart::test_empty",
        "tests.test_cart::test_total",
        "tests.test_discount::test_already_true",
    ]


def test_the_container_clones_the_repository_at_the_base_commit():
    """A package never holds the repository's code, so the image clones it,
    then installs it with the recorded command on the recorded Python.
    """
    dockerfile = task_files(package())[1]["environment/Dockerfile"]

    assert dockerfile.startswith("FROM python:3.12-slim\n")
    assert "git clone --quiet https://github.com/acme/shop.git /app" in dockerfile
    assert f"checkout --quiet --detach {BASE}" in dockerfile
    assert "RUN pip install -e . && pip install pytest\n" in dockerfile
    # The grader's snapshot is taken before the agent's user is given /app.
    assert dockerfile.index("grade.py snapshot") < dockerfile.index("chown")


def test_the_test_command_is_quoted_into_the_grading_script():
    """A recorded command with spaces reaches the grader as one argument."""
    test_sh = task_files(package())[1]["tests/test.sh"]

    assert "--test-cmd 'python -m pytest'" in test_sh


def test_the_same_package_always_gives_the_same_task():
    """Nothing depends on when it was written."""
    assert task_files(package(), "MIT") == task_files(package(), "MIT")


# --- left out ---------------------------------------------------------------------


def test_a_bug_fix_task_is_left_out():
    """It starts from a planted defect; Harbor's task starts from the base
    commit, and the hackathon accepts only feature work.
    """
    with pytest.raises(LeftOut, match="bug-fix"):
        task_files(package(**{"setup/bug.diff": PATCH}))
    with pytest.raises(LeftOut, match="bug-fix"):
        task_files(package(TOML.replace('"feature"', '"bug_fix"')))


@pytest.mark.parametrize(
    "path",
    ["tests/test_cart.py", "tests/data/prices.json", "conftest.py", "src/a_test.py"],
)
def test_a_task_whose_patch_changes_a_file_the_grader_puts_back_is_left_out(path):
    """The grader puts these back as they were, so the reference solution
    would not be graded as it was validated.
    """
    patch = f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"

    with pytest.raises(LeftOut, match="puts back"):
        task_files(package(**{"solution/patch.diff": patch}))


@pytest.mark.parametrize(
    "source", ["/home/someone/code/shop", "git@github.com:acme/shop.git"]
)
def test_a_repository_the_container_cannot_clone_is_left_out(source):
    """A local path, or an address that would need a key."""
    toml = TOML.replace("https://github.com/acme/shop.git", source)

    with pytest.raises(LeftOut, match="clone"):
        task_files(package(toml))


def test_a_credential_in_the_address_never_reaches_the_task():
    """Packages should hold none; one that does is not passed on."""
    toml = TOML.replace("https://", "https://user:secret@")

    files = task_files(package(toml))[1]

    assert not any("secret" in content for content in files.values())
    assert public_address("https://u:p@git.example.com:8443/a/b.git") == (
        "https://git.example.com:8443/a/b.git"
    )


@pytest.mark.parametrize(
    "old, new",
    [
        (BASE, BASE[:12]),
        ('python_version = "3.12"', 'python_version = "3.12; rm -rf /"'),
        ('install_cmd = "pip install -e . && pip install pytest"\n', ""),
        ("fail_to_pass = [", "fail_to_pass = [] \nignored = ["),
    ],
)
def test_a_package_that_cannot_be_written_faithfully_is_refused(old, new):
    """A short commit, a Python version that is not one, a missing install
    command, or no test that must start to pass.
    """
    with pytest.raises(PackageInvalid):
        task_files(package(TOML.replace(old, new)))


def test_patched_paths_reads_every_path_a_patch_names():
    """Both names of a rename count: a patch that moves a test file away
    changes it as surely as one that edits it.
    """
    patch = (
        "diff --git a/src/x.py b/src/x.py\n--- a/src/x.py\n+++ b/src/x.py\n"
        "diff --git a/tests/test_old.py b/src/new.py\nsimilarity index 100%\n"
        "rename from tests/test_old.py\nrename to src/new.py\n"
        "diff --git a/added.py b/added.py\n--- /dev/null\n+++ b/added.py\n"
    )

    assert patched_paths(patch) == {
        "src/x.py",
        "tests/test_old.py",
        "src/new.py",
        "added.py",
    }


def test_a_patch_that_renames_a_test_file_away_is_left_out():
    """Mirrors the gap found while writing this: only the new name was read."""
    patch = (
        "diff --git a/tests/test_cart.py b/src/shop/cart_checks.py\n"
        "similarity index 100%\n"
        "rename from tests/test_cart.py\nrename to src/shop/cart_checks.py\n"
    )

    with pytest.raises(LeftOut, match="puts back"):
        task_files(package(**{"solution/patch.diff": patch}))


# --- writing ------------------------------------------------------------------------


def test_scripts_are_written_executable_and_nothing_is_overwritten(tmp_path: Path):
    """Harbor runs solve.sh and test.sh. A second write of the same task is
    refused and leaves the first as it was.
    """
    folder, files = task_files(package())

    written = write_task(tmp_path, folder, files)

    assert (written / "solution/solve.sh").stat().st_mode & stat.S_IXUSR
    assert (written / "tests/test.sh").stat().st_mode & stat.S_IXUSR
    assert not (written / "task.toml").stat().st_mode & stat.S_IXUSR
    with pytest.raises(FileExistsError):
        write_task(tmp_path, folder, {"task.toml": "changed"})
    assert (written / "task.toml").read_text() == files["task.toml"]
    assert [p.name for p in tmp_path.iterdir()] == [folder]


def test_export_writes_each_task_and_lists_what_was_left_out(tmp_path: Path):
    """A bug-fix package is listed with its reason in the manifest."""
    feature = write_package(tmp_path / "run/tasks/001", package())
    bug_fix = write_package(
        tmp_path / "run/tasks/002",
        package(
            TOML.replace("001-add-discounts", "002-fix-rounding"),
            **{"setup/bug.diff": PATCH},
        ),
    )

    manifest = export([feature, bug_fix], tmp_path / "out", "BSD-3-Clause")

    assert manifest["tasks"] == [{"package": "001", "task": "001-add-discounts"}]
    assert [item["package"] for item in manifest["left_out"]] == ["002"]
    assert "bug-fix" in manifest["left_out"][0]["reason"]
    assert json.loads((tmp_path / "out/manifest.json").read_text()) == manifest
    assert (tmp_path / "out/001-add-discounts/task.toml").is_file()


def test_an_unreadable_package_stops_the_export_before_anything_is_written(
    tmp_path: Path,
):
    """An export is never silently partial."""
    good = write_package(tmp_path / "run/tasks/001", package())
    bad = write_package(
        tmp_path / "run/tasks/002", package(**{"evidence.json": "not json"})
    )

    with pytest.raises(PackageInvalid, match="002"):
        export([good, bad], tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_an_export_into_a_folder_that_has_one_is_refused_whole(tmp_path: Path):
    """Nothing is overwritten, and nothing is added beside the old one."""
    pkg = write_package(tmp_path / "run/tasks/001", package())
    export([pkg], tmp_path / "out")
    before = sorted(p.name for p in (tmp_path / "out").iterdir())

    with pytest.raises(FileExistsError):
        export([pkg], tmp_path / "out")

    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == before


def test_a_package_holding_a_link_is_refused(tmp_path: Path):
    """A link could lead outside the package folder."""
    pkg = write_package(tmp_path / "pkg", package())
    (pkg / "tests/escape.py").symlink_to("/etc/hosts")

    with pytest.raises(PackageInvalid, match="link"):
        export([pkg], tmp_path / "out")


# --- as one download (TSK-15) -----------------------------------------------------


def _unzip(data: bytes) -> tuple[dict[str, str], dict[str, int]]:
    import io
    import zipfile

    archive = zipfile.ZipFile(io.BytesIO(data))
    return (
        {name: archive.read(name).decode() for name in archive.namelist()},
        {info.filename: info.external_attr >> 16 for info in archive.infolist()},
    )


def test_a_download_holds_exactly_what_the_command_line_writes(tmp_path: Path):
    """The same function builds both, so a task downloaded from the web
    application is the task `task-factory harbor` writes, file for file and
    with its scripts executable.
    """
    written = export(
        [write_package(tmp_path / "run/tasks/001", package())],
        tmp_path / "out",
        "BSD-3-Clause",
    )
    on_disk = {
        path.relative_to(tmp_path / "out").as_posix(): path.read_text()
        for path in sorted((tmp_path / "out").rglob("*"))
        if path.is_file() and path.name != harbor.MANIFEST
    }

    files, modes = _unzip(
        harbor.zip_tasks(
            [harbor.Item("t-1", "Add discounts", package(), "BSD-3-Clause")],
            {"task_id": "t-1"},
        )
    )

    assert written["tasks"][0]["task"] == "001-add-discounts"
    assert {k: v for k, v in files.items() if k != harbor.MANIFEST} == on_disk
    assert modes["001-add-discounts/solution/solve.sh"] & stat.S_IXUSR
    assert modes["001-add-discounts/tests/test.sh"] & stat.S_IXUSR
    assert not modes["001-add-discounts/task.toml"] & stat.S_IXUSR


def test_a_download_lists_its_tasks_and_what_was_left_out_with_each_licence():
    """Each task carries its own repository's licence; a bug-fix task is
    listed with the reason, and the same items always give the same bytes.
    """
    bug_fix = package(
        TOML.replace("001-add-discounts", "002-fix-rounding"),
        **{"setup/bug.diff": PATCH},
    )
    items = [
        harbor.Item("t-1", "Add discounts", package(), "MIT"),
        harbor.Item("t-2", "Fix rounding", bug_fix, "MIT"),
    ]

    data = harbor.zip_tasks(items, {"task_set": "Shop", "version": 1})
    files, _ = _unzip(data)

    manifest = json.loads(files[harbor.MANIFEST])
    assert (manifest["task_set"], manifest["format"]) == ("Shop", "Harbor 0.25 tasks")
    assert manifest["tasks"] == [
        {
            "folder": "001-add-discounts",
            "task_id": "t-1",
            "title": "Add discounts",
            "license": "MIT",
        }
    ]
    assert [t["task_id"] for t in manifest["left_out"]] == ["t-2"]
    meta = tomllib.loads(files["001-add-discounts/task.toml"])["metadata"]
    assert meta["license"] == "MIT"
    assert harbor.zip_tasks(items, {"task_set": "Shop", "version": 1}) == data


def test_a_download_with_nothing_to_hold_or_an_unreadable_package_is_refused():
    """Fail closed: never an empty zip, never one silently without a task."""
    bug_fix = package(**{"setup/bug.diff": PATCH})
    with pytest.raises(LeftOut, match="bug-fix"):
        harbor.zip_tasks([harbor.Item("t", "Fix", bug_fix)], {})
    with pytest.raises(PackageInvalid):
        harbor.zip_tasks(
            [
                harbor.Item("t-1", "Add", package()),
                harbor.Item("t-2", "Broken", {"task.toml": "[task]\n"}),
            ],
            {},
        )
