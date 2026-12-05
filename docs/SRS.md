# Software Requirements Specification

**Product:** Task Factory (working name)
**Version:** 0.1, draft for review
**Date:** 28 November 2026

## 1. Introduction

### 1.1 Purpose

This document states what the software must do, as numbered requirements that can each be built and tested. It turns the business requirements in the BRD into system behaviour.

### 1.2 Scope

The product has two parts:

- **The engine:** a library and command-line tool that takes a repository and produces validated software tasks. It is Phase 0 and the hackathon prototype.
- **The platform:** a web application, API and background workers that let teams run the engine on their repositories, review tasks, and evaluate AI models against them. Phases 1 to 4.

### 1.3 Audience

The product owner, anyone building or testing the product, and reviewers checking that a delivered phase meets what was agreed.

### 1.4 Definitions

Terms are defined in the BRD glossary. In addition:

| Term | Meaning |
|---|---|
| Before state | The repository at the base commit with a task's new tests added and no solution |
| After state | The repository at the base commit with the reference patch applied and the new tests added |
| Reliably passing test | A repository test that passed in every baseline run |
| Hard gate | A check whose failure rejects a task |
| Soft check | A check whose result is recorded and shown but does not reject a task |
| Owner, editor, viewer | Workspace roles, in decreasing order of permission |

### 1.5 References

- Business Requirements Document
- [Engine design](DESIGN.md)
- [Task package layout](reference/task-package.md)

### 1.6 Conventions

- Requirement identifiers are `AREA-number`, for example `ENG-12`. Identifiers are never reused.
- **Priority:** M (must), S (should), C (could).
- **Phase:** the phase from the product plan in which the requirement is delivered (0 to 4).
- **BR:** the business requirement it serves.
- "The system" means the platform; "the engine" means the engine alone.

## 2. Overall description

### 2.1 Product perspective

The engine is self-contained: it reads a repository, calls a model provider, runs containers, and writes files. The platform wraps it: a frontend handles pages and sign-in, an API stores records, workers run the engine in the background. Architecture is in the product plan, section 3.

### 2.2 Product functions

1. Check that a repository can be installed and tested in isolation.
2. Generate tasks and validate each one by running code.
3. Review, edit, approve and export tasks.
4. Group approved tasks into versioned sets.
5. Evaluate models against a set, compare evaluations, and repeat on a schedule.
6. Administer access, model providers, source access, limits and audit.

### 2.3 User classes

| Class | Permissions |
|---|---|
| Owner | Everything in a workspace, including settings, members, keys and limits |
| Editor | Connect repositories, start runs and evaluations, review and edit tasks, manage task sets and schedules, export |
| Viewer | Read repositories, runs, tasks, evidence and evaluation results |
| API token | The permissions it was created with, never more than its creator's |
| Platform operator | Operates the hosted service; no access to workspace content through the product |

### 2.4 Operating environment

- **Engine:** Python 3.12 or later, Docker, on Linux or macOS.
- **Platform:** Docker Compose on a single Linux server; PostgreSQL 16, Redis, S3-compatible object storage.
- **Browser:** current versions of Chrome, Edge, Firefox and Safari, down to phone width.
- **Target repositories:** Python projects whose tests run with pytest.

### 2.5 Constraints

- The six core checks are fixed and cannot be disabled.
- Code under test never has network access or credentials.
- The engine has no dependency on the platform.
- Sign-in and user records belong to the frontend layer; the API trusts a verified identity passed to it.

### 2.6 Assumptions and dependencies

As listed in the BRD, sections 14 and 15.

## 3. Functional requirements

### 3.1 Engine: environment (stage 1)

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| ENG-01 | The engine accepts a repository as a local path or a Git address, and an optional branch, tag or commit; it resolves and records the exact commit | M | 0 | BR-02 |
| ENG-02 | The engine detects an install command from the repository's packaging files, including test extras and dependency groups | M | 0 | BR-02 |
| ENG-03 | The install command, test command and Python version can each be overridden by configuration | M | 0 | BR-02 |
| ENG-04 | The engine builds a container image holding the repository's dependencies and reuses it for every test run of that commit and install command | M | 0 | BR-06 |
| ENG-05 | The engine runs the repository's own tests a configurable number of times (default 2) and records each test as reliably passing, already failing, or flaky | M | 0 | BR-03 |
| ENG-06 | If no test passes reliably, the engine stops and reports the install command, test command and end of the test output | M | 0 | BR-04 |
| ENG-07 | If the image cannot be built, the engine stops and reports the failing command and end of the build output | M | 0 | BR-04 |

