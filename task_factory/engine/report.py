"""The run report: what a run produced, in JSON and in Markdown (ENG-33).

`build_report` turns a `RunResult` into plain data; `render_markdown` turns
that data into a page a person can read. The Markdown is rendered from the
same data that is written as JSON, so the two cannot disagree.

Nothing here is estimated. A figure the engine does not know, such as cost
(token prices are not configured anywhere), is recorded as unknown.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from task_factory.engine.config import EngineSettings
from task_factory.engine.models import RunResult, TaskOutcome
from task_factory.engine.stages.package import (
    FORMAT_VERSION,
    repository_record,
    settings_record,
)

logger = logging.getLogger(__name__)

REPORT_JSON = "report.json"
REPORT_MD = "report.md"

# Usage and identity of a model. The endpoint is left out, as in packages: a
# report is meant to be shown to other people.
_MODEL_FIELDS = (
    "provider",
    "role",
    "model",
    "structured_output",
    "requests",
    "input_tokens",
    "output_tokens",
)


def new_run_dir(out_dir: Path, now: datetime | None = None) -> Path:
    """Create and return a new folder for a run, named by its start time (UTC).

    Two runs started in the same second get different folders.
    """
    stamp = (now or datetime.now(UTC)).strftime("run_%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = 1
    while True:
        run_dir = out_dir / (stamp if suffix == 1 else f"{stamp}_{suffix}")
        try:
            run_dir.mkdir()
            return run_dir
        except FileExistsError:
            suffix += 1


def _count(outcomes: list[TaskOutcome], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for outcome in outcomes:
        value = getattr(outcome.spec, key)
        name = getattr(value, "value", value)
        counts[name] = counts.get(name, 0) + 1
    return dict(sorted(counts.items()))


def _spread(outcomes: list[TaskOutcome]) -> dict[str, dict[str, int]]:
    return {key: _count(outcomes, key) for key in ("type", "size", "area")}


def _task(outcome: TaskOutcome) -> dict[str, Any]:
    spec, validation = outcome.spec, outcome.validation
    return {
        "id": outcome.task_id,
        "title": spec.title,
        "type": spec.type.value,
        "size": spec.size.value,
        "area": spec.area,
        "status": "accepted" if outcome.accepted else "rejected",
        "attempts": outcome.attempts,
        "attempt_failures": outcome.attempt_failures,
        "reason": outcome.reason,
        "duration_s": outcome.duration_s,
        "files_changed": outcome.files_changed,
        "lines_changed": outcome.lines_changed,
        "max_similarity": outcome.max_similarity,
        "fail_to_pass": len(validation.fail_to_pass) if validation else 0,
        "pass_to_pass": len(validation.pass_to_pass) if validation else 0,
        "package": outcome.package,
        # The checks of the last attempt that reached validation.
        "checks": [
            {"name": c.name, "passed": c.passed, "hard": c.hard, "detail": c.detail}
            for c in (validation.checks if validation else [])
        ],
    }


def _limits(limits: dict[str, Any]) -> str:
    """The run's limits in words: "any type or size" when there were none."""
    types = ", ".join(limits.get("types") or []) or "any type"
    sizes = ", ".join(limits.get("sizes") or []) or "any size"
    return f"{types}; {sizes}"


def build_report(
    result: RunResult,
    settings: EngineSettings,
    models: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """The run as plain data, ready to be written as JSON."""
    env = result.env
    accepted = [o for o in result.outcomes if o.accepted]
    return {
        "format_version": FORMAT_VERSION,
        "run_id": result.run_id,
        "started_at": result.started_at,
        "duration_s": result.duration_s,
        "repository": repository_record(env),
        "environment": {
            "runner": env.runner,
            "image": env.image,
            "python_version": env.python_version,
            "install_cmd": env.install_cmd,
            "test_cmd": env.test_cmd,
        },
        "baseline": {
            "runs": env.baseline.runs,
            "reliably_passing": len(env.baseline.stable_passing),
            "failing": len(env.baseline.failing),
            "flaky": len(env.baseline.flaky),
        },
        # What the run was limited to (ENG-53); an empty list means any.
        "limits": {
            "types": [t.value for t in result.types],
            "sizes": [s.value for s in result.sizes],
        },
        "counts": {
            "requested": result.requested,
            "proposed": result.proposed,
            "dropped_as_duplicate": len(result.dropped_as_duplicate),
            "dropped_as_invalid": len(result.dropped_as_invalid),
            "attempted": len(result.outcomes),
            "accepted": len(accepted),
            "rejected": len(result.outcomes) - len(accepted),
        },
        "dropped": {
            "duplicate": result.dropped_as_duplicate,
            "invalid": result.dropped_as_invalid,
        },
        "spread": {
            "accepted": _spread(accepted),
            "attempted": _spread(result.outcomes),
        },
        "tasks": [_task(o) for o in result.outcomes],
        "models": {
            name: {key: info[key] for key in _MODEL_FIELDS if key in info}
            for name, info in models.items()
        },
        # Unknown, not zero: token prices are not configured, so the engine
        # cannot work out a cost and does not guess one.
        "cost": None,
        "settings": settings_record(settings),
    }


# --- Markdown ----------------------------------------------------------------


def _cell(text: Any) -> str:
    """Text made safe for one Markdown table cell."""
    return str(text).replace("|", "\\|").replace("\n", " ")


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
    ]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return lines


