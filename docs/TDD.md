# Technical Design Document

**Product:** Task Factory (working name)
**Version:** 0.1, draft for review
**Date:** 28 November 2026
**Status:** design, with the engine being built in slices. ROADMAP.md says which exist.

## 1. Introduction

### 1.1 Purpose

This document says how the system is built: components, data, interfaces, and the reasoning behind the choices that are hard to change later. What the system must do is in the [SRS](SRS.md); why it exists is in the BRD; decisions and phases are in the product plan. Requirement identifiers such as `ENG-21` refer to the SRS.

### 1.2 Audience

Whoever builds, reviews or operates the system.

### 1.3 Conventions

- "Engine" is the open-source library and command line. "Platform" is everything around it.
- A design choice that is not yet settled is listed in [section 13](#13-open-design-questions), with a recommendation.
- Code shown is illustrative of shape, not final.

### 1.4 Technology stack

| Layer | Choice | Reason |
|---|---|---|
| Engine | Python 3.12+, Pydantic, Docker command line, pytest JUnit reports | Same language as the first supported repositories; no service dependencies |
| Model access | An OpenAI-compatible client first, behind an interface; the Anthropic SDK second | Development uses an OpenAI-compatible gateway, and that protocol also covers customers' private endpoints |
| API | FastAPI, Python 3.12, SQLAlchemy Core, Alembic, managed with uv | Matches the engine's language; same conventions as the reference projects |
| Background work | Celery with Redis as broker; Celery beat for schedules | Long jobs, retries, and timed starts |
| Database | PostgreSQL 16 | One store for the frontend's and backend's tables, in separate schemas |
| File storage | S3-compatible (MinIO locally) | Patches, logs and exports are files, not rows |
| Frontend | Next.js, React, TypeScript, Tailwind | Written fresh to the design template; pages only, with no user data of its own |
| Sandbox | Docker containers, no network at test time | Isolation for model-written code |
| Deployment | Docker Compose on one server | Enough for the first customers; simple to operate |
| CI | GitHub Actions | Lint, tests, build and migration check on every pull request |

## 2. System architecture

### 2.1 Overview

```
                 ┌──────────────────────────────┐
   browser ────► │ Frontend (Next.js)           │
                 │  pages only, no user data    │
                 └───────────────┬──────────────┘
                                 │ HTTP on the same origin; session cookie or API token
   API clients ──────────────────┤
                 ┌───────────────▼──────────────┐
                 │ API (FastAPI)                │──► PostgreSQL: users, sessions and
                 │  sign-in,                    │    everything else, one schema
                 │  resources, permissions,     │──► Object storage
                 │  job submission, live events │──► Redis (publish/subscribe)
                 └───────────────┬──────────────┘
                                 │ Celery jobs (Redis)
                 ┌───────────────▼──────────────┐
                 │ Workers + beat               │──► PostgreSQL, object storage
                 │  orchestrate runs,           │──► model providers
                 │  evaluations, schedules      │
                 └───────────────┬──────────────┘
                                 │ imports
                 ┌───────────────▼──────────────┐      ┌──────────────────────┐
                 │ Engine (library)             │─────►│ Sandbox host: Docker │
                 └──────────────────────────────┘      └──────────────────────┘
```

### 2.2 Component responsibilities

| Component | Owns | Does not do |
|---|---|---|
| Frontend | Pages; sign-in, sessions, invitations, single sign-on; user, workspace and membership records; API tokens; forwarding requests to the API | Business logic for repositories, runs, tasks or evaluations |
| API | All product records and rules; permission checks by role; starting background jobs; streaming progress | Sign-in; long-running work; running containers |
| Workers | Orchestrating runs, evaluations and environment checks by calling the engine; writing results; sending notifications; schedules | Serving HTTP |
| Engine | The pipeline: environment, map, propose, implement, validate, package; the solver used by blind solve and evaluations | Anything about users, workspaces, databases or HTTP |
| Sandbox host | Building images and running test containers | Holding credentials or reaching the network during tests |

### 2.3 Communication

| From | To | How |
|---|---|---|
| Browser | Frontend | HTTPS |
| Frontend | API | HTTP on the application's own origin: a proxy sends `/api` to the API. The API identifies the caller by session cookie or API token (section 8.1) |
| API | Workers | Celery jobs through Redis |
| Workers | API clients | Progress events written to the database and published on Redis; the API streams them to the browser as server-sent events |
| Workers | Sandbox host | Docker command line against a Docker daemon address |
| Workers | Model provider | HTTPS, with the workspace's key |

### 2.4 Why the engine is a separate library

- It is the part the hackathon judges score, and it has to run from the command line with nothing else installed.
- It can be tested without a database, a queue or a browser.
- It is the open-source core; the platform is closed.
- Workers call the same functions the command line does, so the two cannot drift apart.

"Separate" means an isolated subpackage, `task_factory/engine/`, with its own tests and no imports from the rest of the package (section 3.4). It shares a repository with the platform.

## 3. Project structure

### 3.1 One repository

Everything lives in one repository, laid out like the `auto-ontology` reference project: one Python package at the root with the engine, API, data layer and workers as subpackages, a `frontend/` folder beside it, and shared files at the root.

```
coding-task-factory/
├── task_factory/
│   ├── engine/          the pipeline: stages, checks, llm, runner, solver, cli     Phase 0
│   ├── server/          API: routers, services, identity                          Phase 1
│   ├── dal/             database schema and session                               Phase 1
│   ├── workers/         background jobs that call the engine                      Phase 1
│   └── utils/           shared helpers with no dependencies on the above
├── frontend/            Next.js application                                       Phase 2
├── alembic/             database migrations                                       Phase 1
├── dev_tools/           fixture repositories, helper scripts
├── docs/
├── .github/workflows/
├── Dockerfile
├── docker-compose.yml
├── Makefile
├── pyproject.toml
├── CLAUDE.md
└── README.md
```

For the hackathon only `task_factory/engine/`, `dev_tools/`, `docs/` and the root files exist.

Differences from the reference layout:

- The engine is isolated inside the package (section 3.4). The reference project lets its subpackages import each other freely.
- No `helm/`, `mcp/`, `skills/`, `vendor/` or third-party notice files. They are added only if Kubernetes deployment, an MCP server or a formal release process is needed.
- `LICENSE` and `SECURITY.md` are added when the repository is made public.

**Open source and closed source.** The engine is intended to be open source and the platform closed. A single repository cannot be half public, so the split is deferred: the repository can be public for the hackathon while it holds only the engine and docs. Before the first platform code is committed, either the repository is made private again and the engine is published from it as a separate package, or the platform is started in a second, private repository that depends on the engine. The isolation rule keeps both options cheap.

### 3.2 Engine layout

Tests sit beside the code they test, as in the reference project.

```
task_factory/engine/
├── cli.py              commands: run, baseline, validate
├── config.py           settings: everything repository-specific is here, never a constant
├── models.py           data passed between stages and written to packages
├── pipeline.py         orchestration: run_factory(), build_task()
├── events.py           progress events and the callback type
├── gitutil.py          clone, diff, apply
├── paths.py            what counts as a test file; safe writes inside a repository
├── report.py           the run report, as JSON and as Markdown
├── llm/
│   ├── base.py         LLMClient interface
│   ├── openai_compatible.py   built first
│   ├── anthropic_client.py    later
│   ├── roles.py               which settings each agent uses
│   └── fake.py         scripted answers, for tests and offline demos
├── runner/
│   ├── base.py         TestRunner interface; JUnit report parsing
│   ├── docker.py       isolated runs
│   └── local.py        current interpreter, for the engine's own tests
├── stages/
│   ├── environment.py  stage 1
│   ├── environment_fixer.py   agent: corrects a failing install or test command
│   ├── repomap.py      stage 2
│   ├── propose.py      stage 3; agent: task designer
│   ├── implement.py    stage 4; agent: task author
│   ├── validate.py     stage 5: builds states, runs tests, calls checks
│   └── package.py      stage 6: the task package
├── checks/             one module per check, each returning a CheckResult; review.py is the task reviewer agent
├── solver.py           agent: produce a change from a requirement alone
└── tests/
```

### 3.3 Platform layout

```
task_factory/server/
├── __main__.py         application factory
├── config.py
├── identity.py         sign-in, sessions and tokens; workspace and role checks
├── routers/            one module per resource
├── services/           rules and orchestration per resource
└── tests/
task_factory/dal/
├── schema.py           single source of truth for the backend's tables
├── session.py          pooled database engine
├── events.py           progress events: store, publish, read back
└── tests/
task_factory/utils/
├── storage.py          object storage
└── crypto.py           credential encryption
task_factory/workers/
├── app.py              Celery application and schedule
├── jobs/               one module per job
└── tests/
alembic/                migrations generated from dal/schema.py
frontend/               Next.js application
```

### 3.4 Dependency rules

| Package | May import | Must not import |
|---|---|---|
| `engine` | `utils`, third-party libraries | `server`, `dal`, `workers` |
| `dal` | `utils` | `engine`, `server`, `workers` |
| `server` | `dal`, `utils` | `engine`, `workers` (it submits jobs by name) |
| `workers` | `engine`, `dal`, `utils` | `server` |
| `utils` | third-party libraries | everything else in `task_factory` |

- The engine's isolation is checked by a test that fails if any module under `task_factory/engine/` imports `task_factory.server`, `.dal` or `.workers`. This is what keeps it runnable from the command line alone and extractable as its own package.
- In the engine, stages depend on the `LLMClient` and `TestRunner` interfaces, never on a concrete client or runner.
- In the server, routers call services; services call the data layer, storage and job submission; routers never query the database directly.
- Only `workers` imports the engine.

## 4. Engine design

### 4.1 Interfaces

```python
class LLMClient(Protocol):
    def generate(self, system: str, prompt: str, schema: type[T]) -> T: ...
    def describe(self) -> dict: ...  # provider, model, settings, token usage


class TestRunner(Protocol):
    def prepare(
        self, checkout: Path, install_cmd: str, python_version: str, tag: str
    ) -> str: ...
    def run_tests(
        self,
        workdir: Path,
        image: str,
        test_cmd: str,
        paths: Sequence[str] = (),
        timeout_s: int = 900,
    ) -> TestRun: ...


EventSink = Callable[[Event], None]  # the platform records these as run events
```

Every model answer is requested as structured output matching a Pydantic model, so nothing is parsed from prose (ENG-09).

**Model settings.** Two sets of settings, read from the environment (a local `.env` in development):

| Settings | Variables | Used by |
|---|---|---|
| Reasoning | `REASONING_ENDPOINT`, `REASONING_MODEL`, `REASONING_API_KEY` | Task author, solver: the work that needs the most capable model |
| Non-reasoning | `NON_REASONING_ENDPOINT`, `NON_REASONING_MODEL`, `NON_REASONING_API_KEY` | Task designer, task reviewer, environment fixer |

A field left unset in either set falls back to the matching `DEFAULT_MODELS_ENDPOINT`, `DEFAULT_MODELS_MODEL` or `DEFAULT_MODELS_API_KEY`, so one default triplet can supply everything. This is the convention the `auto-ontology` reference project uses.

`OPENAI_COMPATIBLE_HOSTS` lists hosts that speak the OpenAI-compatible API; an endpoint on one of them is served by the OpenAI-compatible client. Both sets may name the same endpoint and model. On the platform, the same two roles are filled from the workspace's model provider settings instead of the environment.

**Structured output through an OpenAI-compatible endpoint.** Gateways differ in what they support, so the client does not rely on the endpoint to guarantee the shape:

There are three ways of asking, tried in this order:

| Method | How | When it is the right one |
|---|---|---|
| `json_schema` | A strict JSON-schema response format | Endpoints that enforce the schema while generating |
| `tool` | One function call the model is forced to make | Endpoints without that response format |
| `tool_auto` | The same function, not forced, with an instruction in the prompt to call it | Models that refuse a forced call |

The client moves to the next method, and stays on it, in two cases: the endpoint rejects the request (HTTP 400), or the answer does not fit the schema. An unusable answer is treated as evidence that the method does not work with that model. Whatever comes back is validated against the Pydantic model; after one attempt per method the request raises `LLMError`, which fails that task and not the run.

Measured against the development gateway on 28 November 2026:

- The gateway implements both `json_schema` and `tool` as a forced function call. Its newer models (`claude-sonnet-5-5`, `claude-opus-5-5`) reject a forced call with a 400, so only `tool_auto` works for them. The client reaches it after two rejected requests and stays there.
- Its smallest model accepts all three methods, but with a schema that has several list fields it often stops after the first list or returns the list as malformed text. A one-request check with a small schema passes, so `task-factory models` does not reveal this.
- A field given as text holding a valid JSON list is repaired before validation; malformed text cannot be.

**Schemas for model answers.** Every answer schema inherits from one strict base model that forbids unknown fields, so an invented field is an error and not silently dropped. Before validating, the base strips keys beginning with `$`: some models leak tool-calling metadata into the arguments, which would otherwise fail validation and waste every retry although the real data is fine. The reference project found and fixed this the same way.

**Timeouts and retries.** Each model call has a timeout and a small, fixed number of retries for rate limits, server errors and connection failures, with a pause between attempts. Bad requests and authentication failures are not retried: they affect every call, so the run stops.

### 4.2 Pipeline

| Stage | Input | Output | Fails closed how |
|---|---|---|---|
| 1 Environment | Repository address, optional commit | Pinned commit, image, baseline | Stops the run if the image does not build or no test passes reliably (ENG-06, ENG-07) |
| 2 Map | Checkout | Text summary of sources and tests. Functions and constructors are listed with their parameter names, so the designer can see what already exists | Unparseable files are listed as such |
| 3 Propose | Summary, task count | Kept specifications | Invalid and duplicate proposals are dropped and counted (ENG-10, ENG-11) |
| 4 Implement | One specification, target file contents, an example test | Requirement, edits to existing files, new files, test files (section 4.6) | Structurally unusable answers are rejected before anything runs (ENG-13) |
| 5 Validate | Implementation | Check results, patch | Any hard gate failing rejects the attempt (ENG-18 to ENG-23) |
| 6 Package | Accepted implementation | Task folder with evidence | Written only for accepted tasks |

`build_task()` runs stages 4 to 6 for one specification, with the repair loop. `run_factory()` runs stage 1 to 3 once, then `build_task()` per specification. The platform calls the same two functions, so a worker can build tasks one at a time.

### 4.3 Environment

- **Checkout.** Clone the source, resolve the commit, check it out detached.
- **Install command.** Built from what the repository has: `requirements*.txt` files; an editable install of the project with any extras named `test`, `tests`, `testing`, `dev` or `develop`; dependency groups with those names; pytest itself. Overridable (ENG-03).
- **Image.** `python:<version>-slim` plus git, a compiler and the `less` pager, the repository copied to `/work`, the install command run. `less` is there because a repository's tests may page output through it: click's `test_echo_via_pager` fails 24 times without it. Tag: `task-factory/<name>:<commit>-<hash of the whole Dockerfile>`, which holds the install command and Python version, so a change to the recipe gives a new image rather than reusing an old one. Built once and reused (ENG-04).
- **Baseline.** Run the test command N times in fresh working copies. A test is *reliably passing* if it passed every time, *flaky* if its result differed, *failing* otherwise. Only the first group is used later (ENG-05). A test module that cannot be imported is one failing entry, and the rest of the suite is still measured (section 4.4, ENG-57).

### 4.4 How tests are run

A test run mounts a working copy over `/work` in the image. The project was installed in editable mode at `/work`, so the same image tests the original code and every candidate.

```
docker run --rm --network none \
  -v <working copy>:/work -v <report dir>:/tf-out -w /work \
  <image> sh -c "<test command> -q -p no:cacheprovider \
                 -o junit_family=xunit1 --continue-on-collection-errors \
                 --junitxml=/tf-out/junit.xml [paths]"
```

- The JUnit report gives one outcome per test: passed, failed, error or skipped. The `xunit1` format also records each test's file, which is how new tests are told apart from existing ones.
- A test module that cannot be imported is one entry in the report, an error named after the module, and the rest of the suite still runs (`--continue-on-collection-errors`, ENG-57). Without the flag pytest stops before running anything, and one such module left a repository with no baseline at all: in a measurement of 30 public repositories on 29 November 2026 that was the cause in three (an optional package the tests wanted, a C extension that was not built, a git submodule that was not fetched). Nothing is let through by it. The entry is an error, never a pass; in the baseline it is among the failing, and so ignored; and every check asks whether a test is among those that passed, never whether there were no errors, so tests that vanish because their module no longer imports are tests that did not pass.
- A missing or unreadable report yields no outcomes, and "no test passed" is a failure everywhere it matters.
- A run over the time limit is killed and counts as a failure (ENG-25).
- Resource limits (`--memory`, `--cpus`, `--pids-limit`) come from settings.

### 4.5 Validation

Two working copies are made from the base commit:

| State | Contents | Tests run |
|---|---|---|
| Before | Original code + new tests | New test files only, once |
| After | Original code + reference patch + new tests | Whole suite, N times |

The patch is produced first, by applying the model's edits and new files to a scratch copy (section 4.6) and taking the staged diff. The after state is then built by applying that patch to a fresh copy, so what is validated is exactly what is packaged (ENG-24).

| Check | Rule | Hard |
|---|---|---|
| `patch_applies` | `git apply` succeeds on a fresh checkout; the patch is not empty | Yes |
| `new_tests_pass_with_patch` | At least one new test ran in the after state, and all passed in every run | Yes |
| `new_tests_fail_without_patch` | At least one new test passed after and did not pass before | Yes |
| `existing_tests_still_pass` | Every reliably passing baseline test passed in every after run | Yes |
| `new_tests_stable_across_runs` | Each new test had the same outcome in every after run | Yes |
| `instruction_has_no_solution_code` | Of the solution's body lines (30+ characters, excluding signatures, imports and comments), fewer than three appear word for word in the requirement, and fewer than half when at least two do. The second part stops a two-line solution being quoted whole | Yes |
| `blind_solve` | The solver, given only the requirement and a checkout of the base commit without the new tests, produces a change with which every new test passes and every reliably passing existing test still passes, in one run of the whole suite | No |
| `partial_patch` | With any one hunk of the reference patch left out, at least one new test fails. Hunks that cannot change behaviour (in a Python file: only comments, docstrings or `@overload` stubs) are set aside and listed, not tested. Up to eight hunks are tested | No |
| `review` | The task reviewer agent reports no finding on clarity, realism or implementation-specific tests | No |

A new test file that cannot be imported in the after state counts as one new test that did not pass, whether or not the report records its file: with two new files, the one that imported does not carry the task. A patch that stops an existing test module importing fails `existing_tests_still_pass`: that module's tests are missing from the report, and a missing test did not pass. In the before state, the new files that can be imported are run even when another cannot, so a new test that passes either way is recorded as passing either way (ENG-57).

Each check returns a `CheckResult`: name, passed, hard, a one-sentence detail, and structured data. Evidence is those results, unchanged.

Soft checks:

- **Run only on tasks that have already passed every hard check,** after the decision, and cannot change it. A failure inside a soft check (no answer from the solver, a test run that cannot start) is recorded as that check not passing; it never loses the task.
- **May be switched off,** unlike the six hard checks: settings `blind_solve` and `partial_patch`, or `--no-soft-checks`. A check that was not run is absent from the evidence; it is never shown as passed.
- **A single-hunk patch is not run through partial patch.** Leaving out its only hunk gives the original code, which `new_tests_fail_without_patch` already covers. The result says so.
- **Blind solve not passing has two causes it cannot tell apart:** the requirement leaves out something the tests depend on, or the solver was not capable enough. It is a prompt for a person to look.

`validate_patch` is the one function that builds the two states and applies the six hard checks. A candidate during a run and an existing package being re-validated both go through it.

### 4.6 What the task author returns

The author does not return whole files for code that already exists. Real repositories have large files (click's `core.py` is about 156 KB), and copying thousands of unchanged lines is slow, costly, and invites accidental changes that would get a good task rejected.

```python
class Edit(BaseModel):
    path: str  # an existing, non-test file
    old_text: str  # an exact block currently in the file
    new_text: str  # what replaces it


class Implementation(BaseModel):
    instruction: str  # the requirement
    test_files: list[FileContent]  # new test files only
    edits: list[Edit]  # changes to existing source files
    new_files: list[
        FileContent
    ]  # complete contents of source files that do not exist yet
```

**Field order.** Tests come before the change in the schema, because a model writes fields in order and a weak one tends to stop after the first long list. The two fields after it have defaults, so what is lost shows up as "no source change" and is repaired, not as a malformed answer.

**Applying edits.** Edits are applied in the order given. For each one, `old_text` must occur exactly once in the file as it stands after earlier edits. Matching is exact, including whitespace; there is no fuzzy matching.

**Rejected before anything runs** (ENG-13), with the offending edit named in the feedback to the author:

- `old_text` is not found, or is found more than once.
- `old_text` is empty, or equal to `new_text`.
- An edit targets a file that does not exist, a test file, or a path outside the repository.
- A new file's path already exists.
- There is no edit and no new file, or no test file.

Deleting or renaming a file is not supported in the first version.

**What the author is shown.** A target file up to a size limit (a setting; 60 KB proposed) is shown in full. Above the limit, the author is shown the file's outline plus the complete text of the functions and classes the task designer named for that task, and may edit only within what it was shown. Edits are still matched against the whole file, so the exactly-once rule holds.

The solver (section 4.8) returns the same `edits` and `new_files`, without an instruction or tests.

### 4.7 Repair loop

On a hard-gate failure the next request to the model carries the failed checks' details and the end of the relevant test output. After the configured number of repairs (default 2) the task is rejected with its last failure as the reason (ENG-26). Every attempt, passed or failed, is kept as evidence.

### 4.8 Solver

`solver.solve(llm, checkout, requirement) -> files` produces a change from a requirement and a repository, with no access to the reference patch or new tests. It serves two purposes:

- The blind-solve check (ENG-27).
- Evaluations: each evaluated model is a solver (EVA-01 to EVA-03).

The first version makes two requests and cannot run code. In the first, the model sees the requirement and the repository map and names up to eight files it needs, with the definitions it expects to change (used when a file is too large to show whole). In the second, it sees those files and returns edits and new files in the format of section 4.6. The paths it names are treated as data: only tracked files are shown. It may not add or change tests; an answer that does is unusable. A tool-using agent that can explore and run tests is a later option behind the same interface; see section 13.

### 4.9 Variation

- Specifications carry type, size and area. The proposal request asks for a spread across type and size, and across parts of the codebase.
- Area is worked out from a task's target files, not taken from the designer: the file for one target, the shared folder for several. The designer named the module in some runs and the whole package in others, which made the spread by area meaningless.
- Duplicates are detected by word overlap between specifications (title plus summary, common words removed); the threshold is a setting.
- The run report gives counts per type, size and area, and each task's highest similarity to another.

As built for the platform (slice P3): `propose_tasks` and `select_specs` take the allowed types and sizes. The designer is told them in the prompt, and `select_specs` drops a proposal outside them as invalid, so the limit holds whatever the model does (ENG-53).

### 4.10 Output

Task package layout is in [reference/task-package.md](reference/task-package.md). A run directory holds `tasks/<id>/` per accepted task, `report.json` and `report.md`.

- **Packages are written as tasks are accepted,** not at the end, so an interrupted run keeps what it finished. The report is written last. A run that fails before any task is attempted (stage 1, or no proposals) writes nothing and leaves no run folder.
- **The package writer fails closed.** `stages/package.py` refuses a task unless it is marked accepted and its recorded checks all passed, and it re-normalises every path it writes. It builds the package in a temporary folder and renames it into place.
- **The Markdown report is rendered from the JSON report,** so the two cannot disagree. `report.py` holds both.
- **Unknown figures stay unknown.** Cost is recorded as null because token prices are not configured; token counts a client does not report are shown as not reported.
- **Nothing private is written.** Repository addresses lose any user name and password (`gitutil.strip_credentials`). For a local repository the recorded source is the address it was cloned from, if it has one. Model endpoints are left out of packages and reports; model names are kept.
- The writer is a thin last step with no decisions in it, so a second output format can sit beside it.
- **A package is first a set of files in memory** (`package_files`), and `write_package` writes exactly those. The platform stores the same set in the database, so the package on a task's page and the package the command line writes cannot differ (ENG-55).

### 4.11 Agents

The system has five agents. An agent here is a role played by an AI model: it writes or assesses something. Agents never decide whether a task is accepted; the checks in section 4.5 do that by running tests.

Module paths in this table are relative to `task_factory/engine/`.

| # | Agent | Input | Output | Module | Form | Phase |
|---|---|---|---|---|---|---|
| 1 | Task designer | Repository summary, task count, wanted mix | Task specifications | `stages/propose.py` | Single request | 0 |
| 2 | Task author | One specification, target file contents, an example test; on repair, the failed checks and test output | Requirement, edits, new files, test files | `stages/implement.py` | Single request, repeated by the repair loop | 0 |
| 3 | Solver | A requirement and the repository at the base commit | Changed files | `solver.py` | Single request first; tool-using later | 0 simple, 3 full |
| 4 | Environment fixer | A failed build or baseline: the commands tried and the end of their output | A corrected install command, test command or Python version | `stages/environment_fixer.py` | Tool-using loop | 2 |
| 5 | Task reviewer | An accepted task: requirement, patch, tests | Findings on clarity, realism and whether tests are tied to one implementation | `checks/review.py` | Single request | 2 |

**Two forms.**

- *Single request:* one call that returns a structured answer. Cheap, repeatable, testable with a scripted model. Agents 1, 2 and 5, and the first version of 3.
- *Tool-using loop:* the model is given tools and works in steps until done. Used where the work cannot be done in one step.

**Tools, where an agent has them.** Every tool runs inside the sandbox, with the same limits as a test run.

| Agent | Tools | Stops when |
|---|---|---|
| Environment fixer | Read a file in the repository; list a directory; try an install command (rebuilds the image); run the test command | The baseline has at least one reliably passing test, or the step limit is reached |
| Solver, full form | Read a file; list a directory; search; write a file; run the tests that already exist in the repository | It declares the change complete, or the step or time limit is reached |

The full solver cannot see or run the task's new tests, only the repository's existing ones (EVA-02).

**Rules for all agents.**

- An agent's output is data to be checked, never an instruction to the system. Paths it returns go through the same path rules as any other input (ENG-13).
- Each agent depends only on the `LLMClient` interface, so its model is a setting. The task author and solver use the reasoning settings; the designer, reviewer and environment fixer use the non-reasoning settings (section 4.1).
- The author's model sets the ceiling on quality. A small model there means a lower acceptance rate and more repair attempts; the run report shows both, so the effect is measurable.
- The model, settings and token usage of every agent call are recorded against the run or evaluation.
- The task reviewer is a soft check. Its findings appear in the evidence and in the review queue; they do not reject a task. A model's opinion never overrides the hard gates in either direction.
- The environment fixer proposes commands; the result is still judged by the baseline. Its changes are shown to the user as "detected", editable like any other.

**Deliberately not agents.**

| Work | Why it is plain code |
|---|---|
| Validation (the six core checks) | It is the guarantee: acceptance must not depend on a model's judgement |
| Orchestration | The pipeline is the same six stages every time; a planner would add cost and unpredictability |
| Duplicate detection, packaging, reports, schedules | Deterministic and cheap |

**How this compares with the reference projects.** `zistats_new` runs about ten specialist agents as a workflow with an orchestrator, because its work is open-ended analysis. `auto-ontology` has one tool-using agent inside a graph of fixed checks and repairs. This design follows the second pattern: few agents, many deterministic checks.

**Possible later additions.** A bug injector for bug-fix tasks (a mode of the task author, see section 13). An explainer that answers "why was this task rejected?" from the evidence. A task author that runs its own tests before submitting, if the measured repair rate justifies it.

### 4.12 Command line

| Command | Does |
|---|---|
| `task-factory run <repo> --tasks N` | Whole pipeline; prints where the report and packages are |
| `task-factory baseline <repo>` | Stage 1 only; no model needed |
| `task-factory models` | One small request per model role, to confirm the configured models answer (ENG-42) |
| `task-factory validate <package> [--repo <repo>]` | Re-runs the six hard checks on an existing package. Checks out the recorded commit, measures the baseline again and uses no model. Nothing in the package's evidence file is read. The install command, test command and Python version come from the package unless given. Exit code 0 only if every check passes |

Common options: `--commit`, `--runner docker|local`, `--python`, `--install-cmd`, `--test-cmd`, `--timeout`, `--max-repairs`, `--validation-runs`, `--no-soft-checks`, `--out`, `--json`. Planned: `--model`, `--effort`.

`run` takes `--types` and `--sizes`, each a comma-separated list (for example `--types feature,behaviour_change --sizes medium,large`), to limit what the designer proposes (ENG-53), as a run started in the product can. The designer is told the limits, a proposal outside them is dropped as invalid and named, and the run report records them. Without either, any type or size may be proposed. An unknown name is refused before anything runs.

### 4.13 Bug-fix tasks

**Status: built.** First results are in ROADMAP.md.

A bug-fix task gives the task-taker a repository that contains a defect and a bug report, and asks for the fix. The engine makes one by planting a defect in working code. The fix is then known in advance: it is the original code.

**Three states instead of two.** Every task is validated from a *starting state*. For a feature or behaviour change the starting state is the base commit. For a bug fix it is the base commit with a *setup patch* applied, which plants the defect.

| State | Feature or behaviour change | Bug fix |
|---|---|---|
| Starting | Base commit | Base commit + setup patch (the defect) |
| Before | Starting + new tests | Starting + new tests |
| After | Starting + reference patch + new tests | Starting + reference patch + new tests, which is the original code + new tests |

Validation is the same code for both: `validate_patch` gains an optional setup patch, empty for the other task types.

**What the task author returns.** The same `Implementation` schema, with a different prompt and a different meaning for one field:

| Field | Meaning for a bug fix |
|---|---|
| `instruction` | A bug report: what happens, what should happen, and how to see it. It does not say where the defect is |
| `edits` | The defect: changes to existing source files that break one behaviour |
| `new_files` | Must be empty. A defect lives in existing code |
| `test_files` | Tests that pass on the original code and fail with the defect |

The engine derives both patches. The setup patch is the diff the edits make against the base commit. The reference patch is its exact reverse. Neither is taken from the model as a patch.

**Checks.** The six hard checks apply unchanged in name. One has a stronger rule for bug fixes:

| Check | For a bug fix |
|---|---|
| `patch_applies` | The setup patch applies to the base commit, and the reference patch applies to the starting state |
| `new_tests_fail_without_patch` | At least one new test fails in the starting state (with the defect) |
| `new_tests_pass_with_patch` | Every new test passes with the fix |
| `existing_tests_still_pass` | Every reliably passing existing test passes with the fix **and in the starting state**. The second part is the bug-fix rule |
| `new_tests_stable_across_runs` | Unchanged |
| `instruction_has_no_solution_code` | Unchanged: the bug report must not quote the lines the fix restores |

The starting-state rule means the defect must be one the repository's own tests do not catch. Three reasons:

- It matches the organisers' matrix, in which existing tests pass both before and after.
- A task-taker handed a repository whose tests already fail has a different, easier task: make the red tests green.
- It rules out trivial defects. A syntax error, a broken import or a deleted function fails existing tests and is rejected.

It costs one extra run of the whole suite per bug-fix candidate, in the starting state.

**Repair loop.** Unchanged. A defect that existing tests catch goes back to the author with the names of the tests that caught it.

**Soft checks.** Blind solve gives the solver a checkout of the starting state. Partial patch leaves out hunks of the reference patch from the starting state. Neither needs new rules.

**Proposals.** The designer is asked for a spread across all three types. For a bug fix it names existing behaviour in which a plausible mistake could hide, and the file and definitions that implement it. There is no quota per type; the report shows the spread.

**Package.** A bug-fix package has one more file, `setup/bug.diff`, and `task.toml` records it. Reproducing the task means applying it to the base commit first. Packages for the other types are unchanged. See [reference/task-package.md](reference/task-package.md).

**Limitations.**

- The fix is the upstream code. A model that has memorised the repository, or a task-taker who looks at the project's public history, can find it without understanding the bug. This is true of any task made by breaking working code, including reversing a real commit. Feature and behaviour-change tasks do not have this weakness, since their solutions do not exist anywhere.
- A planted defect is a model's idea of a plausible mistake, not a mistake a person made. Reversing real bug-fix commits (option (b) in section 13) would give real ones and can be added later behind the same three-state validation.
- Well-tested code leaves fewer places to hide a defect, so more candidates will be rejected by the starting-state rule. The acceptance rate for bug fixes is expected to be lower than for features; the report will show it.

## 5. Database design

### 5.1 Layout

One PostgreSQL database, one schema, one set of migrations (Alembic), owned by the backend.

| Group | Tables |
|---|---|
| Identity | `users`, `workspaces`, `memberships`, `sessions`; later `invitations`, `api_tokens`, single sign-on providers |
| Everything else | Section 5.2 |

Changed on 28 November 2026. The earlier design had two schemas, with the frontend owning the identity tables through its own migrations. That followed from reusing a frontend that worked that way; with the frontend written fresh, sign-in moved into the API (section 8.1) and one owner of all data is simpler.

### 5.2 Backend tables

Every table has `id` (UUID), `workspace_id`, `created_at`. Listed are the fields that carry meaning.

| Table | Key fields |
|---|---|
| `repositories` | name, source address, source kind, credential reference, branch or tag, pinned commit, status |
| `environments` | repository, commit, Python version, install command, test command, image tag, status, failed step, log file reference, baseline counts, ignored tests |
| `runs` | repository, environment, settings (JSON), status, started by (user or token), counts, model usage, started and finished times |
| `run_events` | run, sequence number, kind, message, data |
| `tasks` | run, repository, title, type, size, area, status (accepted, rejected), review status (awaiting, approved, rejected), current revision |
| `task_revisions` | task, number, origin (generated, repair, edit, restore), author, requirement, patch file reference, test file references, validation status, files and lines changed |
| `task_attempts` | task revision, attempt number, outcome, failed checks |
| `check_results` | task revision, attempt, name, passed, hard, detail, data |
| `task_sets` | name, description |
| `task_set_tasks` | task set, task: the working list, which the next version is frozen from (slice P7) |
| `task_set_versions` | task set, number, frozen at, frozen by, note, and what changed against the version before (added, removed, changed) |
| `task_set_version_items` | task set version, task, revision, position. Never changed; what it points at cannot be removed |
| `evaluations` | task set version, name, settings (attempts, time limit, how a model works), the models by name, status, started by. A schedule, when schedules exist |
| `evaluation_results` | evaluation, task and revision, model, attempt, outcome, the reason, the tests that did not pass, the existing tests broken, files changed, the model's change as text, seconds, tokens reported. As built in slice P8: cost is not recorded, and the change is stored in the row, not as a file |
| `schedules` | name, kind (evaluation, run, re-check), target (the form's choices), timetable (daily, weekly or monthly, at a time in UTC), enabled, why it was paused, next start, what happened last and what it started, made by. As built in slice P10: a timetable only; starting on a branch change is not built |
| `model_credentials` | provider, model, effort, endpoint address, encrypted key, default flag, last test result, and (slice P11) an optional price for a million tokens in and out |
| `usage_lines` | The ledger of model work (slice P11): workspace, when, run or evaluation, repository and its name as it was, agent, model name, requests, tokens in and out, the price in force, the cost. Written once and never changed |
| `source_credentials` | name, host, kind, encrypted secret |
| `workspace_settings` | Not built as a table. Sandbox limits and export settings were planned for it and, as built in slice P16, are two JSON columns on `workspaces` (`sandbox_limits`, `export_settings`), read only through `utils/sandbox_limits.py` and `utils/export_settings.py`. The spending limit was planned for this table and, as built in slice P11, is two columns on `workspaces` (`spending_limit`, `spending_limit_stops`). Generation defaults were planned for this table and, as built in slice P6c2, are a JSON column on `workspaces` (`generation_defaults`), read only through `utils/generation_defaults.py`; they move here if and when this table is made |
| `exports` | format, task revisions, file reference, requested by |
| `notifications` | user, kind, title, body, link, read at |
| `notification_preferences` | user, event kind, in-app, email |
| `emails` | As built in slice P15: a message to send or sent: its kind, address, subject and plain text; the path its link leads to; the link's secret, encrypted, while it waits; how it stands, the tries, why it failed. Written by `dal/mail.queue`, sent by a worker |
| `password_resets` | the person, a hash of the link's secret, when it ends, when it was used |
| `audit_entries` | As built in slice P14: when; who, by id and by name as it was; the API token or schedule that acted for them; the action and its kind; what it was done to, by type, id and name as it was; a few facts from a fixed list for each action. Written only by `dal/audit.record`, in the transaction that makes the change |

### 5.3 Rules enforced by the schema

- `task_revisions` and `task_set_version_items` are never updated after insert. An edit inserts a revision; a frozen version's items are fixed (SET-02, TSK-04).
- `evaluations` reference a task set *version*, so a comparison can check that two evaluations used the same one (EVA-07).
- `audit_entries` has no update or delete path in the application, and triggers on the table refuse an update, a delete or a truncate from anywhere (SEC-09). As built, this is done with triggers and not with a separate database role: the product has one role. Retention (`AUDIT_RETENTION_DAYS`) is the one deletion, through `dal/audit.delete_expired`, which says so to the database for its own transaction.
- `run_events` has a unique (run, sequence number), so a client can resume a stream from the last number it saw.

### 5.4 Indexes

- Every table: `(workspace_id, created_at)`.
- `tasks`: `(workspace_id, review_status)`, `(run_id)`.
- `check_results`: `(task_revision_id, attempt)`.
- `evaluation_results`: `(evaluation_id, model)`.
- `notifications`: `(user_id, read_at)`.
- Full-text index over task titles and requirements, for search (SRC-01).

### 5.5 Files in object storage

**As built through slice P4: there is no object storage yet.** An accepted task's package is stored in the database with the task (P3), and a download is built from it in memory when asked for and not kept (P4). The layout below is for what cannot be handled that way: a full run log, a dataset too large for one request, anything that must be kept after it is made. The slice that first needs one of those adds the storage.

`<workspace>/<kind>/<id>/<name>`, for example `ws_123/patches/<revision>/patch.diff`. Kinds: `patches`, `tests`, `logs`, `exports`, `evaluation-patches`. The database stores the path; the browser gets files through the API, never by a direct storage address.

## 6. API design

### 6.1 Conventions

- Base path `/api/v1`. JSON in and out.
- Every route is under a workspace: `/api/v1/workspaces/{workspace_id}/...`. The workspace in the path must match the one in the verified identity.
- Lists are paged with `limit` and `cursor`.
- Starting long work returns `202 Accepted` with the new record; progress comes from the events stream.
- Errors: `{"error": {"code": "...", "message": "...", "reference": "req_..."}}`. An item in another workspace returns the same `404` as one that does not exist (ACC-08).

### 6.2 Resources

| Resource | Routes |
|---|---|
| Repositories | `GET, POST /repositories` · `GET, PATCH, DELETE /repositories/{id}` · `POST /repositories/{id}/check` |
| Environments | `GET /repositories/{id}/environment` · `GET /environments/{id}/log` |
| Runs | `GET, POST /runs` · `GET /runs/{id}` · `POST /runs/{id}/stop` · `GET /runs/{id}/events` (stream) |
| Tasks | `GET /tasks` · `GET /tasks/{id}` · `POST /tasks/{id}/approve` · `POST /tasks/{id}/reject` · `POST /tasks/{id}/revisions` (edit) · `GET /tasks/{id}/revisions` · `POST /tasks/{id}/revisions/{n}/restore` · `GET /tasks/review-queue` |
| Task sets | `GET, POST /task-sets` · `GET, PATCH, DELETE /task-sets/{id}` · `POST /task-sets/{id}/tasks` · `DELETE /task-sets/{id}/tasks/{task_id}` · `POST /task-sets/{id}/versions` (freeze) · `GET /task-sets/{id}/versions/{number}` · `GET .../download` |
| Evaluations | `GET, POST /evaluations` (`?version_of=` narrows to one version's) · `GET /evaluations/{id}` · `GET /evaluations/{id}/results/{result_id}` · `POST /evaluations/{id}/stop` · `GET /evaluations/compare?a=&b=` · `GET /evaluations/compare/download?a=&b=` |
| Schedules | `GET, POST /schedules` · `GET, PATCH, DELETE /schedules/{id}` · `POST /schedules/{id}/run` |
| Export | `GET /task-sets/{id}/versions/{n}/download?format=swe-bench` · `GET /tasks/{id}/package?format=swe-bench`: tasks as records in the shape SWE-bench uses (slice P12), built by `utils/swe_bench.py` from the stored packages |
| Exports | `POST /exports` · `GET /exports/{id}` · `GET /exports/{id}/download` |
| Search | `GET /search?q=` |
| Home | `GET /home` |
| Notifications | `GET /notifications` · `POST /notifications/read` · `GET, PUT /notifications/preferences` |
| Settings | `GET, PUT /settings/generation-defaults` · `.../sandbox` · `.../export` · `.../spending` |
| Model providers | `GET, POST /model-credentials` · `PATCH, DELETE /model-credentials/{id}` · `POST /model-credentials/{id}/test` |
| Source credentials | `GET, POST /source-credentials` · `PATCH, DELETE /source-credentials/{id}` |
| Usage | `GET /usage?month=` · `GET, PUT /spending-limit` |
| Audit | `GET /audit?user_id=&tokens=&kind=&since=&until=&before=` · `GET /audit/download` |
| Mail | `POST /auth/password-reset` · `POST /auth/password-reset/confirm` · `GET /mail` |

Users, memberships, invitations, sessions and API tokens are served by this API (`server/routers/auth.py`, `members.py`, `account.py`, `tokens.py`). An earlier version of this document gave them to the frontend; sign-in moved into the API in slice P1 (section 8.1), and the rest followed it.

### 6.3 Example: start a run

Request:

```
POST /api/v1/workspaces/ws_123/runs
{
  "repository_id": "repo_abc",
  "task_count": 12,
  "types": ["feature", "behaviour_change"],
  "sizes": ["small", "medium", "large"],
  "model_credential_id": "mc_1",
  "max_repairs": 2,
  "validation_runs": 2,
  "blind_solve": true
}
```

Response, `202 Accepted`:

```
{
  "id": "run_20261128_101502",
  "status": "queued",
  "repository_id": "repo_abc",
  "commit": "4f2a9c1...",
  "counts": {"proposed": 0, "accepted": 0, "rejected": 0},
  "events_url": "/api/v1/workspaces/ws_123/runs/run_20261128_101502/events"
}
```

### 6.4 Live progress

**As built in slice P3: polling, not a pushed stream.** `GET /runs/{id}/events?after=N` returns the stored events numbered above N, and the run page asks every two seconds while the run is in progress. A step in a run takes tens of seconds to minutes, so this shows the same thing as a stream with far less machinery. Events are stored and numbered exactly as a stream would need, so the design below can replace the polling later without changing the data.

The original design: `GET /runs/{id}/events` is a server-sent events stream. Each event has a sequence number, a kind (`stage_started`, `proposals_selected`, `attempt_finished`, `task_accepted`, `task_rejected`, `run_finished`, and so on), and data. A client reconnecting sends the last sequence number it saw and receives everything after it from the `run_events` table, then live events from Redis.

## 7. Background work

### 7.1 Jobs

| Job | Does |
|---|---|
| `check_environment(environment_id)` | Engine stage 1 for one check record; stores the commands, the baseline and the end of the log. Built in slice P2 |
| `start_run(run_id)` | Stages 2 and 3; inserts tasks to build; queues one `build_task` per specification |
| `build_task(run_id, spec)` | Engine `build_task()`; stores revisions, attempts, checks, files |
| `finish_run(run_id)` | Totals, report, notifications |
| `validate_revision(task_revision_id)` | Re-validates a human edit |
| `run_evaluation(evaluation_id)` | As built in slice P8: one job for the whole evaluation. Each model attempts each task in turn (`engine/evaluate.attempt_task`); each result is stored as it is decided, and a second start carries on from them. An earlier plan had one job per task and model; with one worker at a time that gains nothing |
| `run_due_schedules()` | Every minute, from beat: starts whatever is due, one schedule at a time, through `dal/schedules.py` and the same starting rules a person's request goes through (`dal/starting.py`) |
| `recover_stale_jobs()` | Every minute: re-queues work whose worker stopped reporting, and work that was queued but never picked up. Built for environment checks in slice P2 |
| `send_notifications()` | In-app rows and emails |

**As built in slice P3: one job per run.** `generate_run(run_id)` does what `start_run`, `build_task` and `finish_run` are listed as doing above, one task after another. Building several tasks of a run at once is deferred: each needs its own working copy and containers, and the engine has been verified one task at a time. Each task is its own record with its own status, so splitting the job later changes the job and not the data.

- After proposing, every kept proposal is stored as a `pending` task. Each task is written when it is decided, with its package if accepted.
- A run sent again after its worker died finds the proposals stored, does not ask the designer again, and builds only the tasks still undecided. Usage recorded by the earlier start is added to, not replaced.
- A stop is a status (`stopping`) that the job reads between tasks and between attempts. A run being stopped when its worker died is ended by the scheduler.
- **A job clears its own work folder before it starts.** A killed worker runs no clean-up, so the folder of an earlier start can still be there; a clone into it is refused. Found by killing a worker during a real run (REL-06).
- The queue's redelivery time is set above the longest run. With late acknowledgement the Redis broker would otherwise hand a run to a second worker after an hour.

**As built in slice P5b: `validate_edit(edit_id)`** is the `validate_revision` job listed above. It restores the environment the task's run used and calls the engine's `validate_patch` on the edited requirement, patch and tests. An edit that passes becomes the task's next revision; one that fails is kept as an edit, with the checks that failed. No model is used.

### 7.2 Running a job exactly once

Every later write by that worker is conditional on the work still being its own, so a worker that lost its work to recovery cannot overwrite the result of the worker that has it now. A worker claims a unit of work with one conditional update (`UPDATE ... SET status = 'running', worker = ? WHERE id = ? AND status = 'queued'`). If no row changes, another worker has it. A running job updates a heartbeat time; `recover_stale_jobs` returns work with an old heartbeat to `queued`, up to a retry limit, then marks it failed (REL-01, REL-02).

### 7.3 Concurrency

- `build_task` and `solve_task` run in a dedicated queue whose worker count is the limit on containers at once.
- A per-workspace counter in Redis caps how many of that workspace's jobs run at once (SCL-02).
- One task failing never fails its run (REL-03): the job records the failure and the run continues.

### 7.4 Schedules

As built in slice P10, a schedule stores a timetable: every day, every week on a day, or the first day of every month, at a time in UTC. `run_due_schedules` starts its work when the schedule is enabled, it is due, its maker can still start work in the workspace (SCH-05), and the work it started last time has finished (SCH-04). Otherwise it records why on the schedule: skipped, or refused in the words a person would have been shown. Its next time is moved forward before anything is started, so a due time starts at most once.

As built in slice P13, a schedule can instead watch a repository's branch. Every fifteen minutes a worker asks the host for the branch's newest commit, without cloning and by the rules a clone is held to (`utils/git_address.remote_commit`, `workers/branches.py`), and compares it with the commit the schedule saw last. The first look only records. A change starts a check of the repository at the new commit; a schedule that generates then starts its run when that check is ready (`dal/schedules.start_waiting`), and not at all if it fails. The commit seen is moved, under a lock on the schedule, in the transaction that starts the work, so a change starts at most once. Skipping at the spending limit (SCH-03) was built in slice P11.

### 7.5 Spending

As built in slice P11. Cost is worked out, never measured: the tokens a model reports, times a price somebody states (`utils/pricing.py`). A saved model has two optional prices, for a million tokens in and out; the server's own models are priced in its settings; the server has one currency. A model with no price has no cost, which is stored and shown as unknown, never as nought.

Every piece of model work writes a line to one ledger, `usage_lines`, through `dal/usage.record`, in the transaction that stores the work it describes: an evaluation attempt's with its result, a run's each time the run's usage is stored. A line holds the tokens, the price in force and the cost, and is never changed. It outlives the run, the evaluation and the repository it names.

A workspace has an optional monthly limit, for the calendar month in UTC, and a choice of whether reaching it stops new work. `dal/starting.py` asks `dal/usage.refusal` before it starts a run or an evaluation, so a person, a token and a schedule are refused by the same rule. It fails closed: while a limit that stops work is set, work that would use a model with no price is refused too. Work already going is never stopped. A schedule refused because the limit was reached is skipped, and its maker told once a month (SCH-03). Owners are told when the month's spend passes 80% of the limit and when it reaches it.

## 8. Security

### 8.1 Identity

Sign-in lives in the API. The API owns users, sessions and tokens, and the frontend holds no user data of its own. Changed on 28 November 2026 from a design in which the frontend signed users in and passed a signed identity to the API.

**How a request is identified**

| Caller | Presents | The API |
|---|---|---|
| Browser | A session cookie | Hashes the token, finds the session, checks it has not expired or been ended |
| Program or command line | `Authorization: Bearer <API token>` (slice P6f) | Hashes the token, finds it, and gives the lower of its level and its owner's present role. Accepted only by the workspace check (`server/deps.py`), so only on its own workspace's routes; refused everywhere else before any route runs. See `docs/reference/api-tokens.md` |

Every route under `/api/v1/workspaces/{workspace_id}/` then checks that the caller belongs to that workspace and has the role the action needs. A workspace the caller does not belong to returns the same `404` as one that does not exist.

**Sessions**

- The token is 32 random bytes, sent in a cookie that is `HttpOnly`, `Secure` and `SameSite=Lax`. Only its SHA-256 hash is stored.
- A session ends after 14 days without use, after 30 days in total, or at sign-out. Ending it deletes the row, so it stops working at once.
- Sessions are records, not self-contained signed tokens, so that they can be listed and ended individually (the account page) and all ended when a password changes.

**Passwords**

- Hashed with Argon2id, with the library's recommended parameters; the parameters are stored in the hash, so they can be raised later and old hashes upgraded at next sign-in.
- At least 12 characters. No composition rules.
- A wrong password and an unknown email return the same error, and an unknown email still costs one hash, so the two cannot be told apart by timing.
- Five failed attempts for one email from one address within 15 minutes refuse further attempts for the rest of that period. Counted in Redis.

**Cross-site requests**

- The browser only ever talks to the application's own origin: a proxy sends `/api` to the API and everything else to the frontend.
- A request that changes anything is refused unless its `Origin` header is the application's own. With `SameSite=Lax` this stops another site acting as a signed-in user.

**Never logged:** passwords, session tokens, cookies, API tokens.

### 8.2 Permissions

| Action | Owner | Editor | Viewer |
|---|---|---|---|
| Read repositories, runs, tasks, evidence, evaluations | Yes | Yes | Yes |
| Add or change repositories; start and stop runs | Yes | Yes | No |
| Approve, reject, edit tasks | Yes | Yes | No |
| Manage task sets, evaluations, schedules | Yes | Yes | No |
| Export | Yes | Yes | By setting |
| Settings, model and source credentials, spending limit | Yes | No | No |
| Members, invitations, single sign-on, workspace tokens | Yes | No | No |
| Read the audit log | Yes | No | No |

"By setting" is the workspace's export settings (slice P16): with "Viewers may download" on, a viewer and an API token with read access may download what they can already read. The same settings decide what a download leaves out (the reference patch, the validation evidence, the models and settings), and whether an accepted task that nobody has reviewed may be downloaded; one rejected in review never may.

An API token has a subset of its creator's permissions.

### 8.3 Credentials

- Model keys and source secrets are encrypted with a key held in the environment, not the database (`utils/crypto.py`). Each record stores the ciphertext and a key version, so the key can be rotated.
- They are decrypted only inside a worker, at the moment of use, and never returned by any API route (STG-11).
- A source secret is used on the worker to clone. It is never in the address, so the working copy's remote holds no secret, and nothing mounted into a container does.

As built for source credentials (slice P2b):

- **Encryption** is AES-256-GCM. `ENCRYPTION_KEYS` holds numbered keys (`1:<key>,2:<key>`); the highest number encrypts, any listed key decrypts. Each ciphertext is tied to its record and workspace, so one copied into another row does not decrypt.
- **Changing the key:** add a key with a higher number, restart, run `task-factory-admin reencrypt-credentials`, remove the old key. The command changes nothing if any credential cannot be read.
- **No key, no saving.** The API refuses to save a credential when `ENCRYPTION_KEYS` is empty. A malformed value stops the API and the worker at start-up.
- **One host per credential.** It can be chosen only for an address on that host. The worker checks again before decrypting, and the clone refuses a mismatch a third time.
- **How Git gets it:** a credential helper, set through the Git process's environment, that reads the user name and token from two environment variables of that process. Git asks it only when the host asks for credentials. Nothing is written to a file and nothing appears in the command line.
- **Output:** the secret is replaced with `[removed]` in Git's output, in the stored failure, and in the worker's log, including the traceback of an unexpected failure.

As built for model keys (slice P6c):

- **The same encryption and the same rules** as a source credential, with its own binding (`crypto.model_context`), so a model key and a repository token cannot be read as each other. `reencrypt-credentials` moves both.
- **The endpoint is untrusted input** (`utils/model_endpoint.py`, SEC-18): https, the standard port, no credentials, a host that resolves only to public addresses. `MODEL_ENDPOINT_ALLOWED_HOSTS` lists hosts inside the operator's network that are allowed all the same. The API checks when a model is saved or changed; the worker checks again each time, before decrypting.
- **One endpoint per key.** Changing a model's endpoint needs the key again.
- **Only the worker contacts a model** (`workers/models.py`). A test is a job: one small request with nothing of any repository in it, its result recorded only for the request that asked for it.
- **A run builds its clients from the models it chose** before it does anything else. A model that is gone, unreadable or no longer allowed fails the run in its first stage; there is no fall back to another model.
- **Output:** a model key is replaced with `[removed]` in a failed test's reason, in a run's stored failure, and in the worker's log.

### 8.4 Sandbox

| Threat | Control |
|---|---|
| Model-written code contacts the network | `--network none` on every test run |
| It reads secrets | No credentials in the image, the mounts, or the environment |
| It exhausts the host | Memory, CPU, process-count and time limits; a cap on containers at once |
| It escapes the container to the host | In production, containers run on a separate sandbox host with nothing else on it; workers reach its Docker daemon over an authenticated connection |
| It tampers with results | Outcomes are read from the JUnit report in a directory only the test run writes to; the working copy is discarded after each run |
| A malicious repository attacks at build time | Image builds run on the sandbox host too; builds may reach package indexes but hold no credentials |

As built in slice P16, the time limit, memory and processor cores of a test run are a workspace's own, within ceilings set by whoever runs the server (`SANDBOX_MAX_MINUTES`, `SANDBOX_MAX_MEMORY_GB`, `SANDBOX_MAX_CPUS`), and a workspace chooses which Python versions a repository may be built on. `workers/sandbox.limited` puts them on a job: the engine's settings carry the time limit, and the job gets its own container runner with the memory and cores. Limits that cannot be read, or a Python version that is not allowed, give the job a runner that refuses every build and test run. A run and an evaluation record the limits they were started under and use those. A cap on containers at once is not a workspace setting: it is how many jobs the server's workers run.

Development on one machine uses the local Docker daemon. That is not an acceptable production setup, because a worker with access to the Docker socket has root on its host.

As built in slice P17, production is held to the row above by code, not by advice. `DEPLOYMENT=production` makes the worker refuse to start unless its Docker daemon is a `tcp://` address with `DOCKER_TLS_VERIFY=1`, a certificate folder, and `SANDBOX_FILES=copy` (`utils/deployment.py`). In that way the runner mounts nothing: it creates the container, copies the working copy in with `docker cp`, runs it, and copies the report out (`engine/runner/docker.py`), so the daemon can be a machine that shares no disk with the worker and holds no secret. A report that is a link, or is missing, is no report. Everything the runner makes carries a label, and the worker clears labelled images and leftover containers from the sandbox every hour (`workers/deployment.py`). What an escape from a test container reaches is then the sandbox host: the working copies and images there, and nothing of the database, the keys or sessions.

### 8.5 What goes to a model provider

Sent: the repository summary, the contents of files a task targets, an example test file, test output on a repair attempt. Not sent: credentials, other workspaces' data, files not selected for a task. The provider and endpoint are the workspace's choice (SEC-08), and each run records which files were sent.

### 8.6 Checklist

- Every backend query filters by `workspace_id`; a test per route proves another workspace gets `404`.
- Rate limits on sign-in and token routes.
- Uploaded archives are size-limited and unpacked with path checks.
- Paths returned by a model are normalised and refused if absolute, containing `..`, or inside `.git` (ENG-13).
- Dependency audit in CI.

## 9. Frontend design

- **Base:** Next.js with the App Router, TypeScript and Tailwind, written fresh to the design template. It follows the reference application's layout and look and uses none of its code. It holds no user data: sign-in is the API's (section 8.1).
- **Pages:** the 37 screens in the design template, grouped as in the product plan, section 5.
- **Data:** server state through a query library with caching; one request wrapper for the API; types generated from the API's OpenAPI description.
- **Live updates:** an events stream per open run or evaluation; other pages refetch on focus.
- **Permissions:** the user's role comes with the session; controls a role cannot use are not rendered, and the API enforces the same rule regardless.
- **Accessibility:** real buttons, links and labelled inputs; keyboard reachable; contrast at least 4.5:1; status shown with text or an icon as well as colour (USA-01 to USA-03).

## 10. Infrastructure and deployment

### 10.1 Services

| Service | Image | Notes |
|---|---|---|
| `frontend` | Next.js | Behind a TLS-terminating proxy, which sends `/api` to the API and everything else here |
| `api` | FastAPI | Reached only through the proxy; runs migrations on start |
| `worker` | Same image as `api` | Queues: default, engine. Has a health check that pings it through the queue. Needs a Docker daemon: locally this machine's socket, in production `DOCKER_HOST` pointing at the sandbox host |
| `beat` | Same image | Exactly one instance |
| `postgres` | PostgreSQL 16 | Volume-backed; daily backup |
| `redis` | Redis 7 | Broker, publish/subscribe, counters |
| `minio` | MinIO | Volume-backed; any S3-compatible service in its place |
| Sandbox host | Docker daemon | Separate machine in production |

### 10.2 Configuration

| Variable | Used by | Purpose |
|---|---|---|
| `DATABASE_URL` | api, worker | PostgreSQL |
| `REDIS_URL` | api, worker, beat | Broker and events |
| `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | api, worker | Object storage |
| `ENCRYPTION_KEYS` | api, worker | Credential encryption: one or more numbered keys |
| `APP_ORIGIN` | api | The application's own origin, for the cross-site request check and cookie settings |
| `DOCKER_HOST` | worker | Sandbox host's Docker daemon |
| `SANDBOX_WORK_DIR` | worker | Where working copies are put. Test containers mount them by path, so it must be at the same absolute path inside the worker and on the Docker host |
| `SANDBOX_MAX_CONTAINERS` | worker | Concurrency cap. Planned; not built. As built, the cap is the number of jobs the worker runs at once (`--concurrency` in `docker-compose.yml`, 1) |
| `SANDBOX_MAX_MINUTES`, `SANDBOX_MAX_MEMORY_GB`, `SANDBOX_MAX_CPUS` | api, worker | The most a workspace may set in Sandbox limits. Unset, the highest of each range. One that cannot be read stops both at start-up |
| `EMAIL_*` | worker, frontend | Invitations and notifications |
| `DEPLOYMENT` | api, worker | `development` (default) or `production`. In production both refuse to start on an unsafe setting |
| `SANDBOX_FILES` | worker | `mount` (default) or `copy`: how a test container is given its working copy. Production requires `copy` |
| `DOCKER_TLS_VERIFY`, `DOCKER_CERT_PATH` | worker | The Docker client's own settings: verify the sandbox's certificate, and where the worker's is |
| `SANDBOX_IMAGE_DAYS` | worker | How long a built test image is kept on the sandbox (default 14) |
| `BACKUP_DIR` | api | Where the backups are, read-only, for `check-deployment` |

The engine alone needs the model settings in section 4.1 (`OPENAI_COMPATIBLE_HOSTS`, `REASONING_*`, `NON_REASONING_*`) and, optionally, `TASK_FACTORY_OUT` and `TASK_FACTORY_PYTHON`. `.env.example` lists them with placeholders.

### 10.3 Environments

| Environment | Purpose |
|---|---|
| Local | `docker compose up` starts everything (`docker-compose.yml`); local Docker daemon as sandbox |
| Tests | A throwaway PostgreSQL and Redis with their data in memory (`docker-compose.test.yml`), on their own ports. Never the development database |
| Production | One server for the application plus one sandbox host: `docker-compose.prod.yml`, `deploy/`, and `docs/DEPLOYMENT.md` (slice P17). Only the proxy (Caddy) is published; it ends HTTPS and replaces `X-Forwarded-For`. The database is dumped daily by a `backup` service |

### 10.4 Continuous integration

On every pull request: lint and format check; engine tests (scripted model, local runner); backend tests; a check that the database schema and migrations agree; frontend lint, type check and build. A further job builds the images, starts every service with Docker Compose and uses the product once: it is the only job that runs the code as deployed, without development dependencies. A container-backed engine test runs where Docker is available.

## 11. Observability

- **Logs:** structured, one line per event, with a request reference that is also shown to the user on an error page (REL-05).
- **Per run and evaluation:** duration per stage, model calls, tokens, cost, containers run, stored with the record and shown in usage.
- **Health:** an endpoint per service; queue length and oldest waiting job.
- **Model calls:** prompt size, response size, duration and stop reason recorded; prompt contents are not logged by default because they contain customer source.

## 12. Testing

| Level | What | How |
|---|---|---|
| Engine units | Each check; install-command detection; JUnit parsing; path rules; duplicate detection | Plain tests |
| Engine end to end | Accepts a valid task; rejects one whose tests pass without the patch; rejects one that breaks an existing test; repairs after a failure | A small fixture repository created in a temporary directory, a scripted model, the local runner |
| Engine with containers | The same end-to-end cases through Docker | Switched on by an environment variable |
| Backend | Each route: happy path, no session, wrong role, other workspace | A real PostgreSQL built by running the migrations; each test in a transaction that is rolled back; storage and job queue replaced with fakes |
| Schema | The migrations produce exactly the schema the models describe | Compared after migrating the test database |
| Layering | Which package may import which; the engine installs and passes its tests without the platform | A test that scans imports; a CI job without the platform dependencies |
| Jobs | Claiming, heartbeat, recovery, schedule rules | Fake clock |
| Frontend | Lint, type check, build; components and the request hook | Vitest with Testing Library. API types generated from the API's description, checked for staleness in CI |

Every hard gate has a pair of tests: a valid task passes it, and a task broken in exactly that way fails it.

## 13. Open design questions

| Question | Options | Recommendation |
|---|---|---|
| How does an evaluated model work on a task? | (a) One request returning files. (b) An agent with tools to read, edit and run tests in a sandbox | Start with (a): cheap, deterministic to run, and the same code as blind solve. Add (b) behind the same solver interface, because it is closer to how coding assistants are really used; report which mode an evaluation used |
| What happens when a proposal already exists in the code? | Today the author may narrow it to something that does not exist, and the package keeps the designer's title and summary, which no longer describe it. The same mismatch occurs for bug fixes: the designer names the behaviour, the author chooses the defect, and on click one package's title described a different bug from the one planted. (a) Let the author return the title and summary of what it wrote. (b) Let the author decline, and reject the task with that reason. (c) Leave it to the task reviewer | Undecided. (b) is the most honest, but a model's answer would then end a task, which needs squaring with the rule that only checks decide; (a) adds fields to a schema weak models already struggle with |
| How can a small model be used as the task author? | (a) Do not: require a capable model for that role. (b) Replace the structured answer with a delimited text format (search-and-replace blocks and file blocks) parsed by plain code that fails closed. (c) Split the answer into several small requests | (a) now. (b) is how coding tools get edits out of weak models and avoids escaping code inside JSON, which is where the small model's answers broke; it would change the rule that answers are never parsed from text, so it needs agreeing first |
| How much of a large file is the task author shown? | (a) Always the whole file. (b) The whole file up to a size limit; above it, an outline plus the definitions the designer named | (b), with a 60 KB limit to start. The limit is a setting and needs tuning against real runs; a small model handles long inputs worse than a large one |
| Should the task author run its own tests before submitting? | (a) No: single request plus the repair loop. (b) Yes: a tool-using author that iterates in the sandbox | (a) until the repair rate is measured. (b) costs more per task and is only worth it if most tasks need repairs |
| How is a defect introduced for bug-fix tasks? | (a) The model writes a subtle regression into existing code plus a test that catches it; the reference patch is the reverse. (b) Reverse a real commit from the repository's history | (a), designed in section 4.13. (b) later, for defects people really made, behind the same validation |
| May a behaviour-change task alter existing tests? | (a) No: existing tests must still pass. (b) Yes: the task may name existing tests it changes, and they are excluded from the "still pass" check | (a) for the first release. (b) widens what tasks are possible but needs a human to confirm the changed tests are legitimate |
| How is the sandbox host reached in production? | (a) Docker over SSH. (b) Docker over TLS. (c) A small job service on the sandbox host | (a): least to build and nothing extra to secure |
| How are repository changes detected for schedules? | (a) Poll the branch. (b) Webhooks from the hosting service | (a): works for any Git server; (b) later for speed |
| Second output format for the hackathon | Unknown until the organisers publish their template | Keep packaging as the last, thin step so a second writer can be added |

## 14. Change log

| Version | Date | Change |
|---|---|---|
| 0.1 | 28 November 2026 | First draft |
