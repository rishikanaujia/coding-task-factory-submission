"""What an installation check reports, and where its two halves meet
(docs/PLATFORM_SLICES.md, P17).

`task-factory-admin check-deployment` runs beside the API, which is never
given the sandbox's certificates. So the sandbox is looked at by a worker,
which leaves what it found under a key in Redis for the command to read;
and the scheduler leaves the time it last ran. This module holds the shape
of a finding and the names of those keys, so that the two sides agree.

A finding never holds a secret: it is printed.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

# Where a worker leaves what it found on the sandbox, for one asking.
REPORT_KEY = "task-factory:deployment:sandbox:{report_id}"
# How long a report is kept: the command waits far less.
REPORT_SECONDS = 300
# Where the scheduler's own task leaves the time it last ran.
SCHEDULER_KEY = "task-factory:deployment:scheduler"
# The scheduler runs that task every minute; two missed is "not running".
SCHEDULER_FRESH_SECONDS = 150


@dataclass(frozen=True)
class Line:
    """One thing an installation depends on, and whether it holds."""

    name: str
    passed: bool
    detail: str
    # False for something a production installation can run without (mail).
    required: bool = True


def report_key(report_id: str) -> str:
    return REPORT_KEY.format(report_id=report_id)


def dump(lines: list[Line]) -> str:
    return json.dumps([asdict(line) for line in lines])


def load(text: str | bytes) -> list[Line]:
    """The lines a worker left. Raises `ValueError` if they cannot be read:
    the caller reports that as a failed check, never as a passed one.
    """
    try:
        rows: Any = json.loads(text)
        if not isinstance(rows, list) or not rows:
            # A report with no lines says nothing was looked at.
            raise TypeError("not a list of lines")
        return [
            Line(
                name=str(row["name"]),
                passed=row["passed"] is True,
                detail=str(row["detail"]),
                required=row.get("required", True) is not False,
            )
            for row in rows
        ]
    except (TypeError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError("the worker's report cannot be read") from exc
