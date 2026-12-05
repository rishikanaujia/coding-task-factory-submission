"""Tests for the solver and the two soft checks, blind solve and partial patch.

The rule every test here leans on: a soft check is evidence. It is recorded
with the task, and it can never change whether the task is accepted.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from task_factory.engine import pipeline
from task_factory.engine.checks import blind_solve, partial_patch
from task_factory.engine.checks.partial_patch import Hunk, HunkResult, split_hunks
from task_factory.engine.config import EngineSettings
from task_factory.engine.errors import LLMError
from task_factory.engine.llm import FakeLLM
from task_factory.engine.models import Baseline, FileRequest, Solution, TestRun
from task_factory.engine.runner import LocalRunner
from task_factory.engine.solver import MAX_FILES, readable_files, solve
from task_factory.engine.stages.environment import prepare_environment

CART = "src/shop/cart.py"

# A change in two parts: the function, and a helper module it calls.
RULES_FILE = {
    "path": "src/shop/rules.py",
    "content": (
        "def check_percent(percent):\n"
        "    if not 0 <= percent <= 100:\n"
        '        raise ValueError("percent must be between 0 and 100")\n'
    ),
}
EDIT_USING_RULES = {
    "path": CART,
    "old_text": "    return sum(prices)\n",
    "new_text": (
        "    return sum(prices)\n\n\n"
        "def apply_discount(amount, percent):\n"
        "    from shop.rules import check_percent\n\n"
        "    check_percent(percent)\n"
        "    return amount * (100 - percent) / 100\n"
    ),
}
# A second file nothing uses and no test looks at.
UNUSED_FILE = {"path": "src/shop/notes.py", "content": "NOTE = 'unused'\n"}

WRONG_EDIT = {
    "path": CART,
    "old_text": "    return sum(prices)\n",
    "new_text": (
        "    return sum(prices)\n\n\n"
        "def apply_discount(amount, percent):\n"
        "    return amount - percent\n"
    ),
}


@pytest.fixture
def build(shop_repo: Path, tmp_path: Path, discount_spec):
    """Build the discount task with a scripted author and, optionally, solver."""
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)

    def run(impl, solver: FakeLLM | None = None, **settings):
        return pipeline.build_task(
            discount_spec,
            env,
            work / "base",
            FakeLLM([impl]),
            runner,
            EngineSettings(**settings),
            work / "task",
            ["tests/test_cart.py"],
            solver,
        )

    return run


def _check(outcome, name: str):
    return next((c for c in outcome.validation.checks if c.name == name), None)


# --- blind solve ---------------------------------------------------------------


def test_a_solver_that_solves_the_task_passes_blind_solve(
    build, make_impl, solver_answers
):
    """ENG-27: given only the requirement, the solver's change passes the new
    tests and breaks nothing.
    """
    solver = FakeLLM(solver_answers())

    outcome = build(make_impl(), solver)

    check = _check(outcome, "blind_solve")
    assert outcome.accepted
    assert check.passed is True and check.hard is False
    assert check.data["new_tests"] == 2
    assert check.data["files_changed"] == [CART]
    assert solver.remaining == 0


def test_the_solver_sees_the_requirement_and_never_the_tests_or_the_patch(
    build, make_impl, solver_answers
):
    """What makes the solve blind. The solver's two prompts hold the
    requirement and the original file, and nothing of the reference change or
    the new tests.
    """
    solver = FakeLLM(solver_answers())

    build(make_impl(), solver)

    first, second = (request[1] for request in solver.requests)
    assert "Add `apply_discount(amount, percent)`" in first
    assert "src/shop/cart.py" in first
    assert "def total(prices):" in second
    for prompt in (first, second):
        assert "test_discount" not in prompt
        assert "def apply_discount" not in prompt
        assert "percent must be between" not in prompt


def test_a_wrong_solution_fails_blind_solve_but_not_the_task(
    build, make_impl, solver_answers
):
    """The soft-check rule: the solver got it wrong, the check says so, and
    the task is still accepted.
    """
    outcome = build(make_impl(), FakeLLM(solver_answers(edits=[WRONG_EDIT])))

    check = _check(outcome, "blind_solve")
    assert outcome.accepted is True
    assert outcome.validation.accepted is True
    assert check.passed is False and check.hard is False
    assert check.data["new_tests_not_passing"] == [
        "tests.test_discount::test_discount_reduces_amount",
        "tests.test_discount::test_discount_rejects_out_of_range_percent",
    ]
    assert "do not pass" in check.detail


def test_a_solution_that_breaks_existing_tests_fails_blind_solve(
    build, make_impl, solver_answers
):
    """Passing the new tests is not enough if the solver broke what worked."""
    edit = {
        "path": CART,
        "old_text": "    return sum(prices)\n",
        "new_text": (
            "    return sum(prices) + 1\n\n\n"
            "def apply_discount(amount, percent):\n"
            "    if not 0 <= percent <= 100:\n"
            '        raise ValueError("bad")\n'
            "    return amount * (100 - percent) / 100\n"
        ),
    }

    outcome = build(make_impl(), FakeLLM(solver_answers(edits=[edit])))

    check = _check(outcome, "blind_solve")
    assert outcome.accepted is True
    assert check.passed is False
    assert check.data["new_tests_not_passing"] == []
    assert len(check.data["existing_tests_broken"]) == 2


def test_a_solver_that_gives_no_answer_is_recorded_and_the_task_kept(build, make_impl):
    """A model failure in a soft check must not lose an accepted task."""
    outcome = build(make_impl(), FakeLLM([LLMError("rate limited")]))

    check = _check(outcome, "blind_solve")
    assert outcome.accepted is True
    assert check.passed is False
    assert check.data == {"tested": False}
    assert "rate limited" in check.detail


def test_a_solver_that_edits_a_test_file_has_no_usable_answer(
    build, make_impl, solver_answers
):
    """The solver may not touch tests; otherwise it could pass by changing them."""
    cheat = {
        "path": "tests/test_cart.py",
        "old_text": "assert total([1, 2]) == 3",
        "new_text": "assert True",
    }

    outcome = build(
        make_impl(),
        FakeLLM(solver_answers(edits=[cheat], paths=["tests/test_cart.py"])),
    )

    check = _check(outcome, "blind_solve")
    assert check.passed is False
    assert "this is a test file" in check.detail


def test_blind_solve_is_absent_when_not_run(build, make_impl, solver_answers):
    """Never invent results: with no solver, or with the check switched off,
    there is no blind-solve entry at all, and the solver is not asked.
    """
    no_solver = build(make_impl())
    solver = FakeLLM(solver_answers())
    switched_off = build(make_impl(), solver, blind_solve=False)

    assert _check(no_solver, "blind_solve") is None
    assert _check(switched_off, "blind_solve") is None
    assert solver.requests == []
    assert no_solver.accepted and switched_off.accepted


def test_soft_checks_do_not_run_on_a_rejected_task(build, make_impl, solver_answers):
    """They are evidence about accepted tasks; a rejected one costs nothing more."""
    toothless = (
        "from shop.cart import total\n\n\n"
        "def test_total_again():\n    assert total([5]) == 5\n"
    )
    solver = FakeLLM(solver_answers())

    outcome = build(make_impl(tests=toothless), solver, max_repairs=0)

    assert outcome.accepted is False
    assert solver.requests == []
    assert _check(outcome, "partial_patch") is None


def test_blind_solve_with_nothing_expected_does_not_pass():
    """Fail closed: no new tests to judge by is not a pass."""
    run = TestRun(
        command="pytest", exit_code=0, duration_s=0.1, outcomes={"a": "passed"}
    )
    baseline = Baseline(
        runs=2, command="pytest", stable_passing=["a"], failing=[], flaky=[]
    )

    assert blind_solve.check([], baseline, run, []).passed is False


# --- the solver ------------------------------------------------------------------


def test_the_solver_can_only_read_tracked_files_and_only_so_many(shop_repo: Path):
    """Paths from a model are data: unsafe, missing and repeated ones are
    dropped, and the number is capped.
    """
    request = FileRequest(
        paths=[
            "../outside.py",
            "/etc/passwd",
            ".git/config",
            "src/shop/missing.py",
            "./src/shop/cart.py",
            "src/shop/cart.py",
            "tests/test_cart.py",
        ]
    )

    assert readable_files(request, shop_repo) == [
        "src/shop/cart.py",
        "tests/test_cart.py",
    ]
    many = FileRequest(paths=["README.md"] * 3 + ["src/shop/cart.py"])
    assert len(readable_files(many, shop_repo)) == 2
    assert MAX_FILES == 8


def test_a_solver_that_asks_for_no_real_file_has_no_usable_answer(shop_repo: Path):
    """Nothing to show it, so the second request is not made."""
    llm = FakeLLM([FileRequest(paths=["nowhere.py"])])

    solved = solve(llm, shop_repo, "Do something.", 60_000)

    assert solved.problems == [
        "the solver asked for no file that exists in the repository"
    ]
    assert len(llm.requests) == 1


def test_a_solver_edit_that_does_not_match_is_a_problem_not_a_guess(shop_repo: Path):
    """The same exact-match rule as the author: no fuzzy matching."""
    bad = {"path": CART, "old_text": "return  sum(prices)", "new_text": "return 0"}
    llm = FakeLLM(
        [FileRequest(paths=[CART]), Solution.model_validate({"edits": [bad]})]
    )

    solved = solve(llm, shop_repo, "Do something.", 60_000)

    assert "old_text was not found" in solved.problems[0]


# --- partial patch -----------------------------------------------------------------


def test_every_part_of_a_two_part_change_is_needed(build, make_impl):
    """ENG-28: leave out either the function or the helper module it calls,
    and a new test fails.
    """
    outcome = build(make_impl(edits=[EDIT_USING_RULES], new_files=[RULES_FILE]))

    check = _check(outcome, "partial_patch")
    assert outcome.accepted
    assert check.passed is True and check.hard is False
    assert check.data["hunks"] == 2 and check.data["tested"] == 2
    assert check.data["not_needed_by_any_test"] == []


def test_a_part_no_test_needs_fails_partial_patch_but_not_the_task(build, make_impl):
    """The change adds a file nothing uses. The tests cannot tell whether it is
    there, the check names it, and the task is still accepted.
    """
    outcome = build(make_impl(new_files=[UNUSED_FILE]))

    check = _check(outcome, "partial_patch")
    assert outcome.accepted is True
    assert check.passed is False and check.hard is False
    assert len(check.data["not_needed_by_any_test"]) == 1
    assert check.data["not_needed_by_any_test"][0].startswith("src/shop/notes.py")
    assert "can be left out" in check.detail


def test_a_single_hunk_patch_is_not_run_and_says_why(build, make_impl):
    """Leaving out the only hunk is the original code, which a hard check
    already covers. The result says that instead of claiming a test was made.
    """
    outcome = build(make_impl())

    check = _check(outcome, "partial_patch")
    assert check.passed is True
    assert check.data == {"hunks": 1, "tested": 0}
    assert "single hunk" in check.detail


def test_partial_patch_is_absent_when_switched_off(build, make_impl):
    """A check that was not run is not in the evidence."""
    outcome = build(make_impl(), partial_patch=False)

    assert outcome.accepted
    assert [c.name for c in outcome.validation.checks if not c.hard] == []


def test_the_six_hard_checks_cannot_be_switched_off(build, make_impl):
    """Both soft checks off: the six hard checks are all still there."""
    outcome = build(make_impl(), partial_patch=False, blind_solve=False)

    assert [c.name for c in outcome.validation.checks] == [
        "patch_applies",
        "new_tests_pass_with_patch",
        "new_tests_fail_without_patch",
        "existing_tests_still_pass",
        "new_tests_stable_across_runs",
        "instruction_has_no_solution_code",
    ]
    assert not hasattr(EngineSettings(), "patch_applies")


PATCH = """\
diff --git a/a.py b/a.py
index 1111111..2222222 100644
--- a/a.py
+++ b/a.py
@@ -1,3 +1,4 @@
 one