### 3.2 Engine: generation (stages 2 to 4)

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| ENG-08 | The engine builds a summary of the repository: source files with their functions and classes, and existing test files | M | 0 | BR-01 |
| ENG-09 | The engine asks the model for task proposals, each with a title, type, size, area, summary, target files and the functions or classes in them it expects to change, returned as structured data | M | 0 | BR-01 |
| ENG-10 | A proposal is dropped if a target file does not exist, is a test file, or lies outside the repository | M | 0 | BR-03 |
| ENG-11 | A proposal is dropped as a duplicate when its wording overlaps an already kept proposal by at least a configurable threshold (default 60%) | M | 0 | BR-05 |
| ENG-12 | For each kept proposal, the engine asks the model for a requirement, edits to existing source files (each an exact block to replace and its replacement), the complete contents of any new source files, and new test files | M | 0 | BR-01 |
| ENG-13 | An answer is rejected before anything runs if it has no source change, no tests, an edit or new source file that targets a test file, an edit to a file that does not exist, a new file or test path that already exists, a path outside the repository, or an edit whose block to replace is empty, unchanged, or not found exactly once | M | 0 | BR-03 |
| ENG-14 | The engine applies the edits in order, with exact matching and no fuzzy matching, adds the new files, and derives the reference patch as a diff against the base commit | M | 0 | BR-01 |
| ENG-15 | Supported task types are new feature and behaviour change. Bug fix is added by ENG-16 | M | 0 | BR-05 |
| ENG-16 | Bug-fix tasks: the engine introduces a defect into a copy of the repository and the reference patch restores correct behaviour | S | 0 | BR-05 |
| ENG-17 | The model provider, model name and reasoning effort are configuration; the pipeline depends only on a model interface | M | 0 | BR-16 |

### 3.3 Engine: validation (stage 5)

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| ENG-18 | Hard gate: the reference patch applies cleanly to a fresh checkout of the base commit | M | 0 | BR-03 |
| ENG-19 | Hard gate: in the after state, every new test passes and at least one new test exists | M | 0 | BR-03 |
| ENG-20 | Hard gate: at least one new test fails in the before state and passes in the after state | M | 0 | BR-03 |
| ENG-21 | Hard gate: every reliably passing existing test still passes in the after state | M | 0 | BR-03 |
| ENG-22 | Hard gate: new tests give identical results across a configurable number of after-state runs (default 2) | M | 0 | BR-03 |
| ENG-23 | Hard gate: the requirement does not repeat lines of the solution body word for word | M | 0 | BR-03 |
| ENG-24 | The after state is built by applying the stored patch, so the patch that is validated is the patch that is packaged | M | 0 | BR-06 |
| ENG-25 | Test runs happen in a container with no network access and a time limit; a run over the limit counts as a failure | M | 0 | BR-19 |
| ENG-26 | On a hard-gate failure, the engine sends the failed checks and the end of the test output back to the model, up to a configurable number of repair attempts (default 2), then rejects the task | M | 0 | BR-03 |
| ENG-27 | Soft check, blind solve: a separate model run given only the requirement and the repository must produce a change that passes the new tests | S | 0 | BR-03 |
| ENG-28 | Soft check, partial patch: with part of the reference change removed, at least one new test fails | S | 0 | BR-03 |
| ENG-29 | The engine records, per task, files and lines changed and its highest wording similarity to another task in the run | M | 0 | BR-05 |
| ENG-39 | Soft check, review: a reviewer agent reports findings on a task's clarity, realism and whether its tests are tied to one implementation; findings are recorded in the evidence and never reject a task | S | 2 | BR-07 |
| ENG-40 | When the image cannot be built or no test passes reliably, an environment fixer agent may try corrected install commands, test commands or Python versions within a step limit; any result is judged by the baseline and shown to the user as editable | S | 2 | BR-02 |
| ENG-41 | A target file larger than a configurable limit is shown to the task author as an outline plus the complete text of the definitions the task designer named; smaller files are shown in full | S | 0 | BR-02 |
| ENG-42 | A command sends one small structured request for each model role and reports whether it was answered, the model, the structured-output method used and the time taken, without printing any key. The request contains no repository content | S | 0 | BR-16 |

