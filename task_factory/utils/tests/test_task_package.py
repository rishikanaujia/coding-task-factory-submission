"""Tests for reading a stored package and building a download from it."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from task_factory.utils.task_package import (
    PackageInvalid,
    check_files,
    read,
    safe_path,
    zip_package,
    zip_packages,
)

EVIDENCE = {
    "accepted": True,
    "task_id": "001-add-discounts",
    "checks": [{"name": "patch_applies", "passed": True, "hard": True, "detail": "ok"}],
    "tests": {"fail_to_pass": ["t::a"], "pass_to_pass": []},
    "baseline": {
        "runs": 2,
        "reliably_passing": 2,
        "reliably_passing_tests": ["x::one", "x::two"],
        "failing_tests": [],
        "flaky_tests": [],
    },
}


def _package(**changes) -> dict:
    files = {
        "instruction.md": "Add discounts.\n",
        "task.toml": '[task]\nid = "001-add-discounts"\n',
        "solution/patch.diff": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n",
        "evidence.json": json.dumps(EVIDENCE),
        "tests/tests/test_discount.py": "def test_a():\n    assert True\n",
    }
    files.update(changes)
    return {path: content for path, content in files.items() if content is not None}


def _names(data: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


# --- what counts as a package ----------------------------------------------------


def test_a_whole_package_is_accepted_as_it_is():
    """Nothing is changed or dropped on the way through."""
    files = _package()

    assert check_files(files) == files


@pytest.mark.parametrize(
    "missing",
    ["instruction.md", "task.toml", "solution/patch.diff", "evidence.json"],
)
def test_a_package_missing_a_required_file_is_refused(missing):
    """Fail closed: a damaged record is an error, not a partial download."""
    with pytest.raises(PackageInvalid, match="missing"):
        check_files(_package(**{missing: None}))


def test_a_package_without_tests_or_with_nothing_in_it_is_refused():
    """A task without tests is not a task; an empty patch changes nothing."""
    with pytest.raises(PackageInvalid, match="no test files"):
        check_files(_package(**{"tests/tests/test_discount.py": None}))
    with pytest.raises(PackageInvalid, match="empty"):
        check_files(_package(**{"solution/patch.diff": "  \n"}))
    with pytest.raises(PackageInvalid, match="empty"):
        check_files(_package(**{"instruction.md": ""}))


@pytest.mark.parametrize("stored", [None, {}, [], "text", 7])
def test_a_task_with_no_stored_package_is_refused(stored):
    """A rejected task, or a record that is not a mapping at all."""
    with pytest.raises(PackageInvalid, match="no stored package"):
        check_files(stored)


def test_content_that_is_not_text_is_refused():
    """The record came from a database column that could hold anything."""
    with pytest.raises(PackageInvalid, match="not text"):
        check_files(_package(**{"task.toml": {"nested": 1}}))


@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "tests/../../outside.py",
        "/etc/passwd",
        "tests//double.py",
        "tests/./dot.py",
        "tests/",
        "C:/windows/file",
        "tests\\back.py",
        "tests/new\nline.py",
        "",
        7,
    ],
)
def test_a_path_that_could_leave_the_folder_is_refused(path):
    """A zip holding such a path could write outside where it is unpacked.
    The message does not repeat the path.
    """
    with pytest.raises(PackageInvalid) as refused:
        safe_path(path)
    if isinstance(path, str) and len(path) > 3:
        assert path not in str(refused.value)


def test_a_package_with_one_unsafe_path_is_refused_whole():
    """Not downloaded with that file left out."""
    with pytest.raises(PackageInvalid, match="outside the package"):
        zip_package(_package(**{"tests/../../evil.py": "x"}))


# --- what a page shows -------------------------------------------------------------


def test_reading_a_package_gives_what_its_page_shows():
    """The requirement, the patch, the tests at their repository paths, and
    the evidence without the long lists of existing test names.
    """
    view = read(_package())

    assert view.instruction == "Add discounts.\n"
    assert view.patch.startswith("--- a/x")
    assert view.setup_patch == ""
    assert view.tests == {"tests/test_discount.py": "def test_a():\n    assert True\n"}
    assert view.evidence["checks"][0]["name"] == "patch_applies"
    assert view.evidence["baseline"] == {"runs": 2, "reliably_passing": 2}


def test_a_bug_fix_package_carries_the_patch_that_plants_the_defect():
    """Shown on the page beside the reference patch."""
    view = read(_package(**{"setup/bug.diff": "--- a/y\n+++ b/y\n"}))

    assert view.setup_patch == "--- a/y\n+++ b/y\n"


@pytest.mark.parametrize("evidence", ["not json {", "[1, 2]", '"text"'])
def test_evidence_that_cannot_be_read_is_refused(evidence):
    """The page never shows a task with made-up or missing evidence, and the
    download refuses the same package: a package must not be unusable on its
    page and handed out anyway.
    """
    damaged = _package(**{"evidence.json": evidence})

    with pytest.raises(PackageInvalid, match="evidence"):
        read(damaged)
    with pytest.raises(PackageInvalid, match="evidence"):
        zip_package(damaged)


# --- downloads ---------------------------------------------------------------------


def test_a_download_holds_exactly_the_stored_files_unchanged():
    """Byte for byte, so an unpacked download is the package."""
    files = _package(**{"setup/bug.diff": "--- a/y\n+++ b/y\n"})

    archive = zipfile.ZipFile(io.BytesIO(zip_package(files)))

    assert sorted(archive.namelist()) == sorted(files)
    for name, content in files.items():
        assert archive.read(name).decode("utf-8") == content


def test_the_same_package_downloads_as_the_same_bytes():
    """Whatever order the record's files come in, and whenever it is asked
    for: two downloads can be compared.
    """
    files = _package()
    reordered = dict(reversed(list(files.items())))

    assert zip_package(files) == zip_package(reordered)


def test_text_that_is_not_ascii_survives_the_download():
    """A requirement in another language, or a test with such a string."""
    files = _package(**{"instruction.md": "Añadir descuentos: 割引 ✓\n"})

    archive = zipfile.ZipFile(io.BytesIO(zip_package(files)))

    assert (
        archive.read("instruction.md").decode("utf-8") == "Añadir descuentos: 割引 ✓\n"
    )


def test_several_packages_go_in_a_folder_each():
    """A selection: one zip, a folder per task."""
    data = zip_packages(
        [
            ("shop/20261128-101500-001-add-discounts", _package()),
            ("shop/20261128-111500-001-add-discounts", _package()),
        ]
    )

    names = _names(data)
    assert "shop/20261128-101500-001-add-discounts/instruction.md" in names
    assert "shop/20261128-111500-001-add-discounts/solution/patch.diff" in names
    assert len(names) == 10
    assert names == sorted(names)


def test_two_tasks_may_not_share_a_folder_and_a_folder_must_be_safe():
    """One would overwrite the other when unpacked."""
    with pytest.raises(PackageInvalid, match="same folder"):
        zip_packages([("a", _package()), ("a", _package())])
    with pytest.raises(PackageInvalid, match="outside the package"):
        zip_packages([("../a", _package())])


def test_one_unusable_package_refuses_the_whole_selection():
    """A download never silently leaves a task out."""
    with pytest.raises(PackageInvalid):
        zip_packages([("a", _package()), ("b", _package(**{"task.toml": None}))])
    with pytest.raises(PackageInvalid, match="nothing to download"):
        zip_packages([])


def test_a_download_can_carry_a_file_about_itself_at_the_top():
    """A list of what is in it, beside the tasks' folders. It may not take a
    package's place, nor sit inside a folder.
    """
    package = _package()

    data = zip_packages([("a", package)], {"contents.json": "{}\n"})

    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert "contents.json" in names and "a/instruction.md" in names
    for path in ("a/instruction.md", "a/extra.json", "../x.json", "/x.json"):
        with pytest.raises(PackageInvalid):
            zip_packages([("a", package)], {path: "x"})
