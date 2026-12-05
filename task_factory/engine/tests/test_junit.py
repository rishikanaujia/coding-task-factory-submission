"""Tests for reading per-test outcomes from a JUnit report.

Every validation check is a comparison of these outcomes, so a parsing mistake
here would silently accept or reject tasks.
"""

from __future__ import annotations

from pathlib import Path

from task_factory.engine.runner.base import OUTPUT_TAIL_CHARS, parse_junit, tail

_REPORT = """\
<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="1" failures="1" skipped="1" tests="4">
    <testcase classname="tests.test_cart" name="test_total"
              file="tests/test_cart.py" line="3" time="0.001"/>
    <testcase classname="tests.test_cart" name="test_discount"
              file="tests/test_cart.py" line="9" time="0.001">
      <failure message="assert 150 == 140">details</failure>
    </testcase>
    <testcase classname="tests.test_cart" name="test_windows_only"
              file="tests/test_cart.py" line="15" time="0.000">
      <skipped type="pytest.skip" message="needs Windows">reason</skipped>
    </testcase>
    <testcase classname="" name="tests.test_broken" time="0.000">
      <error message="collection failure">ImportError</error>
    </testcase>
  </testsuite>
</testsuites>
"""


def _write(tmp_path: Path, text: str) -> Path:
    report = tmp_path / "junit.xml"
    report.write_text(text, encoding="utf-8")
    return report


def test_each_outcome_kind_is_recognised(tmp_path: Path):
    """Passed, failed, skipped, and a collection error for a module that would
    not import (the usual shape of a new test file run without its solution).
    """
    outcomes, _ = parse_junit(_write(tmp_path, _REPORT))

    assert outcomes == {
        "tests.test_cart::test_total": "passed",
        "tests.test_cart::test_discount": "failed",
        "tests.test_cart::test_windows_only": "skipped",
        "::tests.test_broken": "error",
    }


def test_the_file_of_each_test_is_recorded_where_the_report_gives_it(tmp_path: Path):
    """Files are how new tests are told apart from existing ones. A collection
    error carries no file, and must simply be absent from the mapping.
    """
    _, files = parse_junit(_write(tmp_path, _REPORT))

    assert files["tests.test_cart::test_total"] == "tests/test_cart.py"
    assert "::tests.test_broken" not in files


def test_a_test_listed_twice_keeps_its_worst_outcome(tmp_path: Path):
    """pytest reports a test that passes and then errors in teardown as two
    entries. It did not pass, whichever entry comes first.
    """
    passed_then_error = """\
<testsuite>
  <testcase classname="m" name="t"/>
  <testcase classname="m" name="t"><error message="teardown">x</error></testcase>
</testsuite>
"""
    error_then_passed = """\
<testsuite>
  <testcase classname="m" name="t"><error message="setup">x</error></testcase>
  <testcase classname="m" name="t"/>
</testsuite>
"""

    assert parse_junit(_write(tmp_path, passed_then_error))[0] == {"m::t": "error"}
    assert parse_junit(_write(tmp_path, error_then_passed))[0] == {"m::t": "error"}


def test_a_missing_report_yields_no_outcomes(tmp_path: Path):
    """Fail closed: pytest crashing before it writes a report must read as
    "nothing passed", never as an exception that a caller might swallow.
    """
    assert parse_junit(tmp_path / "does-not-exist.xml") == ({}, {})


def test_a_malformed_report_yields_no_outcomes(tmp_path: Path):
    """Fail closed: a truncated report (a run killed mid-write) is not trusted."""
    report = _write(tmp_path, "<testsuite><testcase classname='m' name='t'")

    assert parse_junit(report) == ({}, {})


def test_tail_keeps_the_end_of_long_output():
    """pytest prints its failure summary last, so the end is the part to keep."""
    text = "a" * OUTPUT_TAIL_CHARS + "THE END"

    assert tail(text).endswith("THE END")
    assert len(tail(text)) == OUTPUT_TAIL_CHARS
    assert tail("short") == "short"
