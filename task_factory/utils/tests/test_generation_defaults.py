"""Tests for the rules of a workspace's generation defaults."""

from __future__ import annotations

import pytest

from task_factory.utils.generation_defaults import (
    LIMITS,
    RECOMMENDED,
    RUN_VALUES,
    DefaultsInvalid,
    check,
    read,
)


def test_a_workspace_with_nothing_stored_gets_the_recommended_values():
    """And a copy of them: changing what is returned changes nothing else."""
    values = read(None)

    assert values == RECOMMENDED
    values["types"].append("x")
    assert read(None) == RECOMMENDED


def test_the_recommended_values_are_themselves_allowed():
    """Otherwise resetting would store something that cannot be read."""
    assert check(dict(RECOMMENDED)) == RECOMMENDED


def test_a_stored_record_is_returned_in_the_products_own_order():
    """Types and sizes come back in one order, however they were saved."""
    stored = {**RECOMMENDED, "types": ["bug_fix", "feature"], "task_count": 7}

    assert read(stored)["types"] == ["feature", "bug_fix"]
    assert read(stored)["task_count"] == 7


@pytest.mark.parametrize("name", sorted(LIMITS))
def test_a_number_outside_its_limits_is_refused(name):
    """One below and one above; the limits themselves are allowed."""
    lowest, highest = LIMITS[name]

    for value in (lowest, highest):
        assert check({**RECOMMENDED, name: value})[name] == value
    for value in (lowest - 1, highest + 1):
        with pytest.raises(DefaultsInvalid, match=name):
            check({**RECOMMENDED, name: value})


@pytest.mark.parametrize(
    "change",
    [
        {"types": []},
        {"sizes": []},
        {"types": ["feature", "refactor"]},
        {"types": ["feature", "feature"]},
        {"types": "feature"},
        {"task_count": "3"},
        {"task_count": 3.0},
        {"task_count": True},
        {"blind_solve": 1},
        {"partial_patch": None},
    ],
)
def test_a_value_of_the_wrong_kind_is_refused(change):
    """No type, no size, an unknown one, a number as text, a flag as a
    number.
    """
    with pytest.raises(DefaultsInvalid):
        check({**RECOMMENDED, **change})


def test_a_record_with_a_missing_or_an_unknown_value_is_refused_not_repaired():
    """Mirrors a record written by an older version or changed by hand. It
    is not filled in from the recommended values: a run must not quietly use
    values nobody chose.
    """
    missing = {k: v for k, v in RECOMMENDED.items() if k != "max_repairs"}

    for stored in (missing, {**RECOMMENDED, "patch_applies": False}, [], "x", {}):
        with pytest.raises(DefaultsInvalid):
            read(stored)


def test_baseline_runs_are_not_a_value_of_a_run():
    """They belong to a repository's check."""
    assert "baseline_runs" not in RUN_VALUES
    assert set(RUN_VALUES) | {"baseline_runs"} == set(RECOMMENDED)
