"""Tests for a workspace's sandbox limits and export settings, and for what
a download leaves out under them.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from task_factory.utils import export_settings as exports
from task_factory.utils import sandbox_limits as sandbox
from task_factory.utils import swe_bench, task_package
from task_factory.utils.tests.test_swe_bench import item, package

NO_CEILING = sandbox.ceilings({})


def limits(**changes) -> dict:
    return {**sandbox.RECOMMENDED, **changes}


def settings(**changes) -> dict:
    return {**exports.RECOMMENDED, **changes}


# --- sandbox limits ----------------------------------------------------------------


def test_a_workspace_with_no_limits_of_its_own_has_the_recommended_ones():
    """And changing what was read does not change the recommended ones."""
    read = sandbox.read(None)

    assert read == {
        "time_limit_minutes": 15,
        "memory_gb": 4,
        "cpus": 2,
        "python_versions": ["3.9", "3.10", "3.11", "3.12", "3.13"],
    }
    read["python_versions"].append("2.7")
    assert "2.7" not in sandbox.RECOMMENDED["python_versions"]


def test_limits_within_their_ranges_are_kept_and_versions_put_in_order():
    """In the product's own order, whatever order they were given in."""
    checked = sandbox.check(
        limits(
            time_limit_minutes=60, memory_gb=1, cpus=8, python_versions=["3.13", "3.11"]
        )
    )

    assert checked["python_versions"] == ["3.11", "3.13"]
    assert (checked["time_limit_minutes"], checked["memory_gb"], checked["cpus"]) == (
        60,
        1,
        8,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"time_limit_minutes": 0},
        {"time_limit_minutes": 61},
        {"memory_gb": 17},
        {"cpus": 0},
        {"cpus": 2.5},
        {"memory_gb": True},
        {"memory_gb": "4"},
        {"python_versions": []},
        {"python_versions": ["3.12", "3.12"]},
        {"python_versions": ["2.7"]},
        {"python_versions": "3.12"},
        {"extra": 1},
    ],
)
def test_limits_that_make_no_sense_are_refused(changes):
    """Out of range, not a whole number, no version, one twice, one the
    server cannot build on, or a name that is not a limit.
    """
    with pytest.raises(sandbox.LimitsInvalid):
        sandbox.check(limits(**changes))


def test_a_record_with_something_missing_is_refused_not_filled_in():
    """Fail closed: never patched up with recommended values."""
    stored = limits()
    del stored["memory_gb"]

    with pytest.raises(sandbox.LimitsInvalid):
        sandbox.read(stored)
    with pytest.raises(sandbox.LimitsInvalid):
        sandbox.read("fifteen minutes")


def test_whoever_runs_the_server_can_lower_the_ceilings():
    """A value above the ceiling is refused when saved. One saved before
    the ceiling was lowered is held to it when used.
    """
    ceiling = sandbox.ceilings({"SANDBOX_MAX_MEMORY_GB": "8", "SANDBOX_MAX_CPUS": "4"})

    assert ceiling == {"time_limit_minutes": 60, "memory_gb": 8, "cpus": 4}
    assert NO_CEILING == {"time_limit_minutes": 60, "memory_gb": 16, "cpus": 8}
    with pytest.raises(sandbox.LimitsInvalid, match="memory_gb must be from 1 to 8"):
        sandbox.check(limits(memory_gb=12), ceiling)
    assert sandbox.check(limits(memory_gb=8), ceiling)["memory_gb"] == 8
    held = sandbox.in_force(
        limits(memory_gb=16, cpus=8, time_limit_minutes=30), ceiling
    )
    assert (held["memory_gb"], held["cpus"], held["time_limit_minutes"]) == (8, 4, 30)


@pytest.mark.parametrize("value", ["lots", "0", "17", "-1", "4.5"])
def test_a_ceiling_that_cannot_be_read_is_an_error_not_no_ceiling(value):
    """A limit above what the machine has would follow."""
    with pytest.raises(sandbox.LimitsInvalid, match="SANDBOX_MAX_MEMORY_GB"):
        sandbox.ceilings({"SANDBOX_MAX_MEMORY_GB": value})


# --- export settings ---------------------------------------------------------------


def test_a_workspace_with_no_export_settings_downloads_whole_packages():
    """The recommended settings: everything in, approved only, editors."""
    read = exports.read(None)

    assert read == {
        "default_format": "packages",
        "include_patch": True,
        "include_evidence": True,
        "include_models": True,
        "only_approved": True,
        "viewers_can_download": False,
    }
    assert exports.left_out(read) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"default_format": "pdf"},
        {"include_patch": "no"},
        {"only_approved": 1},
        {"send_to_bucket": True},
    ],
)
def test_export_settings_that_make_no_sense_are_refused(changes):
    """A format there is not, a switch that is not on or off, a name that
    is not a setting; and a record with one missing.
    """
    with pytest.raises(exports.SettingsInvalid):
        exports.check(settings(**changes))
    missing = settings()
    del missing["only_approved"]
    with pytest.raises(exports.SettingsInvalid):
        exports.read(missing)