### 3.4 Engine: output (stage 6) and command line

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| ENG-30 | For each accepted task the engine writes a package: requirement, task details, reference patch, new tests, and an evidence file | M | 0 | BR-01 |
| ENG-31 | The evidence file lists every check with its name, result, detail and data, the commands run, the baseline summary, the attempt count, and the model and settings used | M | 0 | BR-04 |
| ENG-32 | A package contains none of the repository's source beyond what the patch shows | M | 0 | BR-01 |
| ENG-33 | The engine writes a run report (machine-readable and human-readable) with counts proposed, dropped, accepted and rejected, reasons for each rejection, the spread across type, size and area, and model usage | M | 0 | BR-04 |
| ENG-34 | A command starts a run from a repository and a task count, and prints where the report and packages were written | M | 0 | BR-01 |
| ENG-35 | A command performs only the environment check and prints the baseline result, without calling a model | M | 0 | BR-02 |
| ENG-36 | A command re-validates an existing package against its repository and reports whether every check still passes | S | 0 | BR-06 |
| ENG-37 | Credentials are read from the environment or a local settings file that is never committed | M | 0 | BR-19 |
| ENG-38 | The engine's own tests run without a model or Docker, using a scripted model and a local test runner | M | 0 | BR-06 |
| ENG-43 | Packages and reports contain nothing private to whoever generated them: repository addresses are written without user names or passwords, and models are named without the address they were reached at | M | 0 | BR-19 |
| ENG-44 | The repository summary given to the task designer lists functions and constructors with their parameter names, and the designer is instructed not to propose a capability that already exists | M | 0 | BR-03 |
| ENG-45 | A task's area is derived from its target files (the file for one target, the shared folder for several), not taken from the model | M | 0 | BR-05 |
| ENG-46 | Soft checks run only on tasks that have passed every hard check and cannot change the decision. Each can be switched off; a soft check that was not run is absent from the evidence, never shown as passed | M | 0 | BR-03 |
| ENG-47 | The partial-patch check sets aside, and lists, hunks that cannot change behaviour (comments, docstrings and typing-only stubs) instead of counting them as untested | S | 0 | BR-03 |
| ENG-48 | For a bug-fix task the task author returns a bug report, edits to existing source files that plant a defect, and tests that pass on the original code and fail with the defect. The engine derives the setup patch (the defect) and the reference patch (its exact reverse) | S | 0 | BR-05 |
| ENG-49 | A bug-fix task is validated from a starting state of the base commit with the setup patch applied: the new tests fail there and pass once the reference patch is applied | S | 0 | BR-03 |
| ENG-50 | A bug-fix task is rejected if any reliably passing existing test fails in the starting state, so that the planted defect is one the repository's own tests do not catch | S | 0 | BR-03 |
| ENG-51 | A bug-fix package includes the setup patch, and its task details record that the patch must be applied to the base commit to obtain the starting state | S | 0 | BR-01 |
| ENG-52 | A recorded environment can be made usable again (the commit checked out, the test environment present) without measuring its baseline again; it is refused if what is built is not the environment that was recorded | M | 0 | BR-01 |
| ENG-53 | A run can be limited to chosen task types and sizes. The designer is told the limits, and a proposal outside them is dropped as invalid and named | M | 0 | BR-01 |
| ENG-54 | A caller building a task is told when each attempt ends and what was wrong with it, and can ask for building to stop between attempts. A task stopped this way is neither accepted nor rejected | S | 0 | BR-01 |
| ENG-55 | A package is available as its files in memory, identical to what is written to disk, so that it can be stored somewhere other than a folder | M | 0 | BR-05 |
| ENG-56 | A package that was not written by a run's author records where it came from (that it was edited, and from which revision), and names no person | S | 0 | BR-05 |
| ENG-57 | A test module that cannot be imported does not stop the rest of the tests from running. It is recorded as an error: in the baseline it is among the already failing tests; in a task, a new test file that cannot be imported is a new test that did not pass, and the tests of an existing module the change stops importing count as broken | M | 0 | BR-03, BR-04 |
| ENG-58 | When a task that passed every hard check fails the partial patch check, the author gets one more attempt, shown the parts of its change no test checks. The new answer replaces the accepted one only if it passes all six hard checks again and the partial patch check; otherwise the task is kept as first accepted. The extra attempt is counted, and the evidence says that a repair was tried and whether it was kept; the task page shows the accepted attempt as having passed every hard check, never as failed. It runs only when partial patch is switched on, and can be switched off | S | 0 | BR-03 |

### 3.5 Access and workspaces

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| ACC-01 | Users sign in with email and password | M | 2 | BR-14 |
| ACC-02 | Access is by invitation: an owner invites an email address with a role; the invitation expires and works once | M | 2 | BR-14 |
| ACC-03 | An invited person sets a name and password, or accepts with single sign-on | M | 2 | BR-14 |
| ACC-04 | Roles are owner, editor and viewer, with the permissions in section 2.3; an owner can change a member's role or remove them | M | 2 | BR-14 |
| ACC-05 | A user can belong to several workspaces and switch between them; all content is scoped to the current workspace | M | 2 | BR-15 |
| ACC-06 | A user can change their name and password, see where they are signed in, and sign out everywhere | M | 2 | BR-14 |
| ACC-07 | Single sign-on with an identity provider, with allowed email domains, optional account creation on first sign-in, and an option to require it | C | 4 | BR-14 |
| ACC-08 | A request for an item in another workspace, or one that does not exist, gets the same not-found response | M | 2 | BR-15 |

