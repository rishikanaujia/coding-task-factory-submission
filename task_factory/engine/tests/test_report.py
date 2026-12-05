"""Tests for the run report and for a run that writes to disk."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from task_factory.engine import pipeline
from task_factory.engine.config import EngineSettings
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import TaskSize, TaskSpecList
from task_factory.engine.report import new_run_dir, render_markdown
from task_factory.engine.runner import LocalRunner

TOOTHLESS_TESTS = (
    "from shop.cart import total\n\n\n"
    "def test_total_again():\n    assert total([5]) == 5\n"
)


@pytest.fixture
def run_dir(shop_repo: Path, tmp_path: Path, discount_spec, make_impl) -> Path:
    """A finished run: one task accepted, one rejected, one proposal a
    duplicate and one invalid.
    """
    second = discount_spec.model_copy(
        update={
            "title": "Count the items | in a cart",
            "summary": "Report how many prices were given.",
            "size": TaskSize.MEDIUM,
        }
    )
    duplicate = discount_spec.model_copy(update={"title": "Add percentage discounts!"})
    invalid = discount_spec.model_copy(
        update={"title": "Wrong file", "target_files": ["src/shop/missing.py"]}
    )
    designer = FakeLLM(
        [TaskSpecList(tasks=[discount_spec, duplicate, invalid, second])]
    )
    author = FakeLLM([make_impl()] + [make_impl(tests=TOOTHLESS_TESTS)] * 3)
    out = new_run_dir(tmp_path / "runs")
    pipeline.run(
        str(shop_repo),
        None,
        2,
        EngineSettings(),
        designer,
        author,
        LocalRunner(),
        tmp_path / "work",
        out,
    )
    return out


def test_a_run_writes_packages_for_accepted_tasks_only(run_dir: Path):
    """ENG-30: one package, for the accepted task. The rejected task has none."""
    assert sorted(p.name for p in run_dir.iterdir()) == [
        "report.json",
        "report.md",
        "tasks",
    ]
    assert [p.name for p in (run_dir / "tasks").iterdir()] == [
        "001-add-percentage-discounts"
    ]


def test_the_report_counts_what_happened_to_every_proposal(run_dir: Path):
    """ENG-33: proposed, dropped, accepted and rejected, with reasons."""
    report = json.loads((run_dir / "report.json").read_text())

    assert report["run_id"] == run_dir.name
    assert report["counts"] == {
        "requested": 2,
        "proposed": 4,
        "dropped_as_duplicate": 1,
        "dropped_as_invalid": 1,
        "attempted": 2,
        "accepted": 1,
        "rejected": 1,
    }
    assert report["dropped"]["duplicate"] == ["Add percentage discounts!"]
    accepted, rejected = report["tasks"]
    assert accepted["status"] == "accepted"
    assert accepted["package"] == "tasks/001-add-percentage-discounts"
    assert accepted["fail_to_pass"] == 2
    # The six hard checks, and the partial-patch soft check.
    assert len(accepted["checks"]) == 7
    assert [c["hard"] for c in accepted["checks"]] == [True] * 6 + [False]
    assert rejected["status"] == "rejected"
    assert rejected["id"] == "002-count-the-items-in-a-cart"
    assert rejected["package"] == ""
    assert rejected["attempts"] == 3
    assert "No new test fails on the original code" in rejected["reason"]
    assert rejected["attempt_failures"] == [["new_tests_fail_without_patch"]] * 3


def test_the_report_shows_the_spread_and_model_usage(run_dir: Path):
    """The variation evidence, and what each agent used."""
    report = json.loads((run_dir / "report.json").read_text())

    assert report["spread"]["accepted"] == {
        "type": {"feature": 1},
        "size": {"small": 1},
        "area": {"src/shop/cart.py": 1},
    }
    assert report["spread"]["attempted"]["size"] == {"medium": 1, "small": 1}
    assert report["models"]["author"] == {
        "provider": "fake",
        "model": "scripted",
        "requests": 4,
    }
    assert report["baseline"]["reliably_passing"] == 2
    assert report["duration_s"] > 0


def test_an_unknown_cost_is_recorded_as_unknown(run_dir: Path):
    """Never invent figures: no prices are configured, so no cost is given, and
    token counts a client does not report are not shown as zero.
    """
    report = json.loads((run_dir / "report.json").read_text())
    page = (run_dir / "report.md").read_text()

    assert report["cost"] is None
    assert "Cost: not calculated" in page
    assert "| author | `scripted` | 4 | not reported | not reported |" in page


def test_the_markdown_report_is_rendered_from_the_json(run_dir: Path):
    """One source for both, so they cannot disagree."""
    report = json.loads((run_dir / "report.json").read_text())
    page = (run_dir / "report.md").read_text()

    assert page == render_markdown(report)
    assert f"# Run {run_dir.name}" in page
    assert "| 2 | 4 | 1 | 1 | 2 | 1 | 1 |" in page
    assert "### 001-add-percentage-discounts: Add percentage discounts" in page
    assert "| `new_tests_fail_without_patch` | pass |" in page
    assert "- Attempt 3 failed: new_tests_fail_without_patch" in page
    assert "- Duplicate: Add percentage discounts!" in page
    # A title containing a table separator does not break the heading or tables.
    assert "### 002-count-the-items-in-a-cart: Count the items | in a cart" in page


def test_a_run_with_nothing_accepted_still_writes_a_report(
    shop_repo: Path, tmp_path: Path, discount_spec, make_impl
):
    """The reasons for rejection are what the user needs most in that case."""
    out = new_run_dir(tmp_path / "runs")
    pipeline.run(
        str(shop_repo),
        None,
        1,
        EngineSettings(max_repairs=0),
        FakeLLM([TaskSpecList(tasks=[discount_spec])]),
        FakeLLM([make_impl(tests=TOOTHLESS_TESTS)]),
        LocalRunner(),
        tmp_path / "work",
        out,
    )

    page = (out / "report.md").read_text()
    assert not (out / "tasks").exists()
    assert "## Accepted tasks\n\nNone." in page
    assert "- Reason: No new test fails on the original code" in page


def test_run_folders_are_named_by_time_and_never_shared(tmp_path: Path):
    """Two runs in the same second must not write into one folder."""
    now = datetime(2026, 11, 28, 10, 15, 2, tzinfo=UTC)

    first = new_run_dir(tmp_path / "runs", now)
    second = new_run_dir(tmp_path / "runs", now)

    assert first.name == "run_20261128_101502"
    assert second.name == "run_20261128_101502_2"
    assert first.is_dir() and second.is_dir()