def test_the_evidence_goes_whenever_the_patch_does():
    """It can show a solver's patch and how the reference change was
    judged, which would give the patch away.
    """
    assert exports.left_out(settings(include_patch=False)) == [
        "reference patch",
        "validation evidence",
    ]
    assert exports.left_out(settings(include_evidence=False)) == ["validation evidence"]
    assert exports.left_out(settings(include_models=False)) == ["models and settings"]
    # With no evidence there is nothing to take the models out of.
    assert exports.left_out(settings(include_evidence=False, include_models=False)) == [
        "validation evidence"
    ]


# --- what a download leaves out ----------------------------------------------------


def _evidence(**more) -> str:
    evidence = {
        "accepted": True,
        "checks": [{"name": "blind_solve", "data": {"solver_patch": "SOLVER-PATCH"}}],
        "models": {"author": {"model": "some-model"}},
        "settings": {"max_repairs": 2},
        "baseline": {"reliably_passing_tests": ["x::one"]},
        **more,
    }
    return json.dumps(evidence)


def _files(data: bytes) -> dict[str, str]:
    archive = zipfile.ZipFile(io.BytesIO(data))
    return {name: archive.read(name).decode() for name in archive.namelist()}


def test_with_nothing_left_out_a_download_is_exactly_the_stored_package():
    """The settings change nothing unless they leave something out."""
    files = package(**{"evidence.json": _evidence()})

    assert task_package.without(files, settings()) == files
    assert task_package.zip_package(files, settings(), []) == task_package.zip_package(
        files
    )


def test_without_the_patch_a_download_holds_no_patch_and_no_evidence():
    """The requirement and the tests are there; nothing that shows the
    answer is. A note at the top says what was left out and that this is
    not a whole package.
    """
    files = package(**{"evidence.json": _evidence()})
    rules = settings(include_patch=False)

    got = _files(task_package.zip_package(files, rules, exports.left_out(rules)))

    assert sorted(got) == [
        "LEFT-OUT.md",
        "instruction.md",
        "task.toml",
        "tests/tests/test_discount.py",
    ]
    assert "SOLVER-PATCH" not in "".join(got.values())
    assert "- the reference patch" in got["LEFT-OUT.md"]
    assert "not a whole task package" in got["LEFT-OUT.md"]


def test_without_the_models_the_evidence_stays_and_says_nothing_of_them():
    """The checks and the baseline are kept; which model wrote the task and
    with what settings is removed.
    """
    files = package(**{"evidence.json": _evidence()})
    rules = settings(include_models=False)

    got = _files(task_package.zip_package(files, rules, exports.left_out(rules)))

    evidence = json.loads(got["evidence.json"])
    assert "models" not in evidence and "settings" not in evidence
    assert evidence["baseline"] == {"reliably_passing_tests": ["x::one"]}
    assert "solution/patch.diff" in got and "some-model" not in got["evidence.json"]


def test_a_bug_fix_task_keeps_its_setup_patch_without_the_reference_patch():
    """The task cannot be started without it."""
    files = package(
        **{"evidence.json": _evidence(), "setup/bug.diff": "--- a\n+++ b\n"}
    )

    kept = task_package.without(files, settings(include_patch=False))

    assert "setup/bug.diff" in kept and "solution/patch.diff" not in kept


def test_a_package_that_cannot_be_read_is_refused_whatever_would_be_left_out():
    """Checked whole first: leaving the evidence out does not excuse
    evidence that cannot be read.
    """
    files = package(**{"evidence.json": "not json"})

    with pytest.raises(task_package.PackageInvalid):
        task_package.zip_package(files, settings(include_evidence=False), [])


def test_several_packages_are_each_trimmed_and_the_note_is_written_once():
    """One note at the top of the download, not one in each folder."""
    files = package(**{"evidence.json": _evidence()})
    rules = settings(include_patch=False)

    got = _files(
        task_package.zip_packages(
            [("a", files), ("b", files)],
            {"task-set.json": "{}"},
            rules,
            ["reference patch"],
        )
    )

    assert [name for name in got if name.endswith("LEFT-OUT.md")] == ["LEFT-OUT.md"]
    assert not any(name.endswith("patch.diff") for name in got)
    assert "a/instruction.md" in got and "b/tests/tests/test_discount.py" in got


def test_a_record_without_the_patch_has_an_empty_patch_and_its_download_says_so():
    """Everything else is as it was: the tests, the lists, the commit."""
    whole, bare = (
        swe_bench.record(item()),
        swe_bench.record(item(), include_patch=False),
    )

    assert bare["patch"] == "" and whole["patch"]
    assert {k: v for k, v in bare.items() if k != "patch"} == {
        k: v for k, v in whole.items() if k != "patch"
    }
    manifest = json.loads(
        _files(swe_bench.export([item()], {}, False))["manifest.json"]
    )
    assert manifest["reference_patch_included"] is False
    assert json.loads(_files(swe_bench.export([item()], {}))["manifest.json"])[
        "reference_patch_included"
    ]