### 3.6 Repositories and environments

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| REP-01 | An editor adds a repository by Git address, source-control connection or uploaded archive, with a branch, tag or commit and an access credential | M | 2 | BR-02 |
| REP-02 | The system runs the environment check in the background and shows each step: clone, detect, build, baseline | M | 2 | BR-02 |
| REP-03 | The repository page shows the install command, test command, Python version, and counts of reliably passing, failing and flaky tests, with the ignored tests listed | M | 2 | BR-04 |
| REP-04 | An editor can edit the install command, test command and Python version, and re-run the check | M | 2 | BR-02 |
| REP-05 | When the check fails, the page shows which step failed and the end of its output, and offers the full log; starting a run is disabled | M | 2 | BR-04 |
| REP-06 | The repository list shows each repository's commit, environment status, existing test counts, approved task count and last run | M | 2 | BR-02 |

### 3.7 Runs

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| RUN-01 | An editor starts a run with a task count, task types, sizes, areas, model, effort, repair attempts and test runs per task; values default from the workspace's generation defaults | M | 2 | BR-01 |
| RUN-02 | A run executes in the background; its page shows live progress by stage and running counts | M | 2 | BR-01 |
| RUN-03 | The run page shows counts proposed, dropped as duplicate, accepted, rejected and remaining; the spread by type, size and area; and each task with its result and rejection reason | M | 2 | BR-04 |
| RUN-04 | An editor can stop a run; tasks already accepted are kept | M | 2 | BR-01 |
| RUN-05 | The runs list shows every run with repository, start time, who or what started it, accepted count, model, duration and status, filterable by repository, status and starter | M | 2 | BR-01 |
| RUN-06 | A run that fails before generating anything incurs no model usage and states the cause | M | 2 | BR-04 |
| RUN-07 | A run is not started when the workspace's spending limit has been reached | S | 3 | BR-17 |

### 3.8 Tasks, review and library

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| TSK-01 | The task page shows the requirement, reference patch, new tests, test output, each check with its result and detail, the attempt history, and commands to reproduce | M | 2 | BR-04 |
| TSK-02 | An editor can approve or reject a task; rejecting requires a note | M | 2 | BR-07 |
| TSK-03 | An editor can edit a task; the edit is validated again with the same checks and must be approved again | M | 2 | BR-07 |
| TSK-04 | Every edit creates a new revision; earlier revisions can be viewed and compared with the current one | S | 2 | BR-07 |
| TSK-05 | Restoring an earlier revision creates a new revision; a revision that never passed validation cannot be restored | C | 2 | BR-07 |
| TSK-06 | A review queue presents tasks awaiting review one after another across runs, with approve, reject, edit and skip | S | 2 | BR-07 |
| TSK-07 | The task library lists every accepted task across repositories and runs, searchable and filterable by repository, type, size and review status | M | 2 | BR-09 |
| TSK-08 | An editor can select tasks and export them in a chosen format; only approved tasks are exported unless the workspace allows otherwise | M | 2 | BR-09 |
| TSK-09 | Export formats: task packages, and SWE-bench style records | M | 2 | BR-09 |
| TSK-10 | The task page shows which task sets and evaluations use the task, and which revision each holds | S | 3 | BR-08 |
| TSK-11 | A downloaded package is the stored package unchanged and passes validation as it is; the same task downloads as the same bytes every time; a path that could write outside the folder it is unpacked in refuses the download; a selection is refused whole if any chosen task cannot be included | M | 2 | BR-09 |
| TSK-12 | A review decision is recorded against the revision that was read, with who made it and when, and is refused if the task has changed since. Decisions are only ever added to. A task the checks did not accept cannot be reviewed, and a review never changes whether a task is valid | M | 2 | BR-07 |
| TSK-13 | An edit becomes a revision only if it passes the same hard checks as a generated task; one that fails is kept with the checks that failed and changes nothing. Validating an edit uses no model, so a check that needs one is absent from the new revision's evidence, never shown as passed | M | 2 | BR-07 |
| TSK-14 | The command line writes accepted feature and behaviour-change tasks as Harbor tasks (the format the Innodata hackathon grades): the requirement, a container that installs the repository at the base commit, the validated patch unchanged, the new tests, and a grading script whose reward is 0 if any test that passed at baseline fails and otherwise the share of the new tests that pass. Test names are written as they were validated. A bug-fix task, or one whose patch changes a test file, is left out and listed with the reason. The licence is written as given and is never guessed | S | 0 | BR-09 |
| TSK-15 | The web application downloads an accepted feature or behaviour-change task, and a frozen version of a task set, as Harbor tasks built by the same code as the command line (TSK-14), so the files are the same. Each task carries the licence recorded on its repository, or says it was not recorded. A download is refused, saying why, where the workspace's export settings leave out the reference patch, because a Harbor task without its solution cannot be checked with the oracle agent; a version whose tasks are all left out is refused rather than downloaded empty. Harbor may be the format a workspace offers first | S | 0 | BR-09 |

