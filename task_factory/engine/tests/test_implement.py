"""Tests for stage 4: turning the author's answer into file contents, and
refusing a structurally unusable answer before anything runs (ENG-13, ENG-14).
"""

from __future__ import annotations

from pathlib import Path

from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import Implementation
from task_factory.engine.stages.implement import (
    build_prompt,
    implement_task,
    pick_example_test,
    plan_change,
)

CART = "src/shop/cart.py"


def test_a_valid_answer_becomes_new_file_contents(shop_repo: Path, make_impl):
    """The edit is applied to the file in memory; the test file is kept apart."""
    plan = plan_change(make_impl(), shop_repo)

    assert plan.problems == []
    assert "def apply_discount(amount, percent):" in plan.sources[CART]
    assert plan.sources[CART].startswith("def total(prices):")
    assert list(plan.tests) == ["tests/test_discount.py"]
    # The repository itself is untouched: nothing is written at this stage.
    assert "apply_discount" not in (shop_repo / CART).read_text()


def test_edits_apply_in_order_each_to_the_result_of_the_one_before(
    shop_repo: Path, make_impl
):
    """The second edit's old_text only exists after the first has been applied."""
    impl = make_impl(
        edits=[
            {"path": CART, "old_text": "sum(prices)", "new_text": "sum(prices) + 0"},
            {
                "path": CART,
                "old_text": "sum(prices) + 0",
                "new_text": "sum(prices) + 1",
            },
        ]
    )

    plan = plan_change(impl, shop_repo)

    assert plan.problems == []
    assert "return sum(prices) + 1\n" in plan.sources[CART]


def test_a_new_source_file_is_added_whole(shop_repo: Path, make_impl):
    """New files carry their complete contents; there is nothing to edit."""
    impl = make_impl(
        edits=[], new_files=[{"path": "src/shop/codes.py", "content": "CODES = {}\n"}]
    )

    plan = plan_change(impl, shop_repo)

    assert plan.problems == []
    assert plan.sources == {"src/shop/codes.py": "CODES = {}\n"}


def test_old_text_that_is_not_in_the_file_is_refused(shop_repo: Path, make_impl):
    """No fuzzy matching: a misremembered line is reported, not accommodated."""
    impl = make_impl(
        edits=[{"path": CART, "old_text": "return total(prices)", "new_text": "x"}]
    )

    plan = plan_change(impl, shop_repo)

    assert len(plan.problems) == 1
    assert "edit 1 (src/shop/cart.py): old_text was not found" in plan.problems[0]


def test_old_text_differing_only_in_indentation_is_refused(shop_repo: Path, make_impl):
    """Exact means exact. Two spaces where the file has four does not match."""
    impl = make_impl(
        edits=[{"path": CART, "old_text": "  return sum(prices)\n", "new_text": "x"}]
    )

    # "  return sum(prices)\n" is a substring of "    return sum(prices)\n", so
    # use a tab to make a form that genuinely is not in the file.
    impl.edits[0].old_text = "\treturn sum(prices)\n"

    assert "was not found" in plan_change(impl, shop_repo).problems[0]


def test_old_text_that_occurs_twice_is_refused(make_repo, make_impl):
    """An ambiguous edit could change the wrong place."""
    repo = make_repo(
        {CART: "x = 1\ny = 1\n", "tests/test_cart.py": "def test(): pass\n"}
    )
    impl = make_impl(edits=[{"path": CART, "old_text": " = 1", "new_text": " = 2"}])

    problems = plan_change(impl, repo).problems

    assert "old_text occurs 2 times" in problems[0]
    assert "more surrounding lines" in problems[0]


def test_empty_or_unchanged_edits_are_refused(shop_repo: Path, make_impl):
    """An edit must name something and must change it."""
    impl = make_impl(
        edits=[
            {"path": CART, "old_text": "", "new_text": "x"},
            {"path": CART, "old_text": "sum(prices)", "new_text": "sum(prices)"},
        ]
    )

    problems = plan_change(impl, shop_repo).problems

    assert "edit 1 (src/shop/cart.py): old_text is empty" in problems
    assert "edit 2 (src/shop/cart.py): old_text and new_text are identical" in problems