def _counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{name}: {n}" for name, n in counts.items()) or "none"


def _number(value: Any) -> str:
    """A count with thousands separators, or "not reported" if absent."""
    return f"{value:,}" if isinstance(value, int) else "not reported"


def _result(check: dict[str, Any]) -> str:
    """A soft check is labelled advisory, so one that did not pass is not read
    as a failed task.
    """
    if check["hard"]:
        return "pass" if check["passed"] else "FAIL"
    return "pass (advisory)" if check["passed"] else "not passed (advisory)"


def render_markdown(report: dict[str, Any]) -> str:
    """The report as a Markdown page."""
    repo, counts, base = report["repository"], report["counts"], report["baseline"]
    out: list[str] = [
        f"# Run {report['run_id']}",
        "",
        f"- Repository: `{repo['source']}` at `{repo['base_commit'][:12]}`",
        f"- Started: {report['started_at']} (UTC)",
        f"- Duration: {round(report['duration_s'])} s",
        f"- Existing tests: {base['reliably_passing']} reliably passing, "
        f"{base['failing']} failing, {base['flaky']} flaky "
        f"(over {base['runs']} runs)",
        "",
        f"- Limited to: {_limits(report.get('limits', {}))}",
        "",
        "## Summary",
        "",
    ]
    out += _table(
        ["Requested", "Proposed", "Duplicates", "Invalid", "Attempted", "Accepted"]
        + ["Rejected"],
        [
            [
                counts["requested"],
                counts["proposed"],
                counts["dropped_as_duplicate"],
                counts["dropped_as_invalid"],
                counts["attempted"],
                counts["accepted"],
                counts["rejected"],
            ]
        ],
    )

    out += ["", "## Spread of accepted tasks", ""]
    spread = report["spread"]["accepted"]
    out += [f"- By {key}: {_counts_text(spread[key])}" for key in spread]

    accepted = [t for t in report["tasks"] if t["status"] == "accepted"]
    rejected = [t for t in report["tasks"] if t["status"] == "rejected"]

    out += ["", "## Accepted tasks", ""]
    if not accepted:
        out.append("None.")
    for task in accepted:
        out += [
            f"### {task['id']}: {task['title']}",
            "",
            f"- {task['type']}, {task['size']}, `{task['area']}`",
            f"- Package: `{task['package']}`",
            f"- {task['attempts']} attempt(s), {round(task['duration_s'])} s; "
            f"{task['files_changed']} file(s) and {task['lines_changed']} line(s) "
            "changed",
            f"- {task['fail_to_pass']} new test(s) fail without the change and pass "
            f"with it; {task['pass_to_pass']} pass either way",
            f"- Highest similarity to another task in this run: "
            f"{task['max_similarity']}",
            "",
        ]
        out += _table(
            ["Check", "Result", "Detail"],
            [[f"`{c['name']}`", _result(c), c["detail"]] for c in task["checks"]],
        )
        out.append("")

    out += ["## Rejected tasks", ""]
    if not rejected:
        out.append("None.")
    for task in rejected:
        out += [
            f"### {task['id']}: {task['title']}",
            "",
            f"- {task['type']}, {task['size']}, `{task['area']}`",
            f"- {task['attempts']} attempt(s), {round(task['duration_s'])} s",
            f"- Reason: {task['reason']}",
        ]
        for number, failures in enumerate(task["attempt_failures"], start=1):
            out.append(f"- Attempt {number} failed: {'; '.join(failures)}")
        out.append("")

    dropped = report["dropped"]
    if dropped["duplicate"] or dropped["invalid"]:
        out += ["## Proposals dropped before authoring", ""]
        out += [f"- Duplicate: {title}" for title in dropped["duplicate"]]
        out += [f"- Invalid: {title}" for title in dropped["invalid"]]
        out.append("")

    out += ["## Models", ""]
    out += _table(
        ["Agent", "Model", "Requests", "Input tokens", "Output tokens"],
        [
            [
                name,
                f"`{info.get('model', 'unknown')}`",
                _number(info.get("requests")),
                _number(info.get("input_tokens")),
                _number(info.get("output_tokens")),
            ]
            for name, info in report["models"].items()
        ],
    )
    out += ["", "Cost: not calculated. Token prices are not configured.", ""]

    out += ["## Settings", ""]
    out += [f"- `{name}`: {value}" for name, value in report["settings"].items()]
    return "\n".join(out) + "\n"


def write_report(
    run_dir: Path,
    result: RunResult,
    settings: EngineSettings,
    models: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Write `report.json` and `report.md` into `run_dir`; return the report."""
    report = build_report(result, settings, models)
    (run_dir / REPORT_JSON).write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / REPORT_MD).write_text(render_markdown(report), encoding="utf-8")
    logger.info("wrote %s", run_dir / REPORT_MD)
    return report