### 3.9 Task sets

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| SET-01 | An editor creates a named task set from approved tasks | M | 3 | BR-08 |
| SET-02 | An editor freezes a version of a set; a frozen version records the exact revision of each task and never changes | M | 3 | BR-08 |
| SET-03 | Changing a set's contents, or editing a task in it, affects only versions frozen afterwards | M | 3 | BR-08 |
| SET-04 | The set page shows its versions (when frozen, by whom, what changed), its mix by type, size and area, and the evaluations and schedules that use it | S | 3 | BR-08 |

### 3.10 Evaluations

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| EVA-01 | An editor starts an evaluation of a frozen task set version against one or more models, with attempts per task and a time limit per task | M | 3 | BR-10 |
| EVA-02 | Each model receives the requirement and the repository at the task's base commit, and never the reference patch or the new tests | M | 3 | BR-10 |
| EVA-03 | A task counts as solved by a model only if every new test passes and no reliably passing existing test breaks | M | 3 | BR-10 |
| EVA-04 | The results page shows, per model, tasks solved, solve rate, average time and average cost per task | M | 3 | BR-10 |
| EVA-05 | The results page shows, per task and model, solved or the reason for failure, and groups tasks as solved by all, some or no models | M | 3 | BR-10 |
| EVA-06 | Two evaluations of the same task set version can be compared: tasks solved per model before and after, and each result that changed | M | 3 | BR-11 |
| EVA-07 | Comparison is offered only between evaluations of the same task set version | M | 3 | BR-11 |
| EVA-08 | Before starting, the system shows the number of task attempts and warns when a chosen provider has not passed a connection test | S | 3 | BR-10 |

### 3.11 Schedules

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| SCH-01 | An editor creates a schedule that starts an evaluation, a generation run, or an environment re-check on a timetable or when a repository branch changes | S | 3 | BR-12 |
| SCH-02 | A schedule can be switched off and on; the list shows its last result and next start | S | 3 | BR-12 |
| SCH-03 | A scheduled job is skipped, with a notification, when the spending limit has been reached | S | 3 | BR-17 |
| SCH-04 | A schedule never starts a job while its previous job is still running | S | 3 | BR-12 |
| SCH-05 | A schedule runs with its creator's permissions and is paused when that person leaves the workspace | S | 3 | BR-14 |

### 3.12 Home, notifications and search

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| HOM-01 | The home page shows items needing attention, the runs in progress, the latest evaluation with the change per model, and the month's figures | S | 2 | BR-13 |
| NTF-01 | The system notifies a user when a run they started finishes or fails, when tasks await review, when spending nears the limit, and when members join or leave | S | 2 | BR-13 |
| NTF-02 | The system notifies subscribed users when a scheduled evaluation shows a model solving fewer tasks than before | S | 3 | BR-13 |
| NTF-03 | Each user chooses, per event, whether to be notified in the application and by email | S | 2 | BR-13 |
| NTF-04 | Notifications show read and unread state, link to the relevant page, and can all be marked read | S | 2 | BR-13 |
| SRC-01 | Search covers task titles, requirements, test names, run identifiers and repository file paths, within the current workspace, with results grouped by kind | S | 2 | BR-09 |