def test_edits_to_tests_missing_files_and_unsafe_paths_are_refused(
    shop_repo: Path, make_impl
):
    """Existing tests may not be changed; a missing file needs new_files; a path
    outside the repository is never touched.
    """
    impl = make_impl(
        edits=[
            {"path": "tests/test_cart.py", "old_text": "3", "new_text": "4"},
            {"path": "src/shop/missing.py", "old_text": "a", "new_text": "b"},
            {"path": "../outside.py", "old_text": "a", "new_text": "b"},
        ]
    )

    problems = plan_change(impl, shop_repo).problems

    assert "this is a test file; existing tests must not be changed" in problems[0]
    assert "the file does not exist; use new_files to create it" in problems[1]
    assert "path is not inside the repository" in problems[2]


def test_misplaced_new_files_and_tests_are_refused(shop_repo: Path, make_impl):
    """A new source file that already exists, a test under new_files, a test
    file that already exists, and one not named like a test.
    """
    impl = Implementation.model_validate(
        {
            "instruction": "Do it.",
            "edits": [],
            "new_files": [
                {"path": CART, "content": "x = 1\n"},
                {"path": "tests/test_more.py", "content": "def test(): pass\n"},
            ],
            "test_files": [
                {"path": "tests/test_cart.py", "content": "def test(): pass\n"},
                {"path": "src/shop/checks.py", "content": "def test(): pass\n"},
            ],
        }
    )

    problems = plan_change(impl, shop_repo).problems

    assert f"new file {CART}: already exists; change it with an edit" in problems
    assert (
        "new file tests/test_more.py: this is a test file; put it under test_files"
        in problems
    )
    assert (
        "test file tests/test_cart.py: already exists; tests must go in new files"
        in problems
    )
    assert (
        "test file src/shop/checks.py: is not named or placed like a test file"
        in problems
    )


def test_an_answer_with_nothing_in_it_is_refused(shop_repo: Path):
    """No requirement, no change and no tests are three separate problems, all
    reported together so one repair can fix them.
    """
    impl = Implementation.model_validate(
        {"instruction": "  ", "edits": [], "new_files": [], "test_files": []}
    )

    assert plan_change(impl, shop_repo).problems == [
        "the instruction is empty",
        "no source change: there are no edits and no new files",
        "no test files were added",
    ]


def test_the_prompt_shows_the_target_file_and_an_example_test(
    shop_repo: Path, discount_spec
):
    """The author needs the exact file text to write edits against, and an
    existing test to copy conventions from.
    """
    prompt = build_prompt(shop_repo, discount_spec, ["tests/test_cart.py"], 60_000)

    assert "Title: Add percentage discounts" in prompt
    assert "=== src/shop/cart.py ===\ndef total(prices):" in prompt
    assert "=== tests/test_cart.py ===\nfrom shop.cart import total" in prompt
    assert "Your previous attempt was rejected" not in prompt


def test_a_repair_prompt_carries_the_failures_and_the_test_output(
    shop_repo: Path, discount_spec
):
    """ENG-26: the author is told exactly what was wrong last time."""
    prompt = build_prompt(
        shop_repo,
        discount_spec,
        ["tests/test_cart.py"],
        60_000,
        failures=["No new test fails on the original code."],
        log_tail="2 passed in 0.01s",
    )

    assert "Your previous attempt was rejected" in prompt
    assert "- No new test fails on the original code." in prompt
    assert "End of the test output from that attempt:\n2 passed in 0.01s" in prompt


def test_the_example_test_prefers_one_named_after_the_target(make_repo, discount_spec):
    """A test for the same module is the best guide to its conventions."""
    repo = make_repo(
        {
            "src/shop/cart.py": "x = 1\n",
            "tests/test_orders.py": "def test_orders(): pass\n",
            "tests/test_cart.py": "def test_cart(): pass\n",
            "tests/conftest.py": "import pytest\n",
        }
    )

    text = pick_example_test(
        repo,
        discount_spec,
        ["tests/conftest.py", "tests/test_cart.py", "tests/test_orders.py"],
        60_000,
    )

    assert text.startswith("=== tests/test_cart.py ===")


def test_a_repository_without_tests_gets_a_note_instead_of_an_example(
    shop_repo: Path, discount_spec
):
    """Nothing to copy from is said plainly."""
    assert "no tests to copy conventions from" in pick_example_test(
        shop_repo, discount_spec, [], 60_000
    )


def test_implement_task_asks_the_author_for_an_implementation(
    shop_repo: Path, discount_spec, make_impl
):
    """One request, the Implementation schema, the answer handed back."""
    answer = make_impl()
    llm = FakeLLM([answer])

    result = implement_task(
        llm, shop_repo, discount_spec, ["tests/test_cart.py"], 60_000
    )

    assert result is answer
    assert llm.requests[0][2] is Implementation