+ONE
 two
 three
@@ -20,3 +21,4 @@
 twenty
+TWENTY
 more
 more
diff --git a/new.py b/new.py
new file mode 100644
index 0000000..3333333
--- /dev/null
+++ b/new.py
@@ -0,0 +1,1 @@
+created
"""


def test_a_patch_is_split_into_one_part_per_hunk():
    """Two hunks in one file and a new file make three removable parts."""
    hunks = split_hunks(PATCH)

    assert [(h.path, h.header) for h in hunks] == [
        ("a.py", "@@ -1,3 +1,4 @@"),
        ("a.py", "@@ -20,3 +21,4 @@"),
        ("new.py", "@@ -0,0 +1,1 @@"),
    ]
    assert "+ONE" not in hunks[0].patch_without and "+TWENTY" in hunks[0].patch_without
    assert "+TWENTY" not in hunks[1].patch_without and "+ONE" in hunks[1].patch_without
    # Leaving out a file's only hunk leaves out its whole section, so the new
    # file is not created empty.
    assert "new.py" not in hunks[2].patch_without
    assert hunks[2].patch_without.count("diff --git") == 1


def test_a_patch_with_one_hunk_left_out_still_applies_with_git(make_repo):
    """The reduced patch is real input to `git apply`, including when the hunk
    left out comes before another in the same file.
    """
    lines = [f"line {n}\n" for n in range(1, 31)]
    repo = make_repo({"a.py": "".join(lines)})
    changed = list(lines)
    changed[1] = "line 2 changed\n"
    changed[24] = "line 25 changed\n"
    (repo / "a.py").write_text("".join(changed))
    patch = subprocess.run(
        ["git", "diff"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    hunks = split_hunks(patch)
    assert len(hunks) == 2

    cases = (
        (hunks[0], "line 25 changed", "line 2 changed"),
        (hunks[1], "line 2 changed", "line 25 changed"),
    )
    for hunk, kept, dropped in cases:
        subprocess.run(["git", "checkout", "-q", "a.py"], cwd=repo, check=True)
        subprocess.run(
            ["git", "apply"], cwd=repo, input=hunk.patch_without, text=True, check=True
        )
        text = (repo / "a.py").read_text()
        assert kept in text and dropped not in text


def test_partial_patch_does_not_pass_when_nothing_could_be_tested():
    """Fail closed: every reduced patch failed to apply, so nothing was shown."""
    hunk = Hunk("a.py", "@@ -1 +1 @@", "")
    results = [HunkResult(hunk, False, ()), HunkResult(hunk, False, ())]

    check = partial_patch.check(2, results)

    assert check.passed is False
    assert len(check.data["could_not_be_left_out_alone"]) == 2


def test_partial_patch_says_when_only_some_hunks_were_examined():
    """A long patch has its first hunks tested; the detail does not claim all."""
    hunk = Hunk("a.py", "@@ -1 +1 @@", "")
    results = [HunkResult(hunk, True, ("t",))] * 8

    check = partial_patch.check(12, results)

    assert check.passed is True
    assert "any one of the 8 hunks tested" in check.detail
    assert "4 were not examined" in check.detail
    assert check.data["not_examined"] == 4


FUNCTION = (
    "def area(width, height):\n"
    '    """Area of a rectangle."""\n'
    "    # multiply\n"
    "    return width * height\n"
)


@pytest.mark.parametrize(
    ("changed", "inert"),
    [
        (FUNCTION.replace("Area of a rectangle.", "Area, in square units."), True),
        (FUNCTION.replace("# multiply", "# width times height"), True),
        ('"""A module docstring."""\n' + FUNCTION, True),
        (
            "from typing import overload\n" + FUNCTION,
            False,
        ),
        (FUNCTION.replace("width * height", "width + height"), False),
        (FUNCTION.replace("(width, height)", "(width, height, depth=1)"), False),
        (FUNCTION + "\nSCALE = 2\n", False),
        (FUNCTION.replace("return", "return (") + ")", True),
    ],
)
def test_only_comments_docstrings_and_overloads_cannot_change_behaviour(
    changed: str, inert: bool
):
    """What may be set aside untested. Anything that changes the code itself,
    including a signature or an import, must be tested.
    """
    assert partial_patch.cannot_change_behaviour("a.py", changed, FUNCTION) is inert


def test_an_overload_stub_cannot_change_behaviour():
    """Seen on itsdangerous: a new parameter was added to five `@overload`
    signatures. They exist for type checkers only, and each was flagged as
    untested.
    """
    without = (
        "import typing as t\n"
        "class S:\n"
        "    @t.overload\n"
        "    def __init__(self, key: str): ...\n"
        "    def __init__(self, key, compress=True):\n"
        "        self.key = key\n"
    )
    with_hunk = without.replace(
        "key: str): ...", "key: str, compress: bool = True): ..."
    )

    assert partial_patch.cannot_change_behaviour("s.py", with_hunk, without) is True
    assert (
        partial_patch.cannot_change_behaviour(
            "s.py", without.replace("compress=True", "compress=False"), without
        )
        is False
    )


def test_what_cannot_be_parsed_is_treated_as_able_to_change_behaviour():
    """Fail closed: a file that is not Python, or does not parse, is tested."""
    assert partial_patch.cannot_change_behaviour("a.txt", "x", "x") is False
    assert partial_patch.cannot_change_behaviour("a.py", "def (:", "def (:") is False


def test_a_docstring_hunk_is_set_aside_not_counted_against_the_task(
    make_repo, tmp_path: Path, discount_spec
):
    """The case from the first real runs. A change documents a new parameter in
    one hunk and implements it in another, far enough apart to be separate
    hunks. The documentation hunk is listed as untestable; the check passes on
    the hunk that matters.
    """
    filler = "".join(f"FILLER_{n} = {n}\n" for n in range(12))
    cart = (
        '"""Cart helpers.\n\nFunctions: total.\n"""\n\n'
        + filler
        + "\n\ndef total(prices):\n    return sum(prices)\n"
    )
    repo = make_repo(
        {
            "src/shop/__init__.py": "",
            "src/shop/cart.py": cart,
            "tests/test_cart.py": (
                "from shop.cart import total\n\n\n"
                "def test_total():\n    assert total([1, 2]) == 3\n"
            ),
        }
    )
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(repo), None, EngineSettings(), runner, work)
    from task_factory.engine.models import Implementation

    impl = Implementation.model_validate(
        {
            "instruction": "Add `double(prices)`, returning twice the total.",
            "test_files": [
                {
                    "path": "tests/test_double.py",
                    "content": (
                        "from shop.cart import double\n\n\n"
                        "def test_double():\n    assert double([1, 2]) == 6\n"
                    ),
                }
            ],
            "edits": [
                {
                    "path": "src/shop/cart.py",
                    "old_text": "Functions: total.",
                    "new_text": "Functions: total, double.",
                },
                {
                    "path": "src/shop/cart.py",
                    "old_text": "    return sum(prices)\n",
                    "new_text": (
                        "    return sum(prices)\n\n\n"
                        "def double(prices):\n    return 2 * total(prices)\n"
                    ),
                },
            ],
        }
    )

    outcome = pipeline.build_task(
        discount_spec,
        env,
        work / "base",
        FakeLLM([impl]),
        runner,
        EngineSettings(),
        work / "task",
        ["tests/test_cart.py"],
    )

    check = _check(outcome, "partial_patch")
    assert outcome.accepted
    assert check.data["hunks"] == 2 and check.data["tested"] == 1
    assert len(check.data["documentation_or_typing_only"]) == 1
    assert check.data["not_needed_by_any_test"] == []
    assert check.passed is True
    assert "1 more only touch comments, docstrings or typing stubs" in check.detail


def test_a_patch_of_only_untestable_hunks_passes_and_says_so():
    """Nothing a test could detect is different from nothing was tested."""
    hunk = Hunk("a.py", "@@ -1 +1 @@", "")
    inert = HunkResult(hunk, True, (), inert=True)

    check = partial_patch.check(2, [inert, inert])

    assert check.passed is True
    assert check.data["tested"] == 0
    assert "nothing a test could detect" in check.detail


# --- a repair for untested parts (ENG-58) -----------------------------------------


@pytest.fixture
def build_with(shop_repo: Path, tmp_path: Path, discount_spec):
    """Build the discount task with a scripted author giving these answers in
    order. Returns the outcome and the author, to see what it was asked.
    """
    work = tmp_path / "work"
    runner = LocalRunner()
    env = prepare_environment(str(shop_repo), None, EngineSettings(), runner, work)

    def run(answers, **settings):
        author = FakeLLM(answers)
        outcome = pipeline.build_task(
            discount_spec,
            env,
            work / "base",
            author,
            runner,
            EngineSettings(blind_solve=False, **settings),
            work / "task",
            ["tests/test_cart.py"],
        )
        return outcome, author

    return run


def test_untested_parts_are_shown_to_the_author_and_a_covered_answer_is_kept(
    build_with, make_impl
):
    """The first answer adds a file no test needs. The author is shown that
    part and answers again without it; that answer passes every hard check and
    partial patch, so it is the one kept, and the evidence says so.
    """
    outcome, author = build_with([make_impl(new_files=[UNUSED_FILE]), make_impl()])

    check = _check(outcome, "partial_patch")
    assert outcome.accepted is True
    assert check.passed is True
    assert check.data["repair"] == {"tried": True, "kept": True, "why": []}
    assert "repaired task" in check.detail
    assert "notes.py" not in outcome.validation.patch
    assert (outcome.attempts, outcome.attempt_failures) == (2, [["partial_patch"]])
    repair_prompt = author.requests[-1][1]
    assert "do not check every part of its change" in repair_prompt
    assert "Untested part:" in repair_prompt and "src/shop/notes.py" in repair_prompt


def test_an_answer_that_still_leaves_parts_untested_is_not_kept(build_with, make_impl):
    """The same answer again: still untested, so the task stays as it was
    first accepted, and the check still does not pass.
    """
    first = make_impl(new_files=[UNUSED_FILE])

    outcome, _ = build_with([first, first])

    check = _check(outcome, "partial_patch")
    assert outcome.accepted is True
    assert check.passed is False
    assert check.data["repair"] == {
        "tried": True,
        "kept": False,
        "why": ["partial_patch"],
    }
    assert "was not kept" in check.detail
    assert "notes.py" in outcome.validation.patch
    assert outcome.attempt_failures == [["partial_patch"], ["partial_patch"]]


def test_an_answer_that_fails_a_hard_check_is_not_kept(build_with, make_impl):
    """A repair can never lose a task: a wrong answer leaves the accepted one."""
    first = make_impl(new_files=[UNUSED_FILE])

    outcome, _ = build_with([first, make_impl(edits=[WRONG_EDIT])])

    check = _check(outcome, "partial_patch")
    assert outcome.accepted is True
    assert check.data["repair"]["kept"] is False
    assert "new_tests_pass_with_patch" in check.data["repair"]["why"]
    assert "notes.py" in outcome.validation.patch
    assert all(c.passed for c in outcome.validation.checks if c.hard)


def test_no_answer_to_the_repair_keeps_the_task(build_with, make_impl):
    """The author gives no second answer: a model error, recorded, and the
    accepted task is kept.
    """
    outcome, _ = build_with([make_impl(new_files=[UNUSED_FILE])])

    check = _check(outcome, "partial_patch")
    assert outcome.accepted is True
    assert check.data["repair"]["kept"] is False
    assert check.data["repair"]["why"][0].startswith("model error")


def test_no_repair_when_every_part_is_tested_or_when_switched_off(
    build_with, make_impl
):
    """One request when nothing is untested, and one when the repair is off."""
    covered, author = build_with(
        [make_impl(edits=[EDIT_USING_RULES], new_files=[RULES_FILE])]
    )
    off, off_author = build_with(
        [make_impl(new_files=[UNUSED_FILE])], repair_untested=False
    )

    assert (covered.attempts, len(author.requests)) == (1, 1)
    assert "repair" not in _check(covered, "partial_patch").data
    assert (off.attempts, len(off_author.requests)) == (1, 1)
    assert _check(off, "partial_patch").passed is False
    assert "repair" not in _check(off, "partial_patch").data
