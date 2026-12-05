# coding-task-factory

Turn a code repository into validated software development tasks.

Point it at a repository and it produces tasks, each with a requirement, a reference solution and tests, and proves every task is valid by running it. The tasks can then be used to measure how well AI coding models work on that codebase.

> **Status: prototype.** The engine generates tasks for a repository, accepts only those that pass all six checks, and writes each accepted task as a package with its evidence, plus a run report; it has been run on real repositories, including itsdangerous and click. The web application runs the same engine: add a repository, start a run, review and approve tasks, and download them, including as Harbor tasks. The hackathon submission is described below.

**Hackathon reviewers:** the technical explanation (design decisions, assumptions, reused components, models and variation strategy) is [Task Factory - Technical Explanation.pdf](Task%20Factory%20-%20Technical%20Explanation.pdf). The six submitted tasks are in [`submission/click-cf19179/`](submission/click-cf19179/).

## Why

Public benchmarks measure AI coding models on open-source code the models may already have seen. They cannot say which model works best on *your* code, or whether a model update made it worse. Writing a private benchmark by hand is slow, and tasks written by an AI model are cheap but untrustworthy unless something verifies them.

This project generates tasks with a model and then accepts only the ones that pass a fixed set of checks decided by running code.

## What a task is

| Part | What it is |
|---|---|
| Requirement | What to build or fix, as given to whoever solves the task |
| Reference patch | A working solution, as a diff against a pinned commit |
| Tests | New tests that fail without the solution and pass with it |
| Evidence | The result of every check that was run on the task |

Task types: new feature, behaviour change, bug fix.

## How it works

```
repo ─► 1 Environment ─► 2 Map ─► 3 Propose ─► 4 Implement ─► 5 Validate ─► 6 Package ─► report
                                       ▲                          │
                                       └──── repair or reject ◄───┘
```

1. **Environment.** Check out the repository at a fixed commit, work out how to install and test it, build a container, and run its own tests to find the ones that pass reliably.
2. **Map.** Summarise the codebase.
3. **Propose.** A model proposes varied tasks; invalid and near-duplicate proposals are dropped.
4. **Implement.** A model writes the requirement, the solution and the tests.
5. **Validate.** Run the checks below. A failure goes back for a limited number of repairs, then the task is rejected.
6. **Package.** Write each accepted task to a folder with its evidence, and a report for the run.

## The checks

A task is accepted only if all six pass. They are decided by running tests in a container with no network access, never by a model's opinion.

| Check | Proves |
|---|---|
| The reference patch applies to the base commit | The task is reproducible |
| New tests pass with the patch | The task is solvable |
| New tests fail without the patch | The tests detect the missing behaviour |
| Existing tests still pass | The change breaks nothing |
| Same results on repeated runs | The tests are not flaky |
| The requirement does not contain the solution | The task is not given away |

Two further checks are advisory: a *blind solve* (a second model run, given only the requirement, must pass the tests) and a *partial patch* check (removing part of the solution must make a test fail).

## Install

```bash
uv sync                 # or: pip install -e .
cp .env.example .env    # then set the model settings; only `run` and `models` need them
```

## Usage

```bash
# Generate and validate tasks; writes runs/<run>/tasks/<task>/ and a report
task-factory run path/or/url/to/repo --tasks 12

# Only check that a repository installs and its tests run (no model needed)
task-factory baseline path/or/url/to/repo

# Check that the models configured in .env answer
task-factory models

# Re-run the six checks on an existing task package (no model needed)
task-factory validate runs/<run>/tasks/<task> --repo path/or/url/to/repo

# Write a run's packages as Harbor 0.25 tasks (no model, no Docker)
task-factory harbor runs/<run> --license BSD-3-Clause
```

With uv, put `uv run` in front of each command.

Requirements: Python 3.12 or later, Docker, and model settings in a `.env` file in the folder you run the command from (see `.env.example`). The task author needs a capable model; a small one returns too many malformed answers. The first version supports Python repositories tested with pytest.

## Hackathon submission

[`submission/click-cf19179/`](submission/click-cf19179/) holds six tasks generated from pallets/click 8.5.1 (commit `cf19179`), as task packages and as Harbor 0.25 tasks, with Harbor's nop and oracle results for each (0.0 and 1.0 on all six) and the commands to reproduce them.

## The web application

