"""Tests for stage 3: which of the designer's proposals are kept."""

from __future__ import annotations

from pathlib import Path

from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import TaskSize, TaskSpec, TaskSpecList, TaskType
from task_factory.engine.stages.propose import (
    PROMPT,
    area_of,
    invalid_reason,
    limits_text,
    not_asked_for,
    propose_tasks,
    select_specs,
    similarity,
)


def _spec(title: str, summary: str = "", **changes) -> TaskSpec:
    fields = {
        "title": title,
        "type": TaskType.FEATURE,
        "size": TaskSize.SMALL,
        "area": "src/shop/cart.py",
        "summary": summary or title,
        "target_files": ["src/shop/cart.py"],
    }
    return TaskSpec(**{**fields, **changes})


BLACK_FRIDAY = _spec(
    "Show a Black Friday sale banner", "Display a banner announcing the sale."
)
CHRISTMAS = _spec(
    "Show a Christmas sale banner", "Display a banner announcing the sale."
)
DISCOUNTS = _spec(
    "Apply percentage discount codes", "Reduce the cart total by a code's percentage."
)


def test_two_tasks_differing_only_in_a_label_are_near_duplicates():
    """The organisers' own example of variation that is not meaningful: a Black
    Friday banner and a Christmas banner.
    """
    assert similarity(BLACK_FRIDAY, CHRISTMAS) >= 0.6
    assert similarity(BLACK_FRIDAY, DISCOUNTS) < 0.2


def test_similarity_is_symmetric_and_one_for_identical_wording():
    """A property the duplicate rule relies on: order must not matter."""
    assert similarity(BLACK_FRIDAY, CHRISTMAS) == similarity(CHRISTMAS, BLACK_FRIDAY)
    assert similarity(DISCOUNTS, DISCOUNTS) == 1.0


def test_a_duplicate_of_a_kept_proposal_is_dropped_and_named(shop_repo: Path):
    """ENG-11: the first is kept, the near-copy is dropped and reported."""
    kept, duplicates, invalid = select_specs(
        [BLACK_FRIDAY, CHRISTMAS, DISCOUNTS], shop_repo, count=5, threshold=0.6
    )

    assert [s.title for s in kept] == [BLACK_FRIDAY.title, DISCOUNTS.title]
    assert duplicates == [CHRISTMAS.title]
    assert invalid == []


def test_a_stricter_threshold_drops_more(shop_repo: Path):
    """The threshold is a setting; lower means more variety and fewer tasks."""
    kept, duplicates, _ = select_specs(
        [BLACK_FRIDAY, CHRISTMAS], shop_repo, count=5, threshold=0.95
    )

    assert len(kept) == 2
    assert duplicates == []


def test_no_more_than_the_requested_number_are_kept(shop_repo: Path):
    """Spare proposals beyond the count are neither kept nor reported as dropped."""
    specs = [_spec(f"Feature number {word}") for word in ("alpha", "bravo", "charlie")]

    kept, duplicates, invalid = select_specs(specs, shop_repo, count=2, threshold=0.99)

    assert len(kept) == 2
    assert (duplicates, invalid) == ([], [])


def test_proposals_that_cannot_be_used_are_dropped_with_the_reason(shop_repo: Path):
    """ENG-10: a target that does not exist, is a test file, or leaves the
    repository, or no target at all.
    """
    proposals = [
        _spec("Missing target", target_files=["src/shop/nowhere.py"]),
        _spec("Edits a test", target_files=["tests/test_cart.py"]),
        _spec("Escapes", target_files=["../outside.py"]),
        _spec("No targets", target_files=[]),
    ]

    kept, _, invalid = select_specs(proposals, shop_repo, count=5, threshold=0.6)

    assert kept == []
    assert invalid == [
        "Missing target (target file does not exist: src/shop/nowhere.py)",
        "Edits a test (target file is a test file: tests/test_cart.py)",
        "Escapes (path is not inside the repository: '../outside.py')",
        "No targets (no target files)",
    ]


def test_a_usable_proposal_has_no_invalid_reason(shop_repo: Path):
    """The plain case."""
    assert invalid_reason(DISCOUNTS, shop_repo) is None


def test_the_designer_is_asked_for_spares_and_shown_the_map():
    """Some proposals will be dropped, so more are requested than needed."""
    llm = FakeLLM([TaskSpecList(tasks=[DISCOUNTS])])

    tasks = propose_tasks(llm, "## Source files\nsrc/shop/cart.py", count=4)

    assert tasks == [DISCOUNTS]
    _, prompt, schema = llm.requests[0]
    assert schema is TaskSpecList
    assert "Propose 6 distinct tasks" in prompt
    assert "src/shop/cart.py" in prompt
    assert "Do not propose security-related tasks" in prompt