### 3.13 Settings

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| STG-01 | Settings are visible to owners only | M | 2 | BR-14 |
| STG-02 | Model providers: add a provider with key, model and effort; add a private endpoint; test the connection; choose the default | M | 2 | BR-16 |
| STG-03 | Source control: connect a hosting service with read-only access; store Git credentials for other servers; see which repositories use each | M | 2 | BR-02 |
| STG-04 | Generation defaults: task count, types, sizes, duplicate threshold, baseline runs, test runs per task, repair attempts, and which optional checks are on | M | 2 | BR-01 |
| STG-05 | Usage and limits: runs, accepted tasks, acceptance rate, rejection reasons by failed check, spend against a monthly limit, per repository | S | 3 | BR-17 |
| STG-06 | A monthly spending limit can be set, with an option to stop new runs when reached | S | 3 | BR-17 |
| STG-07 | API tokens: list every token acting on the workspace with owner, permissions, last use and expiry; revoke; set the longest lifetime and whether members may create personal tokens | M | 2 | BR-14 |
| STG-08 | Sandbox limits: the time limit, memory and processor cores of each test run, within ceilings set by whoever runs the server, and the Python versions a repository may be built on. Limits that cannot be read stop every test run. How many containers run at once is set by whoever runs the server, not by a workspace; a base image other than the product's own for a Python version is not offered (decided in slice P16) | C | 4 | BR-19 |
| STG-09 | Export formats: the format offered first; whether a download includes the reference patch, the validation evidence, and the models and settings that made the task; whether only approved tasks are downloaded; and whether viewers may download. A download with parts left out says so and is named as partial. The only destination is a download; sending exports to a customer's storage is not offered (decided in slice P16) | C | 4 | BR-09 |
| STG-10 | Audit log: an append-only list of runs started and stopped, tasks reviewed and edited, exports, and settings and membership changes, filterable and downloadable | S | 4 | BR-18 |
| STG-11 | A saved key or credential is never displayed again; it can only be replaced or removed | M | 2 | BR-19 |

### 3.14 Programmatic access

| ID | Requirement | Pri | Phase | BR |
|---|---|---|---|---|
| API-01 | Every action available in the interface for runs, tasks, exports and evaluations is available through the API with a token | S | 2 | BR-12 |
| API-02 | A token's full value is shown once, at creation; a token has an expiry | M | 2 | BR-14 |
| API-03 | A token cannot do more than the person who created it | M | 2 | BR-14 |

## 4. Non-functional requirements

Numeric targets below are proposals and need confirming against real measurements.

### 4.1 Security

| ID | Requirement |
|---|---|
| SEC-01 | Model-written code and repository tests run only in containers with no network access at test time, no credentials, and CPU, memory and time limits |
| SEC-02 | In production, containers run on separate machines from the API and database |
| SEC-03 | Container builds may reach package indexes; test runs may not reach any network |
| SEC-04 | Model keys and repository credentials are encrypted at rest |
| SEC-05 | Every query is scoped to a workspace; object storage paths are per workspace |
| SEC-06 | Passwords are stored only as salted hashes; sessions can be revoked |
| SEC-07 | Sign-in and token endpoints are rate limited |
| SEC-08 | The system records what repository content is sent to a model provider, and the provider is the customer's choice |
| SEC-09 | Audit entries cannot be edited or deleted through the product |
| SEC-10 | A Git address given by a user is cloned only if it is an https address, without credentials, on a host that resolves only to public addresses. Other protocols, local paths, redirects, and hosts on private, loopback or link-local networks are refused, and the clone connects to the address that was checked |
| SEC-11 | A clone has a time limit and a size limit |
| SEC-12 | A stored repository credential is sent only to the host it was saved for. It reaches Git through the environment of the one process that clones, never in an address, a command line, a file or the working copy, and it is removed from any output before that is stored or logged |
| SEC-13 | Without a configured encryption key, saving a credential is refused; nothing is stored unencrypted. A credential that cannot be decrypted fails the check, and the clone is not attempted without it |
| SEC-14 | A stored secret is decrypted only by a worker at the moment of use, and by the administrator's re-encryption command. No API route decrypts or returns one |
| SEC-15 | Content written by a model (a requirement, a patch, tests) is shown as data: HTML in it is not interpreted, images it refers to are not loaded, and a download of it is sent to be saved, never opened in place |
| SEC-16 | An invitation's token is stored only as a hash, is given out once, and is never part of an address a server sees (it travels in the page address's fragment and in request bodies). An invitation can be accepted only as the invited address. A link that is expired, used, revoked or unknown gets one answer, and wrong tokens are limited per address |
| SEC-17 | Changing a password requires the current one, with wrong attempts limited as at sign-in. It ends every session of that person and gives the browser that made the change a new one. A list of sessions never contains a token or its hash, and a person can see and end only their own |
| SEC-18 | A model endpoint given by a user is used only if it is an https address on the standard port, without credentials, on a host that resolves only to public addresses, or on a host the server's operator has listed. It is checked when saved and again by the worker each time the model is used, before the key is decrypted. A saved model key is sent only to the endpoint it was saved with: changing the endpoint requires the key again. The key is removed from anything stored or logged |
| SEC-19 | An API token is accepted only on the routes of its own workspace, and a request that carries one is judged by it alone. It gives the lower of its level and its owner's present role, and never what only an owner can do. Only its hash is stored and its value is returned once. Wrong tokens are limited per address; unknown, expired and revoked tokens get one answer. A changed password revokes that person's tokens |
| SEC-20 | Started as production, the API and the worker do not start with an address that is not https, without encryption keys, with a local Docker socket, with a sandbox connection that does not verify who answers, with test files given by mount, or with unencrypted mail. No setting turns these checks off. An installation not started as production says on its sign-in page that it is a development installation |
| SEC-21 | Every response carries a content security policy allowing only the application's own origin, and headers refusing frames and type guessing. The proxy in front of the product replaces the client address a request claims with the one it saw |