Early. You can sign in, add a repository by its Git address, watch its environment check, and then start a run that generates tasks from it: the run's page shows each stage, each task with its result, and what happened. A private repository is cloned with an access token saved in Settings. Every accepted task has a page with its requirement, reference patch, tests and checks, and can be downloaded, alone or with others, as a package that `task-factory validate` accepts. Tasks wait on a Review page until someone approves or rejects them, and only approved tasks can be downloaded. A task can be edited: the edit is tested by the same checks, and becomes a new revision only if it passes. Earlier revisions can be compared and restored.

```bash
cp .env.example .env          # then set POSTGRES_PASSWORD
docker compose up --build     # PostgreSQL, Redis, the API and the frontend
docker compose exec api task-factory-admin create-owner \
    --email you@example.com --workspace "Your workspace"
```

Then open http://localhost:3000 and sign in.

Runs use the model settings in `.env` (`REASONING_*`, `NON_REASONING_*`, `OPENAI_COMPATIBLE_HOSTS`), which Docker Compose passes to the worker only. Starting a run sends parts of the repository to that model.

To add private repositories, the server needs a key to encrypt their access tokens with. Make one, put the line it prints in `.env` as `ENCRYPTION_KEYS=...`, and start again:

```bash
docker compose run --rm api task-factory-admin generate-key
```

An owner can also save models in Settings: an OpenAI-compatible endpoint, a model name and a key, stored with the same encryption key. A run uses the models chosen for it, or the workspace's defaults, or failing that the ones in the server's `.env`. An endpoint must be an https address on the public internet; to allow a model served inside your own network, list its host in `MODEL_ENDPOINT_ALLOWED_HOSTS`.

An owner also sets, in Settings, what a new run starts from: how many tasks, which types and sizes, how many repairs and test runs, how alike two proposed tasks may be, and how many times a repository's own tests are run when it is checked.

Approved tasks can be gathered into a task set and frozen as a version, which never changes afterwards and can be downloaded as it was frozen. An evaluation gives a frozen version to one or more models and shows which tasks each solved, judged by the tasks' own tests; two evaluations of the same version can be compared. A schedule starts an evaluation, a run or a re-check of every repository by itself, every day, week or month, or re-checks a repository (and can then generate) when its branch gets a new commit. A frozen version can be downloaded as records in the shape SWE-bench uses. For production the product is installed on two machines, so that code under test never runs beside the database and the keys: see `docs/DEPLOYMENT.md`. An audit log records who did what in a workspace, and cannot be changed. An owner sets the time, memory and processor cores a test run is held to and the Python versions a repository may be built on, and what a download contains (it can leave out the reference patch, for a dataset that goes to whoever is being tested), in which format, and who may download. With a mail server set up, invitations are mailed, a forgotten password is reset by its owner, and each person can choose which notifications also come by email. Given a price for each model, the product records what its work cost, shows it by month, repository and model, and can refuse new work at a monthly limit. The home page shows what needs someone, what is running and the month's figures; a bell in the top bar leads to notifications; and the search box finds tasks, runs and repositories. A member can make an API token on their account page and use the product from a script: see `docs/reference/api-tokens.md`.

The worker that checks repositories is given this machine's Docker socket, so that it can build images and run test containers. That is for a developer's own computer only; see `docs/TDD.md`, section 8.4. There is no sign-up page: the first owner is created with the command above. An owner invites others from Settings, and gets a link to send them; no email is sent yet. Each person changes their own name and password, and sees where they are signed in, from their initials in the top bar. A forgotten password is reset with `docker compose exec api task-factory-admin reset-password --email you@example.com`.

## Documentation

| Page | Contents |
|---|---|
| [docs/README.md](docs/README.md) | Index of all documentation |
| [docs/DESIGN.md](docs/DESIGN.md) | Engine design: stages, checks, variation |
| [docs/TDD.md](docs/TDD.md) | Technical design: architecture, interfaces, agents, data, security |
| [docs/SRS.md](docs/SRS.md) | Numbered software requirements |
| [docs/reference/task-package.md](docs/reference/task-package.md) | What a generated task looks like on disk |
| [docs/reference/prior-art.md](docs/reference/prior-art.md) | Existing benchmarks and task-generation tools |

## Origin

The project began as an entry for Track 1 (Coding Task Factory) of the Innodata AI Hackathon; the prototype is due on 6 December 2026.

## Licence

MIT is intended. A licence file has not been added yet.
