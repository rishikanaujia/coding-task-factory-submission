"""What stage 5 observed about a candidate, in the form every check reads.

Two working copies of the repository are tested, both built from the task's
starting state:

    before: starting state + the new tests
    after:  starting state + the reference patch + the new tests

The starting state is the base commit, except for a bug-fix task, where it is
the base commit with the planted defect applied (docs/TDD.md, section 4.13).

`Observed` holds the results. Checks compare them; they never run anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from task_factory.engine.models import Baseline, TestRun

# How many test names a check's one-sentence detail lists before summarising.
LISTED = 10


def listed(tests: list[str]) -> str:
    """Up to `LISTED` names, comma separated, with a count of the rest."""
    shown = ", ".join(tests[:LISTED])
    extra = len(tests) - LISTED
    return f"{shown}, and {extra} more" if extra > 0 else shown


def _module_name(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".")


@dataclass(frozen=True)
class Observed:
    baseline: Baseline
    # Repository-relative paths of the task's new test files.
    test_paths: list[str]
    # The before state, run once: the new test files only, or for a bug-fix
    # task the whole suite, because existing tests must pass there too.
    before: TestRun
    # The whole suite, run several times with the patch applied.
    after: list[TestRun]
    patch: str
    instruction: str
    # True for a bug-fix task: the starting state holds a planted defect.
    bug_fix: bool = False

    @property
    def start(self) -> str:
        """What the starting state is called in a check's detail."""
        return (
            "the code with the planted defect" if self.bug_fix else "the original code"
        )

    @cached_property
    def new_tests(self) -> frozenset[str]:
        """Tests that come from the task's new files, as seen in the after state.

        Identified by the file the report records for each test, or failing
        that by the module name in the test's id.

        A new file that could not be imported is one entry with no class,
        named after the module. It counts as a new test, whether or not the
        report gives its file (not every pytest does): the rest of the suite
        runs on regardless, so a task with two new files must not be judged on
        the one that imported while the other is passed over. Fails closed:
        that entry is an error, so it is a new test that did not pass.
        """
        paths = set(self.test_paths)
        modules = tuple(_module_name(p) for p in self.test_paths)
        found = set()
        for run in self.after:
            for test_id in run.outcomes:
                classname, _, name = test_id.partition("::")
                if (
                    run.files.get(test_id) in paths
                    or any(
                        classname == m or classname.startswith(m + ".") for m in modules
                    )
                    or (not classname and name in modules)
                ):
                    found.add(test_id)
        return frozenset(found)

    @cached_property
    def passed_every_after_run(self) -> frozenset[str]:
        """Tests that passed in every run with the patch. Empty if there were none."""
        if not self.after:
            return frozenset()
        return frozenset(set.intersection(*(r.passed for r in self.after)))

    @cached_property
    def fail_to_pass(self) -> list[str]:
        """New tests that pass with the patch and did not pass without it."""
        return sorted(
            (self.new_tests & self.passed_every_after_run) - self.before.passed
        )

    @cached_property
    def pass_to_pass(self) -> list[str]:
        """New tests that pass both with and without the patch."""
        return sorted(self.new_tests & self.passed_every_after_run & self.before.passed)
