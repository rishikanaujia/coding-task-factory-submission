# Design

**Status: agreed design, partly built.** ROADMAP.md says which slices exist. This is the engine: Phase 0 of the product plan. It is a library with a command line and knows nothing about users, databases or the web application; the platform's workers will call it.

## Principles

- **The factory is the product.** Everything specific to one repository (how to install it, how to run its tests) is detected or configured, never hard-coded.
- **The model proposes, deterministic checks decide.** An AI model writes requirements, code and tests. Whether a task is accepted is decided only by running things and comparing results.
- **Fail closed.** A task that cannot be validated is rejected. Rejections are counted and reported, not hidden.
- **Evidence for every task.** Each accepted task carries a record of every check that was run on it and the result.
- **Variation is designed in.** Tasks are planned across a set of categories up front and near-duplicates are removed.
- **Repeatable.** Pinned repository commit, pinned dependencies, containerised test runs, and a recorded configuration for every run.

## Pipeline

```
repo ─► 1 Environment ─► 2 Map ─► 3 Propose ─► 4 Implement ─► 5 Validate ─► 6 Package ─► report
                                       ▲                          │
                                       └──── repair or reject ◄───┘
```

| Stage | What it does | Output |
|---|---|---|
| 1 Environment | Check out the repo at a fixed commit, detect install and test commands, build a container image, run the existing tests several times | Image plus a baseline: which tests pass reliably |
| 2 Map | Summarise the codebase: modules, public functions, which code the tests cover | Repo map used to choose where tasks go |
| 3 Propose | The model proposes task specs spread across the variation categories; near-duplicates are dropped | List of structured task specs |
| 4 Implement | For each spec, the model writes the requirement, the reference change (as exact edits to existing files, plus any new files) and the new tests | Candidate patch, tests and instruction |
| 5 Validate | Run every check below | Pass, or a specific failure |
| 6 Package | Write the task folder and its evidence file; add the task to the run report | Task packages and a summary report |

Stage 1 sorts the repository's own tests into three groups: reliably passing, already failing, and flaky (different results between runs). Only the reliably passing tests are used to judge a task; the other two groups are recorded and ignored. If no test passes reliably, the run stops there: no later result could be trusted.

The container may reach package indexes while it is built, so private dependencies can be installed. Test runs have no network access.

A validation failure goes back to stage 4 as a specific message (for example "the new tests already pass on the original code") for a limited number of repair attempts. After that the task is rejected and the reason recorded.

After a run, `task-factory harbor` can write the accepted packages as Harbor tasks, the format the hackathon grades. It is a translation of the stored package, not a stage: it uses no model, changes no package, and leaves out with the reason any task it cannot write faithfully (a bug fix, or a patch that changes a test file). Grading inside a Harbor task reads test results the way stage 5 does. See [the package reference](reference/task-package.md#as-a-harbor-task).

## Validation checks

**Hard gates** reject the task:

| Check | Proves |
|---|---|
| Patch applies cleanly to the base commit | The task is reproducible |
| Existing tests pass with the patch | The change does not break the repo |
| New tests fail on the original code | The tests actually detect the missing behaviour |
| New tests pass with the patch | The task is solvable |
| Same results across repeated runs | The tests are not flaky |
| Instruction does not contain the solution code | The task is not given away |

A test module that cannot be imported is recorded as an error and does not stop the rest of the suite. In the baseline it is listed as failing and ignored; in a task it is a test that did not pass, as are the tests of any module the patch stops importing. Details: [TDD](TDD.md), sections 4.4 and 4.5.

**Soft checks** affect a quality score and are shown in the evidence:

| Check | Proves |
|---|---|
| Blind solve: a separate model run sees only the instruction and must pass the tests | The instruction is sufficient and the tests are not tied to one particular implementation |
| Partial patch: remove part of the reference change and expect test failures | The tests cover the whole requirement |
| Similarity to other tasks in the run | Variation is real |
| Size estimate: files and lines changed | Difficulty spread |

When an accepted task fails partial patch, the author is asked once more, shown the parts of its change that no test checks, for tests that fail without each part (or to drop a part that changes no behaviour). The new answer replaces the accepted one only if it passes all six hard checks again and partial patch as well; otherwise the task stays exactly as it was accepted. The checks decide which answer is kept, never the model, and the evidence records that a repair was tried and whether it was kept (ENG-58).

## Variation

Each task is tagged on three axes, and a run aims to spread tasks across them:

- **Type:** bug fix, new feature, behaviour change.
- **Area:** which module or part of the codebase.
- **Size:** small (one function), medium (one file), large (several files).

For bug-fix tasks, the starting point is a copy of the repository with a defect introduced, and the reference change restores the correct behaviour. The defect must be one the repository's own tests do not catch. See [TDD.md](TDD.md), section 4.13.

The run report shows the count per category and the similarity scores, as the evidence for the variation criterion.

## Run report

One summary per run: tasks proposed, accepted and rejected (with reasons), the result of every check for each accepted task, the category spread, model and settings used, time and cost. This is what the live demo shows.

## Code structure (intended)

- One module per stage and one module per check, each check returning a structured result.
- The model client and the container runner sit behind small interfaces so tests can replace them with fakes.
- Model provider, model name and key come from configuration (`.env`, with a documented `.env.example`).
- Task specs come back from the model as structured output, not free text.

## Development repositories

Two open-source repositories stand in until the hackathon organisers supply theirs. Facts are as checked on GitHub on 28 November 2026.

| | `pallets/itsdangerous` | `pallets/click` |
|---|---|---|
| Used for | The first end-to-end slice | The realistic test |
| What it is | A small library for signing data | A command-line interface toolkit |
| Licence | BSD-3-Clause | BSD-3-Clause |
| Python | 3.10 or later | 3.11 or later |
| Build backend | flit | flit |
| Test dependencies | A dependency group named `tests` (pytest, freezegun) | A dependency group named `tests` (pytest) |
| Tests | `tests/test_itsdangerous/`, 5 modules | `tests/`, about 20 modules |
| Largest source file | `serializer.py`, about 16 KB | `core.py`, about 156 KB |
| pytest setting to know | Warnings are errors | Warnings are errors |
| Last pushed | June 2025 | November 2026 |
| Baseline measured | 297 reliably passing, 0 failing, 0 flaky | 2,604 reliably passing, 24 failing, 0 flaky |

What each one tests in the engine:

- **Both:** detecting test dependencies from a dependency group, and installing a project that builds with flit, not setuptools.
- **Both:** a change that triggers a warning fails the tests, which will cost repair attempts but is correct.
- **click:** edits to a very large file, where returning whole files would not be workable; and a baseline in which some tests may be skipped or fail in a container (Windows console and terminal handling).
- **itsdangerous:** small files, so the author sees everything and problems are quick to diagnose.

Both are well known and models have seen them many times. That does not matter for testing the factory, but results on them say nothing reliable about how good a model is.

## Open decisions

Product-level decisions are recorded in PRODUCT_PLAN.md. The engine-level ones:

| Decision | Recommendation |
|---|---|
| Model provider | Decided: configurable, through an OpenAI-compatible gateway first, with separate reasoning and non-reasoning settings. Configured locally and tested with `task-factory models` |
| Languages supported first | Decided: Python repositories with pytest |
| Repositories to develop against | Decided: `pallets/itsdangerous` first, then `pallets/click`. See [Development repositories](#development-repositories) |
| Task package layout | See [reference/task-package.md](reference/task-package.md); adapt when the official template arrives |
| Security-related tasks | Avoid until the organisers rule on them |