def test_area_is_the_file_for_one_target_and_the_shared_folder_for_several():
    """One rule for every task, so the report's spread by area means something."""
    assert area_of(["src/click/types.py"]) == "src/click/types.py"
    assert area_of(["src/click/types.py", "src/click/core.py"]) == "src/click"
    assert area_of(["src/a/x.py", "src/b/y.py"]) == "src"
    assert area_of(["src/a/b/x.py", "src/a/y.py"]) == "src/a"
    assert area_of(["setup.py", "src/a/y.py"]) == "."


def test_a_kept_proposal_gets_its_area_from_its_target_files(shop_repo: Path):
    """Seen on click and itsdangerous: the designer named the whole package as
    the area of every task, so all tasks in a run had the same area. What the
    designer wrote is replaced; its target paths are stored cleaned.
    """
    vague = _spec("Add discounts", area="src/shop", target_files=["./src/shop/cart.py"])

    kept, _, _ = select_specs([vague], shop_repo, 1, 0.6)

    assert kept[0].area == "src/shop/cart.py"
    assert kept[0].target_files == ["src/shop/cart.py"]


def test_the_designer_is_told_not_to_propose_what_already_exists():
    """The map shows parameters so that this instruction can be followed."""
    assert "must not exist already" in PROMPT
    assert "parameters of every function and constructor" in PROMPT


def test_bug_fix_proposals_are_kept_and_all_three_types_are_asked_for(shop_repo: Path):
    """ENG-16: the third task type in the brief. It was dropped as unsupported
    until bug-fix tasks were built.
    """
    bug = _spec("Total ignores refunds", type=TaskType.BUG_FIX)

    kept, _, invalid = select_specs([bug], shop_repo, count=1, threshold=0.6)

    assert [spec.type for spec in kept] == [TaskType.BUG_FIX]
    assert invalid == []
    for name in ("- feature:", "- behaviour_change:", "- bug_fix:"):
        assert name in PROMPT
    assert "across the three types" in PROMPT


# --- allowed types and sizes -----------------------------------------------------


def test_a_proposal_of_a_type_or_size_that_was_not_asked_for_is_dropped(
    shop_repo: Path,
):
    """The designer is told the limits, and code enforces them: a model that
    ignores the instruction does not get its proposal through. What was
    dropped is named with the reason.
    """
    bug = _spec("Fix rounding of totals", type=TaskType.BUG_FIX)
    large = _spec("Rewrite the tax engine", size=TaskSize.LARGE)

    kept, duplicates, invalid = select_specs(
        [BLACK_FRIDAY, bug, large, DISCOUNTS],
        shop_repo,
        5,
        0.6,
        types=[TaskType.FEATURE],
        sizes=[TaskSize.SMALL, TaskSize.MEDIUM],
    )

    assert [spec.title for spec in kept] == [BLACK_FRIDAY.title, DISCOUNTS.title]
    assert duplicates == []
    assert invalid == [
        "Fix rounding of totals (type bug_fix was not asked for)",
        "Rewrite the tax engine (size large was not asked for)",
    ]


def test_no_limit_means_any_type_and_size(shop_repo: Path):
    """None and an empty list both mean "any", as before the limits existed."""
    bug = _spec("Fix rounding of totals", type=TaskType.BUG_FIX, size=TaskSize.LARGE)

    assert not_asked_for(bug, None, None) is None
    assert not_asked_for(bug, [], []) is None
    assert select_specs([bug], shop_repo, 5, 0.6)[0][0].title == bug.title


def test_the_designer_is_told_the_limits_in_a_fixed_order():
    """The same limits give the same prompt whatever order they were chosen
    in. With no limit the prompt has no such line.
    """
    llm = FakeLLM([TaskSpecList(tasks=[]), TaskSpecList(tasks=[])])

    propose_tasks(
        llm,
        "MAP",
        3,
        types={TaskType.BUG_FIX, TaskType.FEATURE},
        sizes=[TaskSize.MEDIUM, TaskSize.SMALL],
    )
    propose_tasks(llm, "MAP", 3)

    limited, unlimited = llm.requests[0][1], llm.requests[1][1]
    assert (
        "Propose only tasks of these types: feature, bug_fix and these sizes: "
        "small, medium." in limited
    )
    assert "Propose only tasks of" not in unlimited
    assert limits_text(None, None) == ""
    assert limits_text([TaskType.FEATURE], None).strip() == (
        "- Propose only tasks of these types: feature. Anything else will be dropped."
    )
