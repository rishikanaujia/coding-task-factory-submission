"""Tests for the data models, chiefly the strict base for model answers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from task_factory.engine.models import (
    Edit,
    Implementation,
    StrictLLMOutputModel,
    TaskSize,
    TaskSpec,
    TaskType,
    TestRun,
)


class _Answer(StrictLLMOutputModel):
    value: int


def test_strict_model_strips_provider_artifact_keys():
    """A stray `$`-prefixed key (leaked tool-calling metadata) must not fail
    validation: the real data is fine, and failing would waste every retry.
    """
    answer = _Answer.model_validate({"value": 3, "$FUNCTION_NAME": "_Answer"})

    assert answer.value == 3


def test_strict_model_rejects_an_invented_field():
    """An unknown field that is not a provider artifact is an error, not
    something to drop in silence.
    """
    with pytest.raises(ValidationError):
        _Answer.model_validate({"value": 3, "confidence": "high"})


def test_strict_model_leaves_non_mapping_input_to_normal_validation():
    """The key strip only applies to mappings; anything else fails as usual."""
    with pytest.raises(ValidationError):
        _Answer.model_validate(["value", 3])


def test_task_spec_accepts_enum_values_as_strings():
    """Model answers arrive as JSON, so enum fields come in as plain strings."""
    spec = TaskSpec.model_validate(
        {
            "title": "Add percentage discounts",
            "type": "feature",
            "size": "small",
            "area": "shop/cart.py",
            "summary": "Let callers reduce an amount by a percentage.",
            "target_files": ["shop/cart.py"],
        }
    )

    assert spec.type is TaskType.FEATURE
    assert spec.size is TaskSize.SMALL
    assert spec.target_definitions == []


def test_task_spec_rejects_an_unknown_task_type():
    """A type outside the three supported ones must not get through."""
    with pytest.raises(ValidationError):
        TaskSpec.model_validate(
            {
                "title": "Rewrite everything",
                "type": "refactor",
                "size": "small",
                "area": "shop",
                "summary": "No.",
                "target_files": ["shop/cart.py"],
            }
        )


def test_implementation_requires_test_files():
    """Edits and new files may be empty lists, but tests have no default: an
    answer that omits them is malformed, not a task without tests.
    """
    with pytest.raises(ValidationError):
        Implementation.model_validate({"instruction": "Do the thing."})


def test_implementation_defaults_edits_and_new_files_to_empty():
    """A task may consist only of edits, or only of new files."""
    impl = Implementation.model_validate(
        {
            "instruction": "Do the thing.",
            "test_files": [{"path": "tests/test_x.py", "content": "def test_x(): ..."}],
        }
    )

    assert impl.edits == []
    assert impl.new_files == []


def test_edit_keeps_text_exactly_as_given():
    """Edits are matched exactly later, so whitespace must survive validation."""
    edit = Edit(path="a.py", old_text="    return x\n", new_text="    return x + 1\n")

    assert edit.old_text == "    return x\n"
    assert edit.new_text.endswith("\n")


def test_test_run_reports_passed_tests_and_counts():
    """`passed` is the set later checks compare; `summary` is for reports."""
    run = TestRun(
        command="python -m pytest",
        exit_code=1,
        duration_s=0.5,
        outcomes={
            "m::a": "passed",
            "m::b": "failed",
            "m::c": "passed",
            "m::d": "skipped",
        },
    )

    assert run.passed == {"m::a", "m::c"}
    assert run.summary() == {"passed": 2, "failed": 1, "skipped": 1}


def test_test_run_with_no_outcomes_has_no_passed_tests():
    """A timed-out or unreadable run reports nothing, which every check reads
    as "no test passed".
    """
    run = TestRun(
        command="python -m pytest", exit_code=None, timed_out=True, duration_s=2
    )

    assert run.passed == set()
    assert run.summary() == {}


def test_a_list_field_given_as_json_text_is_parsed():
    """Seen on the first real run: the model returned `test_files` as a string
    holding a JSON list. The data is right, so it is repaired, not sent back.
    """
    impl = Implementation.model_validate(
        {
            "instruction": "Do the thing.",
            "edits": "[]",
            "new_files": [],
            "test_files": '[{"path": "tests/test_x.py", "content": "x = 1"}]',
        }
    )

    assert impl.edits == []
    assert impl.test_files[0].path == "tests/test_x.py"


def test_a_string_field_that_looks_like_a_list_is_left_alone():
    """Only fields declared as lists are parsed. File content that begins with
    `[`, such as a TOML file, must reach the repository unchanged.
    """
    content = '["a", "b"]'
    impl = Implementation.model_validate(
        {
            "instruction": "[project] is a TOML table",
            "edits": [],
            "new_files": [{"path": "data.json", "content": content}],
            "test_files": [{"path": "tests/test_x.py", "content": "def test_x(): ..."}],
        }
    )

    assert impl.new_files[0].content == content
    assert impl.instruction == "[project] is a TOML table"


def test_a_list_field_holding_text_that_is_not_a_list_still_fails():
    """Text that is not JSON, or is JSON but not a list, is not a list."""
    for bad in ("not json", '{"path": "x"}', '"just a string"'):
        with pytest.raises(ValidationError):
            Implementation.model_validate({"instruction": "x", "test_files": bad})
