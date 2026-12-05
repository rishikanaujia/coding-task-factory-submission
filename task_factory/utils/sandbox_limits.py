"""A workspace's sandbox limits: what a test run is held to, and which
Python versions a repository may be built on (docs/PLATFORM_SLICES.md, P16).

This is the one place that says what the limits are, what they may be, and
what they are when a workspace has set none. The API uses it to check what
an owner saves; the worker uses it for the limits a job runs under. It lives
here because both need it and neither may import the other.

The recommended limits are the engine's own. This module may not import the
engine, so it repeats them, and `task_factory/tests/test_api_matches_engine.py`
holds the two together.

Reading a stored record fails closed: one that is not exactly the expected
shape raises `LimitsInvalid`. It is never patched up with recommended values,
because work must not run under limits nobody chose.

Whoever runs the server can set a ceiling below the highest value allowed
here, because a workspace must not ask for more than the machine has. A
value above the ceiling is refused when it is saved (`check`) and held to
the ceiling when it is used (`in_force`), so lowering a ceiling later takes
effect at once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# (lowest, highest) for each whole-number limit.
LIMITS: dict[str, tuple[int, int]] = {
    # One test run. Shorter than a minute fails ordinary suites; an hour is
    # far above any suite the product has met and still ends the same day.
    "time_limit_minutes": (1, 60),
    "memory_gb": (1, 16),
    "cpus": (1, 8),
}

# The Python versions a repository's container can be built on. The engine
# builds from `python:<version>-slim` and from nothing else, so this is the
# whole list of base images there is.
PYTHON_VERSIONS = ("3.9", "3.10", "3.11", "3.12", "3.13")

RECOMMENDED: dict[str, Any] = {
    "time_limit_minutes": 15,
    "memory_gb": 4,
    "cpus": 2,
    "python_versions": list(PYTHON_VERSIONS),
}

# The setting that lowers each limit's ceiling for the whole server.
CEILING_SETTINGS = {
    "time_limit_minutes": "SANDBOX_MAX_MINUTES",
    "memory_gb": "SANDBOX_MAX_MEMORY_GB",
    "cpus": "SANDBOX_MAX_CPUS",
}


class LimitsInvalid(ValueError):
    """A set of limits is not usable. The message says which value."""


def ceilings(env: Mapping[str, str]) -> dict[str, int]:
    """The highest each limit may be on this server: the highest allowed
    here, or less if whoever runs the server has said so. Raises
    `LimitsInvalid` for a ceiling that is not a whole number within the
    limit's own range: one that cannot be read must not be taken as "no
    ceiling".
    """
    found: dict[str, int] = {}
    for name, setting in CEILING_SETTINGS.items():
        lowest, highest = LIMITS[name]
        text = (env.get(setting) or "").strip()
        if not text:
            found[name] = highest
            continue
        try:
            value = int(text)
        except ValueError:
            raise LimitsInvalid(f"{setting} must be a whole number") from None
        if not lowest <= value <= highest:
            raise LimitsInvalid(f"{setting} must be from {lowest} to {highest}")
        found[name] = value
    return found


def check(values: Any, ceiling: Mapping[str, int] | None = None) -> dict[str, Any]:
    """The limits, checked: exactly the expected names, each of the right
    kind, within its range and not above the server's ceiling. Raises
    `LimitsInvalid` otherwise.
    """
    if not isinstance(values, dict) or set(values) != set(RECOMMENDED):
        raise LimitsInvalid("the set of limits is not the expected one")
    checked: dict[str, Any] = {}
    for name, (lowest, highest) in LIMITS.items():
        value = values[name]
        # A bool is an int in Python, and is not a limit.
        if isinstance(value, bool) or not isinstance(value, int):
            raise LimitsInvalid(f"{name} must be a whole number")
        top = min(highest, (ceiling or {}).get(name, highest))
        if not lowest <= value <= top:
            raise LimitsInvalid(f"{name} must be from {lowest} to {top}")
        checked[name] = value
    versions = values["python_versions"]
    if (
        not isinstance(versions, list)
        or not versions
        or any(version not in PYTHON_VERSIONS for version in versions)
        or len(set(versions)) != len(versions)
    ):
        raise LimitsInvalid(
            "python_versions must be one or more of " + ", ".join(PYTHON_VERSIONS)
        )
    # In the product's own order, whatever order they were given in.
    checked["python_versions"] = [v for v in PYTHON_VERSIONS if v in versions]
    return {name: checked[name] for name in RECOMMENDED}


def read(stored: Any) -> dict[str, Any]:
    """The limits a workspace has chosen: its stored record, checked, or the
    recommended ones if it has stored none. Raises `LimitsInvalid` for a
    record that cannot be used; it is never repaired here.
    """
    if stored is None:
        return {
            name: list(value) if isinstance(value, list) else value
            for name, value in RECOMMENDED.items()
        }
    return check(stored)


def in_force(stored: Any, ceiling: Mapping[str, int]) -> dict[str, Any]:
    """The limits work runs under now: what the workspace chose, each held
    to the server's ceiling as it is now. Raises `LimitsInvalid` as `read`
    does.
    """
    limits = read(stored)
    for name in LIMITS:
        limits[name] = min(limits[name], ceiling[name])
    return limits
