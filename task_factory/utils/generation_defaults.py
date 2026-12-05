"""A workspace's generation defaults: what a new run starts from
(docs/PLATFORM_SLICES.md, P6c2).

This is the one place that says what the values are, what they may be, and
what they are when a workspace has set none. The API uses it to check what an
owner saves and to fill what a run leaves out; the worker uses it for the
values a job reads itself. It lives here because both need it and neither
may import the other.

The recommended values are the engine's own. This module may not import the
engine, so it repeats them, and `task_factory/tests/test_api_matches_engine.py`
holds the two together.

Reading a stored record fails closed: a record that is not exactly the
expected shape raises `DefaultsInvalid`. It is never patched up with
recommended values, because a run must not quietly use values nobody chose.
"""

from __future__ import annotations

from typing import Any

TASK_TYPES = ("feature", "behaviour_change", "bug_fix")
TASK_SIZES = ("small", "medium", "large")

# The most tasks one run may be asked for. A run builds tasks one after
# another, each taking minutes; this keeps one run to a sitting.
MAX_TASKS_PER_RUN = 20

# (lowest, highest) for each whole-number value.
LIMITS: dict[str, tuple[int, int]] = {
    "task_count": (1, MAX_TASKS_PER_RUN),
    "max_repairs": (0, 5),
    "validation_runs": (1, 5),
    # Word overlap, as a percentage, at or above which a proposed task is
    # dropped as a duplicate of one already kept. Below 10 nearly everything
    # is a duplicate of something.
    "duplicate_percent": (10, 100),
    # Two is the fewest runs that can reveal a flaky test, which is what the
    # baseline is for, so one is not offered.
    "baseline_runs": (2, 5),
}

RECOMMENDED: dict[str, Any] = {
    "task_count": 3,
    "types": list(TASK_TYPES),
    "sizes": list(TASK_SIZES),
    "max_repairs": 2,
    "validation_runs": 2,
    "blind_solve": True,
    "partial_patch": True,
    "duplicate_percent": 60,
    "baseline_runs": 2,
}

# The values a run records. Baseline runs belong to a repository's check,
# not to a run.
RUN_VALUES = tuple(name for name in RECOMMENDED if name != "baseline_runs")


class DefaultsInvalid(ValueError):
    """A set of defaults is not usable. The message says which value."""


def _choices(name: str, value: Any, allowed: tuple[str, ...]) -> list[str]:
    if (
        not isinstance(value, list)
        or not value
        or any(item not in allowed for item in value)
        or len(set(value)) != len(value)
    ):
        raise DefaultsInvalid(f"{name} must be one or more of {', '.join(allowed)}")
    # In the product's own order, whatever order they were given in.
    return [item for item in allowed if item in value]


def check(values: Any) -> dict[str, Any]:
    """The values, checked: exactly the expected names, each of the right
    kind and within its limits. Raises `DefaultsInvalid` otherwise.
    """
    if not isinstance(values, dict) or set(values) != set(RECOMMENDED):
        raise DefaultsInvalid("the set of values is not the expected one")
    checked: dict[str, Any] = {
        "types": _choices("types", values["types"], TASK_TYPES),
        "sizes": _choices("sizes", values["sizes"], TASK_SIZES),
    }
    for name, (lowest, highest) in LIMITS.items():
        value = values[name]
        # A bool is an int in Python, and is not a count.
        if isinstance(value, bool) or not isinstance(value, int):
            raise DefaultsInvalid(f"{name} must be a whole number")
        if not lowest <= value <= highest:
            raise DefaultsInvalid(f"{name} must be from {lowest} to {highest}")
        checked[name] = value
    for name in ("blind_solve", "partial_patch"):
        if not isinstance(values[name], bool):
            raise DefaultsInvalid(f"{name} must be on or off")
        checked[name] = values[name]
    return {name: checked[name] for name in RECOMMENDED}


def read(stored: Any) -> dict[str, Any]:
    """The defaults in force for a workspace: its stored record, checked, or
    the recommended values if it has stored none. Raises `DefaultsInvalid`
    for a record that cannot be used; it is never repaired here.
    """
    if stored is None:
        return {
            name: list(value) if isinstance(value, list) else value
            for name, value in RECOMMENDED.items()
        }
    return check(stored)