### 4.2 Performance

| ID | Requirement |
|---|---|
| PRF-01 | Pages that do not start background work respond within 1 second for 95% of requests |
| PRF-02 | Starting a run, evaluation or environment check returns within 2 seconds; the work continues in the background |
| PRF-03 | Run progress shown in the interface is no more than 5 seconds behind |
| PRF-04 | Lists are paged; a page of 50 rows loads within 1 second |
| PRF-05 | The engine reuses a repository's container image across all test runs for the same commit and install command |

### 4.3 Reliability

| ID | Requirement |
|---|---|
| REL-01 | If a worker stops during a run, tasks already accepted are kept and the run can be resumed or is marked failed with its cause |
| REL-02 | A background job is never executed by two workers at once |
| REL-03 | A failure in one task does not fail the run |
| REL-04 | A package that was accepted passes validation again when re-run from its contents |
| REL-05 | An error on the product's side shows a reference code that matches a log entry |
| REL-06 | A job that starts again after its worker stopped does not depend on anything the earlier start left on the worker's disk, and is not prevented by it |

### 4.4 Scalability

| ID | Requirement |
|---|---|
| SCL-01 | Workers can be added without changing the API or frontend |
| SCL-02 | The number of containers running at once is limited per workspace |

### 4.5 Usability and accessibility

| ID | Requirement |
|---|---|
| USA-01 | Every page works at phone width without horizontal page scrolling; wide tables scroll inside their own box |
| USA-02 | All controls are reachable by keyboard and have accessible names |
| USA-03 | Text contrast is at least 4.5:1; status is never conveyed by colour alone |
| USA-04 | Empty lists explain what to do next; failures say what went wrong and how to fix it |
| USA-05 | Sample or missing figures are never invented; unknown values are shown as unknown |

### 4.6 Maintainability

| ID | Requirement |
|---|---|
| MNT-01 | Automated tests for the engine, the API and the frontend build run on every pull request |
| MNT-02 | Every database change is a migration |
| MNT-03 | Dependencies are pinned with a lock file |
| MNT-04 | Lint and format checks run on every pull request |
| MNT-05 | Setting up a development environment is one documented command |

### 4.7 Portability

| ID | Requirement |
|---|---|
| PRT-01 | The whole platform starts with Docker Compose. On a single server that is a development installation. A production installation is two: an application host, and a sandbox host that runs only Docker and is reached over TLS with a certificate on each side (decided in slice P17; SEC-02) |
| PRT-04 | An installation can be checked with one command, which asks each thing it depends on and fails if anything a production installation needs does not hold |
| PRT-05 | The database is backed up daily and can be restored with a documented command. The encryption keys are not in a backup |
| PRT-02 | The model provider can be changed by configuration |
| PRT-03 | Object storage works with any S3-compatible service |

## 5. External interfaces

### 5.1 User interface

A web application following the design template: top bar with workspace switcher, breadcrumbs, search, notifications and account menu; an icon navigation rail (Home, Repositories, Runs, Tasks, Evaluations, Settings); tables, cards and forms.

### 5.2 Software interfaces

| Interface | Purpose |
|---|---|
| Model provider API | Generate task proposals, implementations and blind solves; run evaluated models |
| Docker | Build images and run test containers |
| Git and source hosting services | Clone repositories; detect changes for schedules |
| Identity provider | Single sign-on |
| Email service | Invitations and notifications |
| S3-compatible storage | Patches, test files, logs, exports |

### 5.3 Communication interfaces

- Browser to frontend, and frontend to API: HTTPS.
- Live run progress: a streaming connection from the frontend, falling back to polling.
- The API accepts requests from the frontend with a verified user identity, and from clients with an API token.

### 5.4 Command line

The engine provides commands to start a run, to check a repository's environment only, and to re-validate a package (ENG-34 to ENG-36).

## 6. Data requirements

### 6.1 Data flow

```
repository ─► environment check ─► baseline
                                      │
model ◄─ repository summary ──────────┤
model ─► proposals ─► implementation ─► validation (containers) ─► task + evidence
                                                                      │
                                              review ─► task set version ─► evaluation ─► results
```

### 6.2 Storage

