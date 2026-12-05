# Task package

This is the product's own format. The hackathon's organisers have since published the format they grade, which is Harbor's (version 0.25); `task-factory harbor` writes a package in that format, as described in [As a Harbor task](#as-a-harbor-task) below. The package itself is unchanged by it.

## Layout

```
runs/<run-id>/
├── report.json         the run report, as data
├── report.md           the same report, as a page
└── tasks/<task-id>/
    ├── instruction.md      the requirement, as given to whoever solves the task
    ├── task.toml           repository, base commit, category tags, how to run the tests
    ├── solution/
    │   └── patch.diff      the reference change against the base commit
    ├── tests/              the new tests for this task
    └── evidence.json       every validation check that was run, and its result
```

A run id is the run's start time in UTC, for example `run_20261128_101502`. A task id is the task's position in the run and a short form of its title, for example `001-add-percentage-discounts`. Rejected tasks get an id and appear in the report, but have no folder.

A bug-fix task has one more file, `setup/bug.diff`: the patch that plants the defect. Applied to the base commit, it gives the state the task starts from, and `solution/patch.diff` applies to that state. `task.toml` records it.

## What each file holds

| File | Contents |
|---|---|
| `instruction.md` | What to build or fix, in plain language, with enough detail to solve it without seeing the solution. No solution code |
| `task.toml` | Format version and task id; title, type, area, size and summary; repository address and base commit; runner, container image, Python version, install command and test command; the new test files, the new tests that fail without the change and pass with it, the new tests that pass either way, and the number of existing tests that must still pass |
| `solution/patch.diff` | Only the difference from the base commit, not a copy of the repository |
| `tests/` | Test files added for this task, at the paths they have in the repository. `tests/tests/test_x.py` is copied to `tests/test_x.py` |
| `evidence.json` | Each check with its name, result, whether it is hard or soft, one-sentence detail and data. The six hard checks are always present; a soft check (`blind_solve`, `partial_patch`) is present only if it was run. Also the commands run and how many times each state was tested; the baseline, including the names of the existing tests that must still pass; the number of attempts and why earlier ones failed; files and lines changed; the models and settings used |

A package that was edited by a person after it was generated has one more key in `evidence.json`, `provenance`: that it was edited, and the number of the revision it was edited from. It names no person. An edited package was validated without a model, so its `models` is empty and it has no `blind_solve` result. A generated package has no `provenance`.

## Rules

- A package must be reproducible from its own contents: base commit plus patch plus tests plus the recorded command.
- The package never contains the original repository's code beyond what the diff shows.
- A package is only written for tasks that passed every hard gate in [DESIGN.md](../DESIGN.md#validation-checks). The writer checks the recorded results itself and refuses otherwise.
- The patch in the package is byte for byte the patch that was validated.
- A package holds nothing private to whoever generated it. Repository addresses are written without user names or passwords, and models are named without the address they were reached at.
- A package is written to a temporary folder and renamed into place, so a folder under `tasks/` is always complete. An existing package is never overwritten.

## A download with parts left out

In the product, a workspace can have its downloads leave out the reference patch, the validation evidence, or the models and settings inside the evidence (Settings, Export formats). The evidence is always left out when the patch is. Such a download is not a package: `task-factory validate` needs the patch and the evidence. It says so in a file `LEFT-OUT.md` at its top, and its name ends `-partial.zip`. A bug-fix task keeps `setup/bug.diff`, which it cannot be started without and which shows where the defect is. The stored package is never changed.

## Reproducing a task by hand

1. Clone the repository in `task.toml` and check out `base_commit`.
2. Copy the contents of the package's `tests/` folder into the clone.
3. Run the test command on the new test files, in the recorded image or an equivalent environment. The fail-to-pass tests fail.
4. Apply `solution/patch.diff` with `git apply` and run the whole suite. Every test passes.

`task-factory validate <package>` does all of this and applies the six checks.

## As a Harbor task

`task-factory harbor <run or package> --out <folder> --license <SPDX id>` writes each accepted task as a [Harbor](https://pypi.org/project/harbor/) task (Harbor 0.25), the format the Innodata hackathon grades with `harbor run -a nop` (reward 0) and `harbor run -a oracle` (reward 1). It is built by `task_factory/utils/harbor.py` from the stored package alone; the package is not changed.

```
<out>/
├── manifest.json            what was written, and what was left out and why
└── <task-id>/
    ├── instruction.md       the package's requirement, unchanged
    ├── task.toml            Harbor's settings, and under [metadata] the repository, base commit, licence, type and size
    ├── environment/
    │   └── Dockerfile       clones the repository at the base commit and installs it with the recorded command
    ├── solution/
    │   ├── patch.diff       the package's patch, byte for byte
    │   └── solve.sh         applies it with git apply
    └── tests/
        ├── test.sh          puts the repository's tests back as they were, adds the new ones, and grades
        ├── grade.py         runs the suite once and writes the reward
        ├── fail_to_pass.json
        ├── pass_to_pass.json
        └── files/           the new test files, at their paths in the repository
```

- **Reward.** 0 if any test in `pass_to_pass.json` does not pass; otherwise the share of the tests in `fail_to_pass.json` that pass. A test that is missing from the report counts as not passing. If grading cannot finish, no reward is written and Harbor records an error.
- **Test names** are written as they were validated (`<classname>::<name>` from a JUnit report), never rewritten, and `grade.py` reads them the same way the engine does. `pass_to_pass.json` holds the existing tests that passed reliably at baseline and any new test that passes either way.
- **What the solver cannot change.** The agent runs as an ordinary user; grading runs as root afterwards. Before grading, `test.sh` puts every existing test file and `conftest.py` back as it was at the base commit and removes any the solver added, removes any `sitecustomize.py`, `usercustomize.py` or `.pth` file it added, and runs pytest with the base commit's own pytest configuration, recorded when the image was built, so a solution may still change `pyproject.toml`. Grading continues past a test file that cannot be imported (as the new tests cannot before the feature exists), so the existing tests are still reported. Harbor's linter warns that grading shares the agent's container; that is deliberate, because a second container would have to install the repository again. Automatically loaded pytest plugins stay on, because the baseline was measured with them.
- **Left out**, and listed in `manifest.json` with the reason: a bug-fix task (it starts from a planted defect, and the hackathon allows only feature work), and a task whose patch changes a file the grader puts back (a test file or `conftest.py`).
- **The licence** is the one given with `--license`, written as given. Without it `task.toml` says `not recorded`: the package does not record a licence, and none is guessed.
- **The repository must be reachable** from the machine that builds the image: the Dockerfile clones the address recorded in the package, which never holds a credential.
- An existing task folder under `--out` is never overwritten; each is written to a temporary folder and renamed into place.

**From the web application** (docs/SRS.md, TSK-15). A task's page has a **Harbor task** button, and a frozen version of a task set a **Harbor tasks** button. Each gives a zip of the folders above with `manifest.json`, built by the same function as the command line (`harbor.task_files`), so the files are the same; `solve.sh` and `test.sh` are marked executable in the zip. The licence is the one recorded on the repository's page (Licence), and `not recorded` without one. The download is refused where the workspace's export settings leave out the reference patch. An owner can make it the format offered first (Settings, Export formats).