| Data | Where | Notes |
|---|---|---|
| Users, workspaces, memberships, sessions, tokens | Database | Owned by the API |
| Repositories, environments, runs, tasks, revisions, checks, task sets, evaluations, schedules, notifications, audit entries | Database, backend's tables | Every row carries its workspace |
| Patches, test files, build and test logs, exports | Object storage | Referenced from the database; paths are per workspace |
| Repository working copies and container images | Worker machines | Temporary; rebuilt on demand |
| Keys and credentials | Database, encrypted | Never returned to the browser |

### 6.3 Retention and deletion

| ID | Requirement |
|---|---|
| DAT-01 | Deleting a repository removes its working copies and images; its tasks remain unless deleted separately |
| DAT-02 | Deleting a workspace removes all its records and stored files |
| DAT-03 | Audit entries are kept for a configurable period: [RETENTION PERIOD] |
| DAT-04 | Build and test logs are kept for a configurable period: [RETENTION PERIOD] |
| DAT-05 | An export never contains repository source beyond the patch and the commit it applies to |

## 7. Validation and verification

### 7.1 Acceptance per phase

| Phase | Accepted when |
|---|---|
| 0 | On two different Python repositories, one command produces task packages; every package re-validates from its own contents; the run report shows counts, rejection reasons and variation; the engine's tests pass without a model or Docker |
| 1 | Through the API alone, a repository can be added, its environment checked, a run started, and its tasks and evidence retrieved; two workspaces cannot see each other's data |
| 2 | A new user accepts an invitation, connects a repository, starts a run, reviews and approves tasks, and exports them, using only the interface |
| 3 | An editor freezes a task set, evaluates two models, schedules it, and after a second run opens a comparison showing which results changed |
| 4 | A user signs in through an identity provider; an owner reviews the audit log and changes sandbox limits |

### 7.2 Test approach

- **Engine:** unit tests for each check and stage with a scripted model and a local runner; an end-to-end test on a small fixture repository; a container test that can be switched on where Docker is available.
- **API:** tests per endpoint including permission and workspace-isolation cases.
- **Frontend:** build, lint, and tests of the main flows.
- **Every hard gate** has a test showing a valid task passes and a deliberately broken one fails.

### 7.3 Traceability

Each requirement names the business requirement it serves in its BR column. Coverage of the BRD:

| Business requirement | Covered by |
|---|---|
| BR-01 to BR-06 (engine) | ENG-01 to ENG-51, RUN-01 to RUN-06 |
| BR-07 to BR-09 (review and curation) | TSK-01 to TSK-10, SET-01 to SET-04, STG-09 |
| BR-10 to BR-13 (evaluation) | EVA-01 to EVA-08, SCH-01 to SCH-05, NTF-01 to NTF-04, HOM-01 |
| BR-14 to BR-19 (administration and trust) | ACC-01 to ACC-08, STG-01 to STG-11, API-01 to API-03, SEC-01 to SEC-09 |

## 8. Appendices

### 8.1 Requirement counts

| Area | Count |
|---|---|
| Engine (ENG) | 56 |
| Access (ACC) | 8 |
| Repositories (REP) | 6 |
| Runs (RUN) | 7 |
| Tasks (TSK) | 13 |
| Task sets (SET) | 4 |
| Evaluations (EVA) | 8 |
| Schedules (SCH) | 5 |
| Home, notifications, search (HOM, NTF, SRC) | 6 |
| Settings (STG) | 11 |
| Programmatic access (API) | 3 |
| Non-functional (SEC, PRF, REL, SCL, USA, MNT, PRT, DAT) | 50 |
| **Total** | **177** |

### 8.2 Open issues

| Issue | Affects |
|---|---|
| The hackathon organisers have not published their task package template or repositories | ENG-30 to ENG-33 may need a second output format |
| Whether security-related tasks are allowed is undecided | ENG-09, ENG-15 |
| How an evaluated model works: decided for slice P8 as the single-request solver, which cannot run code. An agent with tools is not designed. Average cost per task (EVA-04) is not shown, because cost is not recorded; tokens and time are | EVA-01, EVA-02, EVA-04 |
| Whether a behaviour-change task may alter existing tests is undecided; the current design requires existing tests to keep passing | ENG-21 |
| Performance targets are proposals, not measurements | PRF-01 to PRF-04 |
| Retention periods are not set | DAT-03, DAT-04 |
| The right to reuse the reference frontend code is unconfirmed | Section 5.1 and Phase 2 |
| Only the first of seven engine slices is built | All of Phase 0 |

### 8.3 Change log

| Version | Date | Change |
|---|---|---|
| 0.1 | 28 November 2026 | First draft |
