# Platform slices

The platform is built in vertical slices (ROADMAP.md). Each slice is designed here before it is built. This document adds the detail a slice needs on top of the [technical design](TDD.md); where they overlap, the technical design is the reference and is updated in the same change.

| Slice | Status |
|---|---|
| P1 Foundations and sign-in | Built; verified end to end on 28 November 2026 (below) |
| P2 Repositories and the environment check | Built; verified end to end on 28 November 2026 |
| P3 to P6 | Not designed yet |

## P1. Foundations and sign-in

**When it is done:** one command starts the product locally; an owner created from the command line can sign in, sees the application shell with their workspace, and can sign out.

### In scope

| Part | What |
|---|---|
| Services | Docker Compose with PostgreSQL, Redis, the API and the frontend |
| Database | SQLAlchemy models and Alembic migrations for users, workspaces, memberships and sessions |
| API | Application skeleton, settings, error format, request references, health check, sign-in, sign-out, "who am I" |
| First account | A command that creates an owner and their workspace |
| Frontend | Next.js application: sign-in screen, the shell (top bar, navigation), an empty state for each main area, not-found and error pages |
| CI | Backend tests against PostgreSQL; frontend lint, type check, tests and build |

### Not in scope, and where it goes

| Left out | Slice |
|---|---|
| Background workers and object storage | P2 and P4, when first used |
| Invitations, more than one workspace per user in the interface, members | P6 |
| Password reset by email, email of any kind | P6 |
| API tokens | P6 |
| Single sign-on | Phase 4 |
| Any repository, run or task feature | P2 onwards |

### Accounts

There is no open sign-up. The product is sold to companies, so an account exists only because someone created it:

- The first owner of a workspace is created with a command: `task-factory-admin create-owner --email <email> --workspace <name>`. It asks for the password without echoing it.
- Everyone else joins by invitation (P6).

### Tables

All in one schema, one set of Alembic migrations ([TDD.md](TDD.md), section 5.1).

| Table | Fields |
|---|---|
| `users` | id, email (unique, stored lower-case), name, password hash, active flag, created at |
| `workspaces` | id, name, slug (unique), created at |
| `memberships` | user, workspace, role (owner, editor, viewer); one row per user and workspace |
| `sessions` | id, user, token hash, created at, last used at, expires at, user agent, address |

### Routes

| Route | Does |
|---|---|
| `GET /api/v1/health` | Reports whether the API can reach the database and Redis. No sign-in needed |
| `POST /api/v1/auth/sign-in` | Email and password in; sets the session cookie; returns the user and their workspaces |
| `POST /api/v1/auth/sign-out` | Ends the session and clears the cookie |
| `GET /api/v1/me` | The signed-in user, their workspaces and role in each |

Workspace-scoped routes start in P2. The rule that a workspace in the path must be one the user belongs to is built and tested in P1, on a route that returns the workspace's name.

### Sign-in rules

These are the security decisions of the slice. Detail is in [TDD.md](TDD.md), section 8.1.

- Passwords are hashed with Argon2id. A password is at least 12 characters.
- A session is a random token in a cookie that scripts cannot read (`HttpOnly`, `Secure`, `SameSite=Lax`). Only its hash is stored, so a copy of the database cannot be used to sign in.
- A session ends after 14 days without use or 30 days in total, and at sign-out.
- A wrong password and an unknown email give the same answer and take the same time.
- After 5 failed attempts for an email from one address in 15 minutes, further attempts are refused for the rest of that period.
- Requests that change anything must come from the application's own origin.
- Passwords, session tokens and cookies never appear in logs or error messages.

### Frontend

- Next.js with the App Router, TypeScript and Tailwind, written fresh. Colours, type and spacing come from the design template as named tokens, so later screens reuse them.
- The browser talks only to the application's own origin; requests under `/api` are passed to the API.
- Types for API responses are generated from the API's OpenAPI description, so the two cannot drift apart unnoticed.
- Pages that need a signed-in user redirect to sign-in when there is no session, and back afterwards.
- Screens: sign-in; the shell with navigation to Home, Repositories, Runs, Tasks, Review and Settings; an empty state on each; not found; something went wrong.

### Dependencies and layout

- Platform dependencies (FastAPI, SQLAlchemy, Alembic, a PostgreSQL driver, Argon2, Redis, Uvicorn) go in an optional group, `platform`. Installing the engine alone does not pull them in, which keeps the engine publishable on its own.
- Code goes where the [technical design, section 3](TDD.md#3-project-structure) says: `task_factory/server/`, `task_factory/dal/`, `task_factory/utils/`, `alembic/`, `frontend/`. The import rules there are enforced by a test, like the engine's isolation.

### Tests

- Backend tests run against a real PostgreSQL, not a substitute, because the schema uses PostgreSQL types. Locally `make check` starts one with Compose; in CI it is a service container. Each test runs in a transaction that is rolled back.
- Every route: the normal case, no session, and a workspace the user does not belong to.
- Sign-in: correct password; wrong password and unknown email indistinguishable; lock-out after repeated failures; expired and signed-out sessions refused; cookie flags.
- Frontend: sign-in form behaviour, redirect when signed out, the shell rendering a user's workspace.
- The engine's tests are unchanged and still need no database, model or Docker.

### Done when

- `docker compose up` on a fresh clone, with a filled-in `.env`, starts everything, and `task-factory-admin create-owner` followed by signing in shows the shell.
- CI passes with the new backend and frontend jobs.
- The docs that describe sign-in, the database layout and the services match what was built.

### As built

Verified on 28 November 2026 by starting all four services with Docker Compose from the images, creating an owner with the command, and using the application in a browser and with `curl`.

| Checked | Result |
|---|---|
| A signed-out visit to `/runs?x=1` | Redirected to sign-in, which returned to that page after signing in |
| Wrong password | `401`, with the same message as an unknown email |
| Sign-in | Cookie set with `HttpOnly` and `SameSite=Lax`; the shell shows the workspace and the user's initials |
| A sign-out request with another site's origin | `403` |
| Sign-out, then the home page | Redirected to sign-in; the old cookie no longer works |
| A made-up session cookie | The API answers `401`; the page shows no user data and goes to sign-in |
| The API's logs | No password or session token in them |

Details settled while building:

- **Requests under `/api` are forwarded by a route handler** in the frontend (`src/app/api/[...path]/route.ts`), which reads the API's address when a request arrives, so one frontend image runs in any environment. It passes on only the headers the API needs, and the client's address, which the sign-in attempt limit counts by.
- **Two checks guard a page.** `src/proxy.ts` sends a visitor with no session cookie to sign-in at once. The API then decides whether the session is real, on every request.
- **The frontend's API types are generated** from `frontend/openapi.json`. A backend test fails if that file no longer matches the API, and CI fails if the generated types no longer match the file.
- **The tests have their own PostgreSQL and Redis** (`docker-compose.test.yml`), in memory and on their own ports, so they can never touch the development database and do not depend on `.env`.
- **CI has a job that installs the engine without the platform** and runs its tests, so a platform dependency that leaked into the engine is caught.
- **The frontend is on Next.js 16.4,** which differs from earlier versions in ways that matter here: the request hook is `proxy.ts`, error pages receive `retry`, and anything that reads the session is rendered inside a Suspense boundary. `frontend/AGENTS.md` says to read the documentation shipped with the package before changing frontend code.

Not done in P1, as planned: invitations, password reset, API tokens, single sign-on. Also not done: a browser-driven end-to-end test in CI. The flow above was checked by hand; an automated version is worth adding once there are flows with more steps (P2 or P3).

## P2. Repositories and the environment check

**When it is done:** a signed-in editor adds a repository by its Git address, watches the environment check run step by step, and sees whether its tests run: the commands that were detected, and how many tests pass reliably, fail or are flaky. If the check fails, they see which step failed and the end of its output, correct the commands, and run it again.

This is engine stage 1 (`prepare_environment`), which already exists and has been run on two real repositories, behind an API, a background worker and three screens.

### In scope

| Part | What |
|---|---|
| Database | `repositories` and `environments` tables |
| API | List, add, read, change and delete a repository; start a check; read the latest check |
| Background work | A Celery worker that runs the check; a scheduler that recovers checks whose worker died |
| Engine | A way for stage 1 to report which step it is on. Nothing else changes |
| Frontend | Repository list, add-repository form, repository page with the check's steps, results and failure state |
| Services | `worker` and `beat` added to Docker Compose |

### Not in scope, and where it goes

| Left out | Slice |
|---|---|
| Private repositories: stored credentials, connecting a hosting service, uploading an archive | P2b, straight after this |
| Starting a run from a repository | P3 |
| A live event stream. P2 refreshes the page's data every two seconds while a check runs | P3, where runs need it |
| The full log as a downloadable file. P2 keeps the end of the log in the database | P4, with object storage |
| The environment fixer agent, which proposes corrected commands | Later (ENG-40) |
| Approved task count and last run in the list | P3 and P5, when those exist |

### Tables

| Table | Fields |
|---|---|
| `repositories` | id, workspace, name, Git address, branch or tag or commit asked for, created by, created at |
| `environments` | id, repository, status, the commit it resolved to, Python version, install command, test command, whether each command was detected or given, image tag, current step, failed step, end of the log, counts of reliably passing, failing and flaky tests, the names of the failing and flaky tests, worker, heartbeat, attempts, queued, started and finished times |

One `environments` row per check. A repository's current environment is its newest row, so earlier checks are kept as history. Every row carries the workspace, like every table from here on.

Status of a check: `queued`, `running`, `ready`, `failed`.

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `GET /repositories` | The workspace's repositories, each with its latest check | Viewer |
| `POST /repositories` | Add one and queue its first check | Editor |
| `GET /repositories/{id}` | One repository with its latest check | Viewer |
| `PATCH /repositories/{id}` | Change its name, or the branch, tag or commit | Editor |
| `DELETE /repositories/{id}` | Remove it and its checks | Editor |
| `POST /repositories/{id}/check` | Queue a new check, optionally with an install command, test command or Python version | Editor |

A repository in another workspace gives the same 404 as one that does not exist.

### The Git address is untrusted input

The server clones whatever address a user gives, so the address is checked before anything is fetched:

- Only `https://` addresses. No `ssh`, `git://`, `file://` or local paths.
- The host must resolve to a public address. Loopback, private and link-local ranges are refused, so the server cannot be used to reach machines on its own network.
- No user name or password in the address. Credentials are P2b, stored encrypted, never in an address.
- Redirects are not followed at all, since one could lead to a host that was never checked. A repository that has moved must be added by its new address.
- The clone connects to the address that was checked, not to whatever the name resolves to a moment later.
- A clone has a time limit and a size limit.

A refused address is a validation error on the form, with the reason.

### Background work

- **Job:** `check_environment(environment_id)`. It claims the row with one conditional update from `queued` to `running`, so two workers cannot run the same check ([TDD.md](TDD.md), section 7.2).
- **Steps:** clone, detect, build, baseline. The engine reports each as it starts; the job writes it to the row, which is what the page shows. On failure, the step that was running is the failed step.
- **Heartbeat:** the job updates the row every few seconds. A scheduled task marks a check whose heartbeat has stopped as `queued` again, up to two retries, then `failed` with the reason "the worker stopped".
- **Time limit:** a check that runs past the limit is stopped and marked failed.
- **One check per repository at a time.** Asking for a check while one is queued or running returns that one.

### The worker needs Docker

The check builds an image and runs tests in containers, so the worker must reach a Docker daemon.

- **Locally,** the worker container is given the machine's Docker socket. Anything with that socket has root on the machine. This is acceptable on a developer's own computer and nowhere else, as [TDD.md](TDD.md), section 8.4 already says.
- **In production,** the worker is pointed at a separate sandbox host through `DOCKER_HOST`. P2 makes that a setting; setting up such a host is deployment work, not part of this slice.
- **Working copies need a shared folder.** The engine mounts a working copy into each test container by path. When the worker is itself a container, that path must be the same inside the worker and on the Docker host, so one folder (`SANDBOX_WORK_DIR`) is mounted into the worker at its own path.

The worker is also the first platform component that imports the engine, as the import rules allow. The API still does not.

### Frontend

| Screen | Shows |
|---|---|
| Repositories | A table: name, address, commit, check status, test counts, when last checked. The empty state from P1 gains its "Add repository" button |
| Add repository | Name, Git address, optional branch, tag or commit. Errors shown beside the field they concern |
| Repository | The four steps with the current one marked; when ready, the commands and Python version, the three counts, and the failing and flaky tests listed; when failed, the step that failed and the end of its output. A form to change the commands and run the check again. Delete, with confirmation |

While a check is queued or running, the repository page and the list refresh their data every two seconds, and stop when it finishes. A viewer sees everything and none of the controls that change anything.

### Tests

- Each route: the normal case, no session, a viewer attempting a change, and a repository in another workspace.
- Address rules: each refused form, including a host name that resolves to a private address.
- The job, with the engine replaced by a scripted stand-in: success stores the commands and counts; each kind of failure stores the failed step and the end of the log; a second worker cannot claim a claimed check; a stopped heartbeat is retried, then failed.
- One test of the job with the real engine and the local runner on a small repository made in a temporary folder, so the two are known to fit together without Docker.
- Frontend: the form's validation and error display, the steps for each status, the controls hidden from a viewer, and that refreshing stops when a check finishes.

### Done when

- With `docker compose up`, adding `https://github.com/pallets/itsdangerous` in the browser ends in a ready repository showing 297 reliably passing tests.
- Adding a repository whose tests cannot run ends in a failed check that names the step and shows the output, and correcting the test command and running again succeeds.
- CI passes.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose, in a browser.

| Checked | Result |
|---|---|
| Adding `https://github.com/pallets/itsdangerous` | Ready: 297 reliably passing, 0 failing, 0 flaky, at commit `672971d`. The same figures as the engine's own baseline |
| Adding `https://github.com/pallets/click` through the form | The steps advanced on the page without a reload; ready with 2,604 passing, 24 already failing, 0 flaky |
| An address on the server's own machine (`https://127.0.0.1/...`) | Refused, with the reason shown beside the address field |
| Checking again with a test command pointing at a missing folder | Failed in the baseline step, with pytest's "file or directory not found" in the output shown |
| Clearing that command and checking again | Ready again, with the same counts |
| A check queued while the worker was down | Picked up by the scheduler within a minute of the worker returning, and completed |
| The sandbox folder after each check | Empty |

Found while building, and fixed:

- **The worker crashed at start-up in its image.** Celery's Redis transport imports a library it does not declare, and the development environment had it by accident. Every test passed. It is now a declared dependency, the worker has a health check, and a CI job builds the images, starts every service and uses the product once.
- **"The newest check" was arbitrary for two checks made in one transaction,** because the database's default timestamp is the time the transaction began. The queue time is now set when a check is queued.
- **A branch other than the default could not be checked by name.** In a fresh clone it exists only as `origin/<name>`; both forms are now tried.

Details settled while building:

- **The worker clones, then hands the engine a local folder.** The clone is where the address rules are enforced, so it is the worker's, not the engine's. The engine's own clone step is then a fast local copy.
- **The engine's full record of the environment is stored** with each ready check, including the names of every reliably passing test. Runs (P3) need it to validate tasks. It is loaded only when asked for.
- **A worker that has lost its check cannot write a result.** Every update is conditional on the check still being this worker's, so a check taken back after a missed heartbeat is never overwritten by the worker that had it before.
- **The API does not fail when the queue is down.** The check is stored as queued and the scheduler sends it again.

Not done in P2, as planned: private repositories (P2b), the full log as a file (P4), the environment fixer agent. Also not done: removing old test images from the Docker host. Each check of a new commit or install command builds an image that is kept; a clean-up job is needed before this runs unattended for long.

## P2b. Private repositories

**Status:** built on 28 November 2026. One check remains, and it needs a real token: see "As built".

**When it is done:** an owner saves an access token for a Git host in Settings, an editor picks it when adding a repository, and the environment check clones the private repository with it. The token is encrypted in the database, is never shown again, and never reaches the code under test.

### In scope

| Part | What |
|---|---|
| Database | A `source_credentials` table; `repositories` gains an optional credential |
| Encryption | `utils/crypto.py`: authenticated encryption with a key from the environment, and key versions so the key can be changed |
| API | List, add, change and delete a credential; choose one for a repository |
| Worker | The clone uses the credential, for that one Git process only |
| Frontend | Settings gains its first real section, "Source control"; the add-repository form and repository page gain an "Access" choice |
| Admin command | Generate a key; re-encrypt every credential under the newest key |

### Not in scope, and where it goes

P2 listed three ways to reach a private repository. This slice builds one. An access token works with every Git host and needs nothing registered with a third party.

| Left out | Why | Slice |
|---|---|---|
| Connecting a hosting service (a GitHub App or OAuth), with a repository picker | Needs an application registered with each service, and a public address for it to call back | Its own slice after P6 |
| Uploading an archive | Needs object storage, which arrives with P4 | After P4 |
| SSH keys | P2 allows only https, and a token covers the same hosts | Not planned |
| Private packages during the image build | The build holds no credentials, by design (SEC-01, SEC-03) | Not planned; needs its own design |
| An audit entry for each use | The audit log does not exist yet. The credential records who created it and when it was last used | With the audit log |

### Tables

| Table | Fields |
|---|---|
| `source_credentials` | id, workspace, name (unique in the workspace), host, user name, encrypted secret, key version, created by, created at, secret changed at, last used at |
| `repositories` | gains `credential`, optional |

A credential that a repository uses cannot be deleted; the refusal names the repositories.

### Who may do what

| Action | Least role |
|---|---|
| See the names and hosts of credentials, to choose one | Editor |
| Add, rename, replace the secret of, or delete a credential | Owner |
| Choose or remove a repository's credential | Editor |
| See which credential a repository uses, by name | Viewer |

This follows the existing roles table ([TDD.md](TDD.md), section 8.2): credentials are settings, and settings are the owner's. An editor can use a credential on any repository the token can read on its host. That is what a shared credential is for, and it is why the form tells an owner to create a token with read-only access to the repositories intended.

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `GET /source-credentials` | Name, host, user name, dates, and how many repositories use each | Editor |
| `POST /source-credentials` | Save one | Owner |
| `PATCH /source-credentials/{id}` | Rename, or replace the secret or user name | Owner |
| `DELETE /source-credentials/{id}` | Remove one that no repository uses | Owner |
| `POST /repositories`, `PATCH /repositories/{id}` | Accept an optional `credential_id` | Editor |

No route returns a secret, in whole or in part (STG-11). The host of a credential cannot be changed; a different host is a different credential.

### Rules for a credential

- **Encrypted before it is stored.** AES-256-GCM with a key from the environment (`ENCRYPTION_KEYS`), never from the database. The ciphertext is tied to its own record and workspace, so one copied into another row does not decrypt.
- **Fail closed without a key.** If no key is configured, saving a credential is refused with a clear message. Nothing is ever stored unencrypted. The rest of the product works without one.
- **Key versions.** `ENCRYPTION_KEYS` holds one or more numbered keys. The highest number encrypts; any listed key decrypts. `task-factory-admin reencrypt-credentials` moves every record to the newest, after which the old key can be removed.
- **Decrypted only in the worker,** at the moment of cloning. The API encrypts and never decrypts; a test holds it to that.
- **Sent only to its own host.** A credential is saved for one host. It can be chosen only for an address on exactly that host, and that is checked again in the worker before the secret is decrypted. With redirects off and the connection pinned to the checked address (both from P2), the secret cannot be sent anywhere else.
- **Given to Git through the environment of that one process.** Never in the address, the command line, a configuration file or the working copy. A test searches the working copy and the command for the secret.
- **Never in output.** The secret is removed from anything Git prints before it is stored or logged, and is never written to a log line.
- **Never near code under test.** The working copy mounted into test containers contains no secret, and containers get no credential in their environment, as now.

The user name is optional. Most hosts accept any user name with a token; some need the account's.

### When the clone is refused

| Case | What the user sees |
|---|---|
| A private repository with no credential | The clone step fails, and the message suggests choosing a credential |
| The host rejects the credential, or it cannot read this repository | The clone step fails, naming the credential. A host does not say which of the two it was, so the message says both are possible |
| The credential's key is no longer configured | The clone step fails, saying the credential must be saved again |

### Frontend

| Screen | Change |
|---|---|
| Settings → Source control (owners) | A table of credentials: name, host, user name, repositories using it, last used. Add, rename, replace the secret, delete. The secret field is write-only, and a saved one is shown as "Saved", never as characters |
| Add repository | An "Access" choice: "Public" or a credential whose host matches the address typed. An owner gets a link to add one; an editor is told to ask an owner |
| Repository | Shows the credential's name. An editor can change it and check again |

### Tests

- Encryption: what is encrypted decrypts; a changed ciphertext, the wrong record and an unknown key version are all refused; the newest key is the one used.
- Each route: the normal case, no session, a role below the least role, and another workspace. A response never contains the secret. Saving without a key configured is refused. A credential in use cannot be deleted. A credential for another host cannot be chosen.
- The clone: the secret is in the Git process's environment and nowhere in the command or the working copy; a host mismatch is refused before decrypting; Git's output is stored with the secret removed.
- The job: a repository with a credential clones with it and records the use; each refusal in the table above stores its message.
- Frontend: the secret field never shows a saved value; the "Access" choice lists only matching hosts; controls are hidden below the least role.

### Done when

- With `docker compose up`, a private repository on a real host is added with a saved token and ends in a ready check. The same repository without the credential fails at the clone step with the message above.
- The database row holds no readable secret, and the worker's and API's logs do not contain it.
- CI passes, including the images job.

The first of these cannot be automated: the address rules refuse any host that is not on the public internet, so a real private repository and a real token are needed. The token is created and typed into the form by the user, not by the assistant.

### As built

Checked on 28 November 2026 with every service running from its image under Docker Compose. The token in every check below was a made-up value, not a real one.

| Checked | Result |
|---|---|
| Saving a credential in Settings | Saved. Neither the answer, the list, nor any later page contains the token |
| The database row | 55 bytes of ciphertext under key version 1; the token's text is not in it |
| A credential for `localhost` | Refused beside the host field: not on the public internet |
| A GitHub address that needs sign-in, with the made-up token | Failed in the clone step: "could not be cloned with the credential Made-up token", with Git's "Authentication failed". This is the evidence that Git was given the credential and the host rejected it |
| The same address with no credential | Failed in the clone step with Git's "could not read Username", and the suggestion to choose a credential. Nothing was offered to the host |
| `https://github.com/pallets/itsdangerous` added through the form with the credential chosen | Ready: 297 reliably passing. The credential's "last used" was set |
| The add-repository form | The Access list shows only credentials for the host of the address typed, and changes as the address changes |
| Every service's logs, the stored checks and the engine's records | The token appears in none of them |
| `task-factory-admin reencrypt-credentials` in the API's image | Ran: nothing to move, one credential already on the newest key |

**Not yet checked: a real private repository cloned with a real token.** The address rules refuse any host that is not on the public internet, so this cannot be done with a local server or automated in CI. It needs a read-only token for a private repository, created and typed into the form by the user. Everything up to the host accepting the token is covered above and by a test that runs real Git against the credential helper.

Found while building, and fixed:

- **The browser filled the token field with the member's account password.** Chrome took the user name and token fields for a sign-in form and filled in the saved email and password, which would have been saved as the token. Browsers ignore `autocomplete="off"` on fields that look like credentials. The fields now use the value browsers honour, with the attributes password managers honour, and a test holds them to it.
- **A clone failure showed its one sentence twice,** once as the reason and once as "the end of the output". The output is now shown only when it says more than the reason. This was true of P2 as well.
- **A CI assertion could not fail.** `! grep` never fails a step in a shell that stops on errors. The images job's checks that the token is absent now use `if`.

Details settled while building:

- **A credential that a repository uses cannot be deleted,** and the refusal names the repositories. The database enforces the same.
- **The worker checks the host before it decrypts,** so a record changed behind the API's back cannot send a token elsewhere, and the clone refuses a mismatch again.
- **A credential that cannot be decrypted fails the check.** The clone is never attempted without it.
- **The API has no code that decrypts.** A test scans the API's modules for a call to decrypt. The administrator's re-encryption command is the one exception, and it is not reachable through a route.
- **The token is not kept in the page's state.** It is read from the form when it is submitted, and the form is then cleared.
- **The images job in CI saves a credential,** which runs the encryption library as it is installed in the image, and checks that the token is in neither the answer nor the database row.

Not done in P2b, as planned: connecting a hosting service, uploading an archive, SSH keys, private packages during the build, and an audit entry for each use.

## P3. Runs

**Status:** built on 28 November 2026 and verified end to end with real runs; see "As built".

**When it is done:** a signed-in editor picks a repository whose environment check is ready, chooses how many tasks and of what kind, and starts a run. The run page shows the stage it is in, the counts as they change, each task with its result and the reason for a rejection, and a log of what happened. The run can be stopped, and what was already accepted is kept. If the worker dies, the run carries on from where it was.

This is engine stages 2 to 6, which exist and have been run on two real repositories, behind an API, a background job and three screens.

### In scope

| Part | What |
|---|---|
| Database | `runs`, `tasks` and `run_events` tables |
| API | Start, list, read and stop a run; read its events after a given number |
| Background work | One job that runs a whole run, reports progress, can be stopped, and can be resumed; the scheduler recovers runs as it does checks |
| Engine | Three small additions, listed below. The pipeline and the checks do not change |
| Frontend | Runs list, new-run form, run page |
| Services | The worker is given the model settings |

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| A page for one task: requirement, patch, tests, evidence; download | The next slice. P3 stores everything that page needs | P4 |
| Approving, rejecting and editing tasks | | P5 |
| Choosing the model per run, and model keys saved per workspace | Model settings come from the server's environment, as the engine's do now. The run records which models it used | P6 (STG-02) |
| Generation defaults per workspace | The form's defaults are the engine's | P6 (STG-04) |
| Choosing areas of the codebase | The areas are only known once the run has mapped the repository | Later |
| Building several tasks of one run at once | See "One job per run" below | Later |
| Spending limit and cost | Token counts are recorded; prices are not configured, so cost is shown as unknown, never estimated | Phase 3 (RUN-07) |
| Notifications when a run finishes | | P6 |

### Tables

| Table | Fields |
|---|---|
| `runs` | id, workspace, repository, the environment check it uses, status, stage, settings, counts (requested, proposed, dropped as duplicate, dropped as invalid, accepted, rejected), the titles that were dropped, the models used, token counts, error and the stage it failed in, worker, heartbeat, attempts, started by, stop requested by and when, queued, started and finished times |
| `tasks` | id, workspace, run, repository, position, title, type, size, area, summary, target files, status, attempts, why each attempt failed, the reason for rejection, each check's result and detail, files and lines changed, duration, and for an accepted task the package: requirement, patch, tests and evidence |
| `run_events` | id, workspace, run, number, kind, message, data, time. (run, number) is unique |

Status of a run: `queued`, `running`, `stopping`, `completed`, `failed`, `stopped`. Status of a task: `pending`, `building`, `accepted`, `rejected`, `skipped` (the run was stopped before reaching it).

**The package is stored with the task, in the database.** A package is a few kilobytes of text. Storing it when the task is accepted means nothing accepted can be lost with a worker's disk, and P4's task page needs no second store to read it. It is loaded only when asked for. Whether exports later go to object storage is P4's decision.

**A run is tied to one environment check.** It uses that check's commit, commands, image and list of reliably passing tests, so every task in the run is judged against the same baseline. The check must be ready, and must be the repository's newest.

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `GET /runs` | The workspace's runs, newest first; filter by repository and status | Viewer |
| `POST /runs` | Start a run | Editor |
| `GET /runs/{id}` | One run with its counts and its tasks | Viewer |
| `POST /runs/{id}/stop` | Ask a run to stop | Editor |
| `GET /runs/{id}/events?after=N` | The run's events numbered above N | Viewer |

Starting a run takes: repository, task count (1 to 20), task types, sizes, repair attempts (0 to 5), test runs per task (1 to 5), and whether each of the two advisory checks is on. The six hard checks are not settings and cannot be switched off.

Refused, with the reason: a repository whose newest check is not ready; a repository that already has a run queued or running. Deleting a repository is refused while it has a run in progress, and otherwise removes its runs and tasks with it; the confirmation says so.

### One job per run

One job, `generate_run(run_id)`, does the whole run, one task after another. The technical design sketched a job per task so that several could be built at once. That is deferred: each task needs its own working copy and its own containers, the engine has only been verified one task at a time, and a development machine runs one job at a time anyway. Tasks are separate records with their own status, so building them in parallel later changes the job, not the data.

- **Claimed and guarded as checks are.** One conditional update takes the run; every later write is conditional on the run still being this worker's; a heartbeat shows it is alive.
- **Progress is stored as it happens.** After proposing, each kept proposal is a `pending` task row. Each task is written when it finishes, with its package if accepted.
- **Resumed, not restarted.** A run whose worker died is queued again. The new worker finds the proposals already stored, does not ask the designer again, and builds the tasks still pending. A task that was half built is built again from the start. After three starts the run is failed, keeping what was accepted.
- **Stopping is cooperative.** Stopping a queued run ends it at once. Stopping a running one marks it `stopping`; the job sees this between attempts and between tasks, marks the tasks it never reached as skipped, and ends as `stopped`. A task under test is allowed to finish its current test run first, which can take a few minutes.
- **A run that cannot start says why and costs nothing** (RUN-06). Missing model settings, a failed clone or a missing image fail the run before any model request.
- **One task failing never fails the run.** A model error or a rejected task is that task's result.
- **A time limit** ends a run that goes on too long, as failed, keeping what was accepted.

### The engine's three additions

| Addition | Why |
|---|---|
| Restore a stored environment: check out the recorded commit and make sure its image exists, without measuring the baseline again | The baseline was measured by the check. Measuring it again would add minutes to every run and could disagree with what the repository page shows |
| Allowed types and sizes for proposals. The designer is told them, and a proposal outside them is dropped as invalid by plain code | RUN-01. The model is asked; code decides |
| Two callbacks on building a task: "an attempt finished" and "should I stop?" | Progress per attempt, and stopping between attempts |

None of them knows about users, workspaces or databases, and the command line keeps working as it does.

### Progress on the page

The run page reads `GET /runs/{id}` and the events after the last number it has, every two seconds while the run is in progress, and stops when it ends. The technical design describes a pushed stream (server-sent events fed from Redis). That is deferred: a step in a run takes from tens of seconds to minutes, so a two-second poll shows the same thing with far less machinery, and it is what P2 already does. Events are numbered and stored, which is exactly what a pushed stream would need, so adding one later changes how they are delivered and nothing else.

Events: run started, stage started, proposals selected (with the counts and what was dropped), task started, attempt finished (with the checks that failed), task accepted, task rejected, run completed, failed or stopped.

### Models and what is sent to them

- The worker reads the model settings from its environment (`REASONING_*`, `NON_REASONING_*`), as the command line does. The API never has them.
- A run records the model name per role and the token counts the client reported. It does not record endpoints or keys.
- What is sent is what the engine already sends: the repository map, the files a task targets, an example test, and test output on a repair attempt ([TDD.md](TDD.md), section 8.5). The new-run form says so before the run is started.
- A private repository is cloned with its credential exactly as in a check, and the same rules hold.

### Frontend

| Screen | Shows |
|---|---|
| Runs | A table: repository, started, by whom, status, accepted of requested, duration. Filters for repository and status. "New run" for editors |
| New run | Repository (only those with a ready check), task count, types, sizes, repair attempts, test runs per task, the two advisory checks. Reached from the Runs page and from a ready repository's page |
| Run | The stages with the current one marked; the counts: proposed, dropped as duplicate, dropped as invalid, accepted, rejected, remaining; the spread of accepted tasks by type, size and area; each task with its status, attempts and rejection reason; the event log; "Stop run" with confirmation |

A task in the table is not a link yet: its page is P4. A viewer sees everything and none of the controls.

### Tests

- Each route: the normal case, no session, a viewer attempting a change, another workspace.
- Starting: each refusal above; the settings are stored as given; the job is sent after the commit.
- The job, with scripted models and the local runner on a small repository in a temporary folder: a run to completion stores tasks, packages, counts and events in order; a rejected task carries its reason; a model failure in one task does not stop the next; stopping keeps accepted tasks and skips the rest; a resumed run does not propose again and does not rebuild finished tasks; a run that cannot start fails without a model request; a second worker cannot claim a claimed run; a worker that lost its run cannot write to it.
- The engine's additions, each with its own tests, including that a proposal of a type that was not allowed is dropped.
- Frontend: the form's limits and defaults, the run page for each status, counts and task reasons, the stop confirmation, controls hidden from a viewer, and that refreshing stops when the run ends.

### Done when

- With `docker compose up`, a run of three tasks on `https://github.com/pallets/itsdangerous` started in the browser reaches `completed`, with each task accepted or rejected with a reason, and the counts on the page matching the tasks listed.
- Stopping a run part-way keeps the tasks already accepted.
- Stopping the worker during a run and starting it again continues the run without proposing again.
- CI passes.

The first three need a real model, so they use the model settings in `.env` and cost real model usage: about what the engine's three-task runs on the same repository cost before.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose, against a real model, on `https://github.com/pallets/itsdangerous` at commit `672971d`. Four real runs were made.

| Checked | Result |
|---|---|
| A run of three tasks started from the form in the browser | Completed in 1 min 44 s. 5 proposed, 3 kept, 3 accepted, each on the first attempt: one behaviour change, one feature, one bug fix. The page showed each stage, task and event as it happened, without a reload, and stopped refreshing at the end |
| The three packages, taken out of the database and given to `task-factory validate` | Valid: every one of the six hard checks passed again on each, with no model involved. The stored package is a working package |
| Stopping a run as its first task was accepted | Ended as stopped with 2 accepted and 1 not reached. The second task was already under test when the stop arrived, so it finished and was kept, as designed |
| Killing the worker while it built the second task, then starting it again | The scheduler sent the run again after about a minute and a half. It did not propose again, kept the first task as it was, built the other two, and completed with 3 accepted. The designer was asked once in all |
| A repair | In one run a first attempt failed `new_tests_fail_without_patch`; the page showed the failed check, and the second attempt was accepted |
| Which service holds what | The model key is in the worker only: not in the API, the scheduler or the frontend |
| The model key, in every service's log and in a dump of the database | Not present |
| The model endpoint, in the database | Not present |
| The sandbox folder after the runs | Empty |

Found while building, and fixed:

- **A run could not resume after its worker was killed.** The first real kill test failed: the killed worker had left its work folder behind, and the resumed run's clone was refused because the destination existed. The scripted test had passed, because its simulated death still ran the clean-up that a killed process never runs. A job now clears its own work folder before it starts, and the test leaves the folder behind by hand. The same was true of environment checks since P2 and is fixed there too.
- **The worker's log named the model endpoint on every request.** The HTTP client logs each request with its address. That logger is now quiet; a run's events say what was asked.
- **A clone failure showed where the server keeps its working copies.** Git names the destination folder in some messages, and the message is shown on the page. The folder is now masked in Git's output.
- **The repositories page still said a repository must be public.** Left over from before P2b.

Details settled while building:

- **Every write to a run goes through one place** that first checks the run is still this worker's, in the same transaction. A worker that lost its run gets an error at its next write and stops, so it cannot record a result over the worker that has the run now.
- **The API's copies of the engine's values are checked.** The API may not import the engine, so task types, sizes and the form's defaults are repeated in it. A test that may import both fails if they differ, and also checks that a run has no setting named after a hard check.
- **A run names its models and never where they are.** The response is built field by field, so an endpoint could not reach it even if one were stored.
- **Counts that are not known are shown as unknown.** Before the designer answers, "proposed" is a dash, not zero. Token counts a model did not report are "Not reported". Cost is not shown at all.
- **The scheduler holds no keys.** It only puts job names on the queue, so it is given neither the encryption key nor the model key.
- **A repository with a run in progress cannot be removed.**

Not done in P3, as planned: the task page and download (P4), review (P5), a model choice per run and saved model keys (P6), choosing areas, building tasks in parallel, a pushed event stream, spending limits and notifications. Also not done:

- **A check started during a run waits for it.** The development setup runs one job at a time. Raising the worker's concurrency is a deployment setting.
- **Usage of a task that was being built when a worker died is not counted.** The run records usage when a task is decided, so requests made for the unfinished task before the kill are missing from the totals. In the kill test above this was one author request.
- **A queued job is sent to the queue again every two minutes while it waits,** for checks as well as runs. Each extra copy finds the work already claimed and does nothing, but a long wait leaves many copies in the queue.
- **The first start of one run spent 79 seconds preparing,** against 2 seconds for the others. The cause was not investigated.

## P4. Tasks

**Status:** built on 28 November 2026 and verified end to end; see "As built".

**When it is done:** a signed-in member opens any task a run produced and reads its requirement, reference patch, new tests, every check with its result, its attempts and how to reproduce it. A library lists every accepted task across runs and repositories, with filters and search. An editor downloads one task, or a selection, as packages that pass `task-factory validate` as they are.

P3 already stores each accepted task's whole package. This slice reads it, shows it and hands it out. Nothing is generated or validated here.

### In scope

| Part | What |
|---|---|
| Database | One addition: the end of the test output of a rejected task's last attempt |
| API | List tasks with filters, search and paging; read one task in full; download one package; download a selection |
| Worker | Stores that test output when a task is rejected |
| Shared code | `utils/task_package.py`: read a stored package, and build a zip from one or many |
| Frontend | Task library, task page, links from the run page |

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| Approving, rejecting, editing, revisions, review queue | | P5 |
| "Only approved tasks are exported" (TSK-08) | There is no review status until P5. Until then an editor may export any accepted task | P5 |
| SWE-bench style records (TSK-09) | It can be built from the stored package, but it should not be offered until a record has been run through the real SWE-bench tooling. Our test names come from the JUnit report and may not be the form that tooling expects | Its own small slice, P4b |
| Object storage, and an `exports` table | See "No object storage" below | When something needs it |
| Search across requirements, test names and file paths (SRC-01) | P4 searches titles | P6 |
| Syntax colouring of code | Patches are coloured by added and removed lines; code is otherwise plain | Later |
| Which task sets and evaluations use a task (TSK-10) | Those do not exist yet | Phase 3 |

### No object storage

The technical design keeps patches, tests and exports as files in object storage, with an `exports` record for each. P3 put the package in the database instead, and that changes what is needed here:

- A download is built from the stored package when it is asked for, in memory, and sent. One package is a few kilobytes to a few hundred; a selection is capped at 200 tasks.
- Nothing is kept afterwards, so there is no file to store, expire or clean up, and no second service to run.

This stays right until something is too large for a request (a full run log, a dataset of thousands of tasks) or must be kept (a frozen task set). Those are later slices, and the decision is theirs.

The cost: there is no record of who exported what. The API logs each export (who, how many tasks, no content); the audit log, when it exists, takes over.

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `GET /tasks` | Tasks, newest first. Filters: repository, run, type, size, status (accepted by default). Search by title. Paged, with the total | Viewer |
| `GET /tasks/{id}` | One task in full | Viewer |
| `GET /tasks/{id}/package` | The task's package as a zip | Editor |
| `POST /tasks/export` | The packages of up to 200 chosen tasks, as one zip | Editor |

A viewer reads everything on the page, the patch included, and cannot download. This follows the roles table ([TDD.md](TDD.md), section 8.2): export is for owners and editors, and for viewers only by a setting that does not exist yet.

A task in another workspace gives the same 404 as one that does not exist. In an export, one task id that is not an accepted task of this workspace refuses the whole request: a download never silently leaves something out.

### What the task page shows

For an accepted task, everything comes from its stored package, which is what will be downloaded:

| Section | From |
|---|---|
| Title, type, size, area, repository, run, base commit | The task record |
| Requirement | `instruction.md` |
| Reference patch | `solution/patch.diff` |
| The planted defect, for a bug-fix task, with a line saying the task starts from the code with this applied | `setup/bug.diff` |
| New tests, each file with its path | `tests/` |
| Which new tests fail before the change and pass after, and which pass either way | `evidence.json` |
| The six checks that decided, then the advisory checks that were run, each with its result and its sentence of detail | `evidence.json` |
| Attempts, and what was wrong with each failed one | `evidence.json` |
| How to reproduce: Python version, install command, test command, the commands that were run | `evidence.json` |
| Models used, by name | `evidence.json` |

For a rejected task there is no package. Its page shows the proposal, each attempt's failures, the checks of the last attempt with their detail, and the end of that attempt's test output (new in this slice; rejected tasks from before it have none, and the page says so).

### Model-written content is untrusted

The requirement, the patch and the tests were written by a model, about a repository the server does not control. They are shown as data:

- **The requirement is Markdown, rendered without any HTML in it.** Tags in the text are shown as text.
- **Images in it are not loaded.** An image address would make the reader's browser call a server the model chose. It is shown as a link with its text instead.
- **Links are plain links** that open nothing by themselves, marked so the destination learns nothing about where the click came from.
- **Patches and tests are text in a code box.** Nothing in them is interpreted.

### Downloads

- **A zip of the stored files, unchanged.** Byte for byte what the engine would have written to disk, so `task-factory validate` accepts an unpacked download as it is.
- **The same task downloads as the same bytes every time.** Fixed timestamps and file order, so two downloads can be compared.
- **Paths are checked again when the zip is built.** A path that is absolute or contains `..` refuses the download: a zip must not be able to write outside the folder it is unpacked in.
- **One task:** `<task id>.zip`, the files at the top. **A selection:** one zip with a folder per task, named `<repository>/<run date>-<task id>` so that tasks from different runs cannot collide.
- **A package is refused if it does not hold the files a package must.** Fail closed: a damaged record is an error, not a partial download.

### Frontend

| Screen | Shows |
|---|---|
| Tasks | A table of accepted tasks: title, repository, type, size, area, attempts, when. Filters for repository, type and size; a search box for titles; pages. For editors: a checkbox per row, "select all on this page", and "Download selected" |
| Task | The sections above, with "Download package" for editors. Links to its run and repository |
| Run | Each task's title becomes a link to its page |

The Tasks page lists accepted tasks. Rejected ones are reached from their run, where their reason already is.

### Tests

- Each route: the normal case, no session, a viewer attempting a download, another workspace.
- The list: each filter, the search, paging and the total; rejected tasks only when asked for; a task's package is never in a list response.
- The task page's data: every section for a feature task and a bug-fix task; a rejected task with and without stored output; a damaged package is an error.
- Downloads: the zip holds exactly the stored files; two downloads are identical; an unsafe path is refused; an export with one bad id is refused whole; the cap.
- One test unpacks a download of a real accepted task (built by the engine with the local runner) and re-validates it with the engine, so the claim "a download is a valid package" is tested, not assumed.
- Frontend: the requirement's Markdown shows tags as text and does not load images; a patch's added and removed lines are told apart by a mark as well as by colour; filters and search ask the API again; selection and download; controls hidden from a viewer.

### Done when

- With `docker compose up`, a task from a real run opens in the browser and shows its requirement, patch, tests, checks and attempts.
- Its package, downloaded in the browser and unpacked, passes `task-factory validate`.
- A selection of tasks from two runs downloads as one zip, and each folder in it passes `task-factory validate`.
- CI passes.

None of this needs a model: the tasks from P3's runs are enough.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose, on the nine tasks accepted by P3's real runs on `pallets/itsdangerous`. No model was used.

| Checked | Result |
|---|---|
| The task library in the browser | All nine accepted tasks, newest first. Searching titles for "serializer" gave five; adding the type filter "Feature" gave two |
| A bug-fix task's page | The requirement rendered from its Markdown; the planted defect and the reference patch as coloured patches; the new test file; the three tests that fail before the fix and the one that passes either way; all six deciding checks and both advisory checks with their detail; attempts; base commit, commands and models |
| That task's package, fetched through the frontend | A zip of its six stored files, sent as `application/zip` to be saved, with its type not to be guessed. Unpacked, `task-factory validate` passed every check |
| The same package fetched twice | Identical bytes |
| Four tasks from three runs, as one download | One zip with a folder per task under `itsdangerous/`. Every folder passed `task-factory validate` |
| The run page | Each decided task links to its page |

Not checked in a browser: clicking the download buttons (the downloads above were fetched with the same requests the buttons make), and a rejected task's page, because P3's runs rejected nothing. Both are covered by tests.

Found while building, and fixed:

- **A package could be refused on its page and still be handed out.** Evidence that could not be read made the page an error, while the download, which did not read the evidence, succeeded. Both now go through one check, so a package is usable in both places or in neither.

Details settled while building:

- **Reading and zipping packages is in `utils/task_package.py`,** which imports nothing else of the product. The API uses it; the engine is not involved, and the API still does not import the engine.
- **A download is tested as a package, not assumed to be one.** A worker test accepts a task with the real engine, zips its stored package as the API does, unpacks it, and re-validates it.
- **A task's page is built field by field from the stored evidence.** The evidence also holds settings, each check's data and the names of every existing test; none of those has a place in the response.
- **A check that is not marked advisory is shown as one that decides.** Fail closed.
- **The requirement is rendered by `react-markdown`,** which does not interpret HTML. Images are replaced by a link that says the image was not loaded. Tables are shown as plain text for now.
- **A download's file name is taken from the API only if it is a plain file name.**
- **Search matches every word typed, in the title, in any order.** `%` and `_` match themselves.

Not done in P4, as planned: review, SWE-bench style export (P4b), search beyond titles, syntax colouring, and an `exports` record. Also not done: a rejected task from before this slice has no stored test output, and its page says so.

## P5. Review

**Status:** built on 28 November 2026 and verified end to end; see "As built".

**When it is done:** an editor reads an accepted task and approves it, or rejects it with a note saying why. A review page presents the tasks awaiting review one after another. The library shows and filters by review status, and only approved tasks can be downloaded.

The checks decide whether a task is *valid*. Review decides whether a valid task is *wanted*: realistic, clearly worded, worth someone's time. A reviewer cannot make an invalid task valid; a task the checks rejected has no review status and never gets one.

### Two slices, not one

The roadmap's P5 is "approve, reject, edit, and see history". Editing is the larger half: an edit must be validated again by a background job, and it brings revisions, comparison and restoring. I recommend building it as its own slice, P5b, straight after this one, so that each is small enough to verify properly.

P5 puts the data in the shape P5b needs, so nothing is reshaped later: every accepted task gets a first revision now, and a review decision is recorded against a revision.

### In scope

| Part | What |
|---|---|
| Database | `task_revisions` and `task_reviews` tables; a task's review status and current revision. The package moves from the task to its revision |
| API | Approve; reject with a note; review status in the list and on the task; the oldest tasks awaiting review; downloads limited to approved tasks |
| Worker | An accepted task is stored as revision 1, awaiting review |
| Frontend | A review bar on the task page; the Review page; review status in the library, with a filter |

### Not in scope, and where it goes

| Left out | Slice |
|---|---|
| Editing a task, validating the edit again, revision history, comparing and restoring revisions (TSK-03, TSK-04, TSK-05) | P5b |
| A workspace setting that lets unapproved tasks be exported (TSK-08's "unless the workspace allows otherwise") | P6, with the other settings. Until then the rule has no exception |
| Notifying someone that tasks await review | P6 |
| Assigning tasks to reviewers, or requiring a second reviewer | Not planned |

### Tables

| Table | Fields |
|---|---|
| `task_revisions` | id, workspace, task, number, origin (`generated` now; `edit` and `restore` in P5b), the package, created by (none for a generated one), created at. (task, number) is unique. Never changed after it is written |
| `task_reviews` | id, workspace, task, revision, decision (`approved` or `rejected`), note, who, when. Only ever added to |
| `tasks` | gains `current_revision` and `review_status` (`awaiting`, `approved`, `rejected`; empty for a task the checks did not accept). Loses `package` |

**A review decision belongs to a revision.** A task's review status is the latest decision on its current revision, or `awaiting` if there is none. It is stored on the task as well, because the library filters by it; both are written in one transaction.

**Existing tasks are carried over by the migration:** each accepted task's package becomes its revision 1, and its review status becomes `awaiting`.

### Two things called "rejected"

A task can be rejected by the checks, or rejected by a reviewer. They are different facts, and the screens never show a bare "Rejected" for either:

| What happened | Shown as |
|---|---|
| The checks did not accept it | "Rejected by the checks" |
| A reviewer turned it down | "Rejected in review" |

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `POST /tasks/{id}/approve` | Approve the task's current revision | Editor |
| `POST /tasks/{id}/reject` | Reject it, with a note | Editor |
| `GET /tasks` | Gains a review status filter and "oldest first", which together are the review queue | Viewer |
| `GET /tasks/{id}` | Gains the review status, the latest decision (who, when, note), and every earlier decision | Viewer |
| `GET /tasks/{id}/package`, `POST /tasks/export` | Now refuse a task that is not approved | Editor |

Rules:

- **The request names the revision it is about.** If that is no longer the task's current revision, the request is refused: nobody approves something they did not read. This is what makes review safe once P5b lets a task change.
- **A note is required to reject,** and is optional when approving.
- **A decision can be changed** by deciding again. Every decision is kept, with who made it and when.
- **Only a task the checks accepted can be reviewed.**
- **An export with one unapproved task is refused whole,** saying how many are not approved. As before, a download never silently leaves a task out.

Anyone with the editor role may review any task, including one from a run they started. Whether that should be restricted is a question for when there are teams using it.

### Frontend

| Screen | Change |
|---|---|
| Task | A review bar under the title: the status; for editors, "Approve" and "Reject" (which opens a box for the note); who decided, when, and their note; earlier decisions. "Download package" is offered only for an approved task, and otherwise the page says why not |
| Review | The tasks awaiting review, oldest first, one at a time: the whole task as on its own page, with "Approve", "Reject", and "Skip", and how many remain. When none remain, it says so |
| Tasks | A "Review" column and filter. Only approved tasks can be ticked for download; the others say why |

A viewer sees every status and note and none of the controls.

### Tests

- Approve and reject: the normal case, no session, a viewer, another workspace; a note is required to reject; a stale revision is refused; a task the checks rejected cannot be reviewed; changing a decision keeps both.
- The migration: an accepted task from before it has revision 1 holding its package, and awaits review.
- The worker: an accepted task is written with revision 1 and `awaiting`; a rejected one has neither.
- The list: the review filter, oldest first, and the status of each task.
- Downloads: an approved task downloads as before, byte for byte; an unapproved one is refused; a selection with one unapproved task is refused whole.
- Frontend: the review bar for each status and role; the note required to reject; the queue moving on after a decision and after a skip, and its empty state; what can be ticked in the library.

### Done when

- With `docker compose up`, the nine tasks from P3's runs appear on the Review page awaiting review.
- Approving one in the browser makes it downloadable, and its package still passes `task-factory validate`.
- Rejecting one needs a note, and the note is shown on the task with who wrote it.
- A download that includes an unapproved task is refused.
- CI passes.

None of this needs a model.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose, on the nine tasks accepted by P3's real runs. No model was used.

| Checked | Result |
|---|---|
| The migration, on the real database | All nine accepted tasks got revision 1 and await review; the three tasks the runs never reached got neither. Each task's package was compared before and after: identical |
| The Review page in the browser | The nine tasks, oldest first, one at a time, each shown as on its own page |
| Approving the first | Shown as approved, with who and when; "Download package" appeared; "Next task" moved on |
| Rejecting the second with no note | Not sent: the note is required |
| Rejecting it with a note | Shown as "Rejected in review", with the note and its author |
| The approved task's package, fetched through the frontend | Downloaded; unpacked, `task-factory validate` passed every check |
| A task awaiting review, and the one rejected in review | Each refused, saying which of the two it is |
| A selection of the approved task and one awaiting review | Refused whole: "1 of the chosen tasks is not approved" |
| The library | A review status on every task and a filter for it; only the approved task can be ticked |

Found while building, and fixed:

- **The Review page's count did not change as tasks were decided.** It read "1 of 9 awaiting review" beside a task that had just been approved. It now says how many still wait, and counts down.

Details settled while building:

- **A task points at its current revision by number,** not by a second foreign key, so the two tables do not refer to each other in a circle. The package is read through the revision.
- **Revisions are added in one place** (`dal/revisions.py`), which numbers them and sets the task to await review. The worker uses it now; an edit will use it in P5b.
- **The migration that moves the packages is tested on data.** The schema test proves the tables are right and says nothing about rows that were there before. A second test builds a database as P4 left it, with tasks in every state, runs the migration, and checks each row; another checks the way back.
- **A decision locks the task while it is checked and recorded,** so the revision it names is the one it is recorded against.
- **The checks' verdict and the reviewer's are never worded the same.** "Rejected by the checks" and "Rejected in review", on every screen.
- **A decided task stays on the Review page until the reviewer moves on,** so they see what they did before the next one appears.

Not done in P5, as planned: editing, re-validating an edit, revision history, comparing and restoring (P5b); a workspace setting to allow unapproved exports; notifications. Also not done: the Review page reads up to 100 waiting tasks at a time and asks again for more at the end.

## P5b. Editing a task

**Status:** built on 28 November 2026 and verified end to end; see "As built".

**When it is done:** an editor changes a task's requirement, reference patch or tests and submits the edit. A background job validates it with the same six checks that accepted the original. If it passes, it becomes the task's next revision and awaits review again; if it does not, the task is unchanged and the editor sees which checks failed and why. Every revision can be opened, compared with another, and restored.

An edit is held to exactly the standard a generated task is: the checks decide, not the person. Nobody can edit a task into being valid by saying so.

### In scope

| Part | What |
|---|---|
| Database | A `task_edits` table |
| API | Submit an edit; read an edit and its result; list revisions; read one; compare two; restore one |
| Worker | A job that validates an edit; the scheduler recovers it like the others |
| Engine | One addition: a package can record where it came from |
| Frontend | An edit page; the edit's progress and result on the task page; a history section; a revision page with comparison and restore |

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| Adding, removing or renaming test files | The edit page changes the content of the files a task has. A different set of files needs its own rules | Later |
| Editing the planted defect of a bug-fix task | Changing the defect changes what the task is. It would be a new task | Not planned |
| Running blind solve again on an edit | It needs a model, so an edit would cost model usage and need model settings. See "What validating an edit runs" | Later, as a choice |
| Editing the patch as files instead of as a diff | See "Editing a patch" | Later |
| Two people editing one task at once, with merging | One edit at a time; the second is refused | Not planned |

### An edit is not a revision until it passes

P5 made revisions things that are never changed and are always valid. That stays true:

- A submitted edit is a row in `task_edits`, with the content that was submitted and the state of its validation.
- If it passes, the job adds a revision from it, through the same code a run uses, and the task awaits review.
- If it fails, it stays an edit, with the checks that failed and the end of the test output. It never becomes a revision.

So every revision that exists passed the checks, and the requirement "a revision that never passed validation cannot be restored" (TSK-05) holds by construction: there is no such revision.

### Tables

| Table | Fields |
|---|---|
| `task_edits` | id, workspace, task, the revision it was based on, the submitted requirement, patch and test files, status, each check's result, the end of the test output, an error if the job could not run, the revision it became, who submitted it and when, and the worker, heartbeat and attempts every job has |

Status of an edit: `queued`, `running`, `valid` (it became a revision), `invalid` (a check failed), `failed` (it could not be validated: the clone was refused, say).

### Routes

All under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `POST /tasks/{id}/edits` | Submit an edit of the task's current revision | Editor |
| `GET /tasks/{id}/edits` | The task's edits, newest first, with their state | Viewer |
| `GET /tasks/{id}/edits/{edit}` | One edit: what was submitted, each check's result, the output | Viewer |
| `GET /tasks/{id}/revisions` | Every revision: number, where it came from, who, when, and how its review ended | Viewer |
| `GET /tasks/{id}/revisions/{n}` | One revision in full, as the task page shows the current one | Viewer |
| `GET /tasks/{id}/revisions/{n}/compare?with=m` | What differs between two revisions, file by file | Viewer |
| `POST /tasks/{id}/revisions/{n}/restore` | Make an earlier revision the current one again, as a new revision | Editor |

Rules:

- **An edit names the revision it changes,** and is refused if that is no longer current.
- **One edit at a time per task.** A second is refused while one is queued or running, and so is a restore.
- **An edit must change something,** and may change only the requirement, the reference patch, and the content of the test files the task already has.
- **A task the checks rejected cannot be edited.** It has no revision to edit.
- **Restoring copies a revision exactly,** so it needs no validation: the same package passed against the same commit. The copy is a new revision and awaits review.

### What validating an edit runs

The job checks out the repository at the task's base commit, restores the environment the task's run used (as a run does), and gives the edited requirement, patch and tests to the engine's `validate_patch`: the function that validates a candidate in a run and a package under `task-factory validate`. The same six hard checks, the same number of test runs as the original run.

| Check | On an edit |
|---|---|
| The six hard checks | Run. They decide |
| Partial patch (advisory) | Run, if the task's run had it on. It needs no model |
| Blind solve (advisory) | **Not run.** It needs a model. It is absent from the new revision's evidence, never shown as passed, and the page says an edited revision has no blind solve |

An edit therefore costs no model usage and works on a server with no model settings.

The new revision's package is built by the engine exactly as a run's is. Its evidence gains a short record of where it came from: that it was edited, from which revision. It names no person, as a package holds nothing private.

### Editing a patch

The reference patch is edited as text, in the unified diff form it is stored and shown in. That is honest and exact, and it is awkward: a hand-edited diff with a wrong line count does not apply. When it does not, the edit fails `patch_applies`, the first check, in seconds, with Git's message. Editing the changed files and having the diff made for the editor is the better tool, and is a later slice.

### Frontend

| Screen | Change |
|---|---|
| Task | "Edit" for editors. While an edit is being validated: a banner with its progress, refreshed as it goes. When one fails: which checks failed, each with its detail, the end of the test output, and "Edit again", which opens the edit page with what was submitted. A "History" section: each revision with where it came from, who, when and how its review ended |
| Edit task | The requirement, the reference patch and each test file, each in its own box. For a bug-fix task, the planted defect shown and not editable. A reminder that an approved task awaits review again after an edit. "Validate and save" |
| Revision | One revision, as the task page shows the current one, marked as not current if it is not. "Compare with" another revision: what was added and removed, file by file. "Restore" for editors |

A viewer sees edits, revisions and comparisons, and none of the controls.

### Tests

- Each route: the normal case, no session, a viewer attempting a change, another workspace.
- Submitting: a stale revision, a second edit while one runs, nothing changed, a test file that is not the task's, a task the checks rejected; the job is sent after the commit.
- The job, with the real engine and the local runner on a small repository: a valid edit becomes the next revision, with its package, and the task awaits review; an edit whose tests no longer fail without the patch is invalid, names the check, and leaves the task as it was; a patch that does not apply fails the first check; a second worker cannot claim it; a worker that lost it cannot write; a killed worker's leftover folder does not stop the retry; blind solve is absent from the new evidence.
- A revision made from an edit, downloaded and unpacked, passes the engine's re-validation.
- Restore: the new revision's package equals the old one's; refused while an edit runs.
- Compare: added and removed lines per file; files that are the same are not listed.
- Frontend: the edit page's boxes and what is not editable; the progress banner and each result; "Edit again" carrying the content over; history, comparison and restore; controls hidden from a viewer.

### Done when

- With `docker compose up`, a task's requirement is changed in the browser and the edit passes: the task shows revision 2, awaiting review, and its history shows both.
- That revision, approved and downloaded, passes `task-factory validate`.
- An edit that weakens the tests so they pass without the patch is refused, naming `new_tests_fail_without_patch`, and the task is unchanged.
- Revision 1 is restored as revision 3, and its package is identical to revision 1's.
- CI passes.

None of this needs a model. It does need Docker, to run the tests of the edited task.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose, on a bug-fix task accepted by one of P3's real runs on `pallets/itsdangerous`. The worker ran the task's tests in Docker. No model was used.

| Checked | Result |
|---|---|
| The edit page | The requirement, the reference patch and the test file each in a box; the planted defect shown and not editable; what an edit does stated above the form |
| A sentence added to the requirement, submitted in the browser | The task page showed "An edit is being validated" and stayed approved at revision 1. Under a minute later, without a reload, it showed revision 2 awaiting review, with the earlier approval kept and the download gone |
| The checks of revision 2 | The six hard checks and partial patch, all passed. No blind solve |
| Revision 2, approved, downloaded and unpacked | `task-factory validate` passed every check. Its evidence says it was edited from revision 1, and names no model |
| An edit replacing the tests with one that always passes | Refused: `new_tests_fail_without_patch`, "No new test fails on the code with the planted defect". The task stayed at revision 2, approved |
| Restoring revision 1 | Became revision 3, awaiting review. Comparing 3 with 1: nothing differs, and the stored packages are identical |
| Comparing revision 2 with revision 1 | One file changed, the requirement, with the added sentence |
| The history | Three revisions, each with where it came from, who, when and how its review ended |

That the planted defect is carried into an edit of a bug-fix task is shown by the run above, not by an automated test: the tests use a feature task.

Details settled while building:

- **Validating an edit and making it a revision is one transaction that first checks the edit is still this worker's,** and then that the task is still at the revision that was edited. If either is false nothing is added.
- **An accepted task's page shows the checks its current revision passed,** read from that revision's evidence. Before this slice it showed the checks stored with the task, which are the run's.
- **The API never decides that an edit is good.** A request to edit may not carry a status or a check's result, and the only route that adds a revision is restore, which copies one that passed.
- **Correcting a failed edit starts from what was submitted,** but only if the task is still at the revision that edit was of. Otherwise it starts from the task as it is, and says so.
- **A comparison is made by the API** as an ordinary line difference of each file, and shown with the same component as a patch.
- **The run's attempts are shown only for revision 1.** An edited revision was not attempted by an author.

Not done in P5b, as planned: adding or removing test files, editing the planted defect, blind solve on an edit, editing a patch as files. Also not done:

- **A restored copy of revision 1 does not show the run's attempts,** although its package records them.
- **An edit waits behind a run** on a setup with one worker, like a check.

## P6. The rest of the first version, in parts

The roadmap's P6 is "home, notifications, search, model settings, members and invitations". That is six unrelated things. Each is built as its own slice, in this order:

| Slice | What a user can do when it is done | Requirements |
|---|---|---|
| P6a | Invite people to a workspace, change their role, remove them; belong to several workspaces and switch between them | ACC-02 to ACC-05 |
| P6b | Change their name and password, see where they are signed in, sign out everywhere | ACC-06 |
| P6c | Save model providers and keys for the workspace, choose the model for a run, set generation defaults | STG-02, STG-04 |
| P6d | See a home page of what needs attention, and in-app notifications | HOM-01, NTF-01, NTF-03, NTF-04 |
| P6e | Search tasks, runs and repositories | SRC-01 |
| P6f | Create API tokens and use the product from a script | STG-07, API-01 to API-03 |

**Email is its own slice, after these.** Three things want it: sending an invitation, resetting a forgotten password, and notifying by email. It needs a mail service chosen and configured, and none of the six slices above depends on it. Until then an invitation is a link its owner passes on, a forgotten password is reset by whoever runs the server, and notifications are in the application only.

P6a is first because, today, the only way to add a person is a command on the server.

## P6a. Members and invitations

**Status:** built on 28 November 2026 and verified end to end; see "As built".

**When it is done:** an owner invites someone by email address with a role and gets a link to pass on. The person opens it, sets a name and password, and is in the workspace with that role. An owner sees the members, changes a role, removes a member, and revokes an invitation. A person in more than one workspace switches between them.

### In scope

| Part | What |
|---|---|
| Database | An `invitations` table |
| API | Invite; list and revoke invitations; list members, change a role, remove a member; read an invitation by its link; accept one |
| Frontend | Settings gains "Members"; an accept-invitation page that needs no sign-in; a workspace switcher |
| Admin command | Reset a user's password, for a person who has forgotten it |

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| Sending the invitation by email | No mail service yet. The owner copies the link | The email slice |
| Password reset by email | The same. Until then: `task-factory-admin reset-password` | The email slice |
| Changing one's own name and password, and sessions | | P6b |
| Creating a workspace in the application | The first owner of a workspace is still made by the admin command | Later |
| Leaving a workspace by oneself | An owner removes a member | Later |
| Single sign-on | | Phase 4 |

### An invitation is a link

- **The link carries a random token, and only its hash is stored,** as for sessions. A copy of the database cannot be used to join a workspace.
- **The link is shown once,** when the invitation is made. It cannot be shown again; a lost link is replaced by revoking the invitation and inviting again.
- **It is for one email address and one role.** It expires after seven days and works once.
- **It can only be accepted as that email address.** A new account is created with exactly the invited address. A person who already has an account must be signed in as that address.
- **An invalid link says one thing.** Expired, used, revoked and never-existed all give the same "this invitation is no longer valid", so a link reveals nothing by how it fails.
- **Inviting an address that is already a member is refused,** and a second invitation to the same address replaces the first.

The owner is told plainly that anyone who has the link can join as that address until it is used or expires, so it should be sent to that person only.

### Accepting

| Who opens the link | What happens |
|---|---|
| Someone with no account | A form: name and password. Submitting creates the account, adds it to the workspace with the invited role, and signs them in |
| Someone with an account for that address, signed in | One button: "Join". They are added to the workspace |
| Someone with an account for that address, not signed in | They are sent to sign in and brought back |
| Someone signed in as a different address | Refused, saying which address the invitation is for |

The password rules are the ones sign-in already has. The accept page is the only page, with sign-in, that works without a session.

### Members

| Rule | Why |
|---|---|
| Only owners see members and invitations, and change them | Settings are the owner's ([TDD.md](TDD.md), section 8.2) |
| A workspace always has an owner. The last owner cannot be removed or made something else | Otherwise nobody could ever manage it again |
| An owner can change their own role or remove themselves, if another owner remains | |
| Removing a member takes away their access at once | Every workspace route checks membership on every request, so there is nothing to revoke: the next request is refused |
| A removed member's work stays | Runs they started, decisions and edits they made keep their name |

### Routes

Under `/api/v1/workspaces/{workspace_id}`, owners only:

| Route | Does |
|---|---|
| `GET /members` | Members: name, email, role, when they joined |
| `PATCH /members/{user_id}` | Change a role |
| `DELETE /members/{user_id}` | Remove a member |
| `GET /invitations` | Invitations that can still be accepted: email, role, who invited, when it expires |
| `POST /invitations` | Invite. The answer holds the link's token, this once |
| `DELETE /invitations/{id}` | Revoke |

Under `/api/v1/invitations`, for the person with the link. The token is sent in the request's body (see "As built" for why it is not in the address):

| Route | Does | Needs |
|---|---|---|
| `POST /invitations/preview` | The workspace's name, the invited address and role, and whether that address has an account | Nothing |
| `POST /invitations/accept` | Join: with a name and password for a new account, or as the signed-in user | Nothing, or a session |

Reading and accepting by token are limited per address like sign-in, so tokens cannot be guessed at speed.

### More than one workspace

A person can now be in several workspaces, so the application must know which one they are looking at.

- The choice is kept in a cookie that holds only the workspace's id. It is a preference, not a permission: the API checks membership on every request, so a made-up value shows nothing.
- If the cookie names a workspace the person is not in, the first of theirs is used.
- The top bar's menu lists their workspaces when there is more than one.

### Frontend

| Screen | Shows |
|---|---|
| Settings → Members (owners) | Members with their role; a role menu and "Remove" for each, with confirmation; an invite form (email, role); pending invitations with "Revoke". After inviting: the link, once, with "Copy" and the warning above |
| Accept invitation | The workspace's name and the role offered, then the form or button from the table above; a plain message if the link is not valid |
| Top bar | The workspace switcher |

### Tests

- Each owner route: the normal case, no session, an editor and a viewer refused, another workspace.
- Inviting: the token is returned once and only its hash stored; an existing member is refused; a second invitation replaces the first; an address is normalised.
- Accepting: a new account with the invited role, signed in; an existing account joining; the wrong signed-in address refused; expired, used, revoked and unknown tokens all answer the same; a weak password refused and the invitation still usable; the attempt limit.
- Members: change a role; remove; the last owner cannot be removed or demoted; a removed member's next request is refused; their work keeps their name.
- The admin command resets a password and ends that user's sessions.
- Frontend: the members list and its controls; the link shown once with its warning; the accept page in each of its four states; the switcher changing what every page shows.

### Done when

- With `docker compose up`, an owner invites an address in the browser and gets a link.
- Opened in a browser that is not signed in, the link leads to an account in the workspace with the invited role, and the new member sees its repositories.
- The same link does not work a second time.
- The owner makes the new member a viewer, and their "Add repository" disappears; then removes them, and their next page is refused.
- CI passes.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose.

| Checked | Result |
|---|---|
| Settings → Members in the browser | The owner listed, with a role menu and "Remove"; the invite form |
| Inviting a made-up address as editor, in the browser | The link shown once, with who can use it and until when; the invitation listed as not yet accepted |
| Opening the link while signed in as the owner | Refused: "You are signed in as … This invitation is for …". Nothing to press. The token was gone from the address bar |
| The link, as a client with no session | It showed the workspace, the address and the role |
| Accepting with a short password | Refused; the link still worked afterwards |
| Accepting with a name and a password | An account with the invited address, in the workspace as editor, signed in |
| The new member | Read the repositories; was refused the members list |
| The same link again | "This invitation is no longer valid" |
| The owner made her a viewer | Her next attempt to add a repository was refused; reading still worked |
| The owner removed her | Her next request got the same answer as a workspace that does not exist; she is in no workspace |
| The owner removing herself, the last owner | Refused |
| The token and the new password, in every service's log | Not present. The stored invitation holds only the token's hash |

Not checked in a real browser: the form a new person fills in, and switching between two workspaces. The first was done with the same requests the form makes, against the running product; both are covered by tests. Checking them in the browser would have meant signing the test owner out, and its password is not kept.

One change from the design, made while building:

- **The token is never in an address a server sees.** The design had it in the route, `/invitations/{token}`. A request's address is written to request logs, so the token would have been in the API's log for anyone reading it to use. The link is now `/invite#<token>`: the part after `#` is kept by the browser and never sent. The page takes it out of the address bar at once, keeps it for that tab only, and sends it to the API in the body of a request. A test checks that no route has a token in its path.

Found while building, and fixed:

- **An address typed with a space at either end was refused.** It is trimmed before it is checked.
- **The members list came out in a different order from one run to the next,** for members who joined in the same transaction. It is ordered by when they joined, then by address.
- **A frontend test from P5b failed one run in three.** It read an edit's failed checks before they had loaded. It waits for them now.

Details settled while building:

- **Accepting locks the invitation,** so one link cannot be used twice at the same moment.
- **Someone who has an account must be signed in as it.** A password sent with the link is not a sign-in, so holding a link is never enough to join as an existing account.
- **A refused attempt does not use the link up.**
- **Removing or demoting an owner locks the workspace's owners first,** so two owners removing each other at once cannot leave none.
- **Wrong tokens are counted per address** with the same limiter as sign-in, and if they cannot be counted nothing is looked up.
- **The workspace choice is a cookie holding an id,** read by the server for the top bar and by the browser for every request. A value that is not one of the person's workspaces falls back to their first. Changing it loads the application again, so nothing of the other workspace stays on screen.
- **`task-factory-admin reset-password`** sets a new password and ends every session of that user.

Not done in P6a, as planned: email, changing one's own name and password (P6b), creating a workspace in the application, leaving a workspace, single sign-on.

## P6b. Your own account

**Status:** built on 28 November 2026 and verified end to end; see "As built".

**When it is done:** a signed-in person changes their name, changes their password, sees every place they are signed in, and signs out of any of them or of all the others at once.

Until now a password could only be set when an account was made, and changed only by whoever runs the server.

### In scope

| Part | What |
|---|---|
| API | Change your name; change your password; list your sessions; end one; end all the others |
| Frontend | An Account page, opened from your name in the top bar |

No new tables: sessions have been database records since P1, which is what makes them listable and endable one by one.

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| Changing your email address | The new address would have to be proved by a message sent to it | The email slice |
| Resetting a forgotten password yourself | The same. Until then: `task-factory-admin reset-password` | The email slice |
| Deleting or deactivating your own account | It raises what happens to a workspace's last owner and to work that carries your name | Later |
| A second sign-in step (a code from an app) | | Later |

### Changing a password

- **The current password is asked for.** A session alone is not enough: someone at an unlocked computer must not be able to take the account.
- **Wrong attempts are counted** with the limiter sign-in uses, per account and address, and fail closed. Five wrong attempts refuse further ones for fifteen minutes.
- **The new password follows the rule there already is:** at least twelve characters, and it must differ from the current one.
- **Every other session is ended, and this browser gets a new one.** Whoever else held a session, or knew the old password, is out. The session the change was made from is replaced too, so a session that existed before the change does not survive it.
- **Nothing about a password is ever returned or logged.**

### Sessions

Each session is shown with what the browser said it was, the address it was last seen from, when it began, and about when it was last used. "About" because that time is written at most every five minutes, to avoid a write on every request.

| Action | Effect |
|---|---|
| End one session | That browser is signed out on its next request |
| End all the others | Every session but this one is ended |
| End this one | The same as "Sign out" |

A session's token, and its hash, are never part of any answer. A session is named in a request by its record's id, which is not a secret and cannot be used to sign in.

Only your own sessions exist as far as these routes are concerned: another person's session id answers the same as one that does not exist.

### Routes

Under `/api/v1/account`. They concern the signed-in person, not a workspace.

| Route | Does |
|---|---|
| `PATCH /account` | Change your name |
| `POST /account/password` | Change your password, given the current one |
| `GET /account/sessions` | Your sessions, with the current one marked |
| `DELETE /account/sessions/{id}` | End one |
| `POST /account/sessions/end-others` | End all but this one |

### Frontend

| Screen | Shows |
|---|---|
| Top bar | Your initials become a link to Account |
| Account | Your name, editable, and your email, shown; a password form (current, new); your sessions, the current one marked, each with "Sign out", and "Sign out everywhere else" |

After a password change the page says that every other session was ended. The password fields are marked for password managers as what they are, a current and a new password, so a manager offers to update what it has saved.

### Tests

- Each route: the normal case and no session.
- Name: changed, trimmed, a too-long one refused; the email cannot be changed through it.
- Password: the wrong current one refused and counted, the limit, the limiter unavailable; a short one and an unchanged one refused; afterwards the old password no longer signs in, the new one does, every other session is ended, and this browser's old session no longer works while its new one does.
- Sessions: the list marks the current one and holds no token or hash; ending one signs that browser out; ending the others leaves this one; another person's session cannot be seen or ended.
- Frontend: the forms and their errors beside the right field; the sessions list and its controls; what the page says after a password change.

### Done when

- With `docker compose up`, a person changes their name in the browser and the top bar shows it.
- They change their password; a second browser that was signed in is signed out, and can sign in only with the new password.
- They see both sessions listed before that, and end one from the other.
- CI passes.

### As built

Verified on 28 November 2026 with every service running from its image under Docker Compose.

| Checked | Result |
|---|---|
| The Account page in the browser | The name and the email; the password form; the sessions, with this browser marked and no "Sign out" beside it |
| Changing the name in the browser | The top bar's initials changed at once, and changed back when the name was put back |
| Two clients signed in as one person | Each listed the sessions, with only its own marked as current. A session shows what the browser said it was, an address and two times, and nothing else |
| An attempt to change the email with the name | Refused |
| A wrong current password, a short new one, the same one again | Each refused, with its own reason |
| Changing the password | The other client's next request was refused. The client that made the change went on working. The old password no longer signed in; the new one did |
| Ending one session from another | That client's next request was refused |
| Signing out everywhere else, with two others signed in | Two ended; one session left |
| Both passwords, in every service's log | Not present |

The password form was exercised with the same requests it makes, by clients signed in as a throwaway account, not by typing into the page: the test owner's password is not kept, so it could not be typed.

Found while building, and fixed:

- **The account page left the top bar's title empty,** because it is in none of the main areas. It has its own title now.

Details settled while building:

- **Guessing a password here and at sign-in share one allowance.** A wrong current password is counted under sign-in's key for that person and address, so the two cannot be alternated to get more tries.
- **A wrong current password is not "not signed in".** It is refused as a wrong value, so the page shows it beside the field instead of sending the person to sign in.
- **This browser's own session has no "Sign out" in the list.** The top bar's does that.
- **A browser's name is a guess from what it said it was,** shown for convenience with the full text on hover, and "Unrecognised browser" when nothing matches.
- **In local Docker every session shows the same address,** the Docker network's gateway, because that is where the frontend sees requests come from. Behind a real proxy it is the visitor's.

Not done in P6b, as planned: changing an email, resetting a forgotten password yourself, deleting an account, a second sign-in step.

## P6c. Models

**Status:** designed on 28 November 2026; not built.

**When it is done:** an owner saves a model for the workspace (a name, the endpoint, the model's name and its key) and tests that it answers. An editor starting a run chooses which saved model writes the tasks and which designs them. The key is stored encrypted, is never shown again, and is used only by the worker.

Until now every workspace has used the one set of models in the server's environment. With several workspaces, that is one key and one bill shared by all of them, and nobody chooses a model.

### In scope

| Part | What |
|---|---|
| Database | A `model_credentials` table; a run records which models it was asked to use |
| API | List, add, change, delete and test a model; choose the workspace's defaults; the new-run request names the models |
| Worker | A job that tests a model; a run builds its model clients from the workspace's saved models |
| Frontend | Settings gains "Models"; the new-run form gains two choices |
| Admin command | `reencrypt-credentials` covers model keys too |

### Not in scope, and where it goes

| Left out | Why | Slice |
|---|---|---|
| Generation defaults (task count, types, sizes and so on) | Separate from models, and small. Its own slice, so this one stays about one thing | P6c2 |
| An "effort" setting per model (STG-02) | The engine has no such setting to pass on | With the engine, later |
| Prices, cost and a spending limit | Token counts are recorded now; prices are not configured | Phase 3 |
| Providers that do not speak the OpenAI-compatible API | The engine has one kind of client | Later |

### A saved model

| Field | Notes |
|---|---|
| Name | What members see when they choose it. Unique in the workspace |
| Endpoint | An address of an OpenAI-compatible API |
| Model | The model's name at that endpoint |
| Key | Encrypted. Write-only |
| Last test | When, whether it answered, and why not if it did not |

The engine gives its agents two kinds of model: one that writes tasks (the author, and the solver in blind solve) and a lighter one that designs them. A workspace has a default for each, and a run may choose others.

**The server's own models remain as a fallback.** If whoever runs the server has set models in its environment, a workspace with none saved can still use them, shown on the form as "Server default". If the server has none, a run needs saved models, and the form says so.

### Rules for a key

The same as for a repository's access token (P2b), with the same code:

- **Encrypted before it is stored,** with the keys in `ENCRYPTION_KEYS`, tied to its own record and workspace. Without a key configured, saving is refused.
- **Decrypted only in the worker,** when a run or a test starts. The API encrypts and never decrypts.
- **Never returned.** A saved key can be replaced or removed, not read.
- **Never in output.** The key is removed from anything a model's API answers before that is stored or logged.

### The endpoint is untrusted input

An endpoint typed by a member makes the worker send requests to whatever host it names. Without rules, that reaches machines on the server's own network.

- **Only `https://`, on the standard port, with no user name or password in the address.**
- **The host must resolve only to public addresses,** checked when the model is saved and again each time it is used.
- **An operator can allow named hosts that are not public,** with a setting, for a model served inside their own network. Members cannot.

One limit, stated plainly: between the check and the connection, a host's address could change. For a Git clone the connection is pinned to the address that was checked; the model client does not offer that. A deployment that needs the stronger guarantee should also restrict where the worker may connect at the network level. This is recorded as a known gap.

### Testing a model

"Test" is a background job, because only the worker may hold a key and reach a model. It sends one small request, as `task-factory models` does, and records whether the model answered, how long it took, and the reason if it did not. The page shows "Testing…" and then the result.

A test sends nothing of any repository. It costs one tiny request.

### A run and its models

- **The new-run form has two choices:** the model that writes tasks and the model that designs them. Each starts at the workspace's default.
- **The run records which were asked for,** and, as now, the model names and token counts it used. Never an endpoint or a key.
- **A run that cannot build its models fails before anything else,** saying why: the key cannot be decrypted, the model was removed, the endpoint is no longer allowed. No clone, no container, no request.
- **A model in use by a run in progress cannot be deleted.** A run that resumes after its worker died needs it again.
- **The form's note about what is sent names the model chosen.**

### Who may do what

| Action | Least role |
|---|---|
| See the models' names, to choose one for a run | Editor |
| Add, change, delete and test a model; choose the defaults | Owner |
| See which models a run used, by name | Viewer |

### Routes

Under `/api/v1/workspaces/{workspace_id}`.

| Route | Does | Least role |
|---|---|---|
| `GET /models` | The saved models, the defaults, and whether the server has models of its own | Editor |
| `POST /models` | Save one | Owner |
| `PATCH /models/{id}` | Rename, change the endpoint or model name, replace the key | Owner |
| `DELETE /models/{id}` | Remove one that nothing in progress uses | Owner |
| `POST /models/{id}/test` | Queue a test | Owner |
| `PUT /models/defaults` | Choose the default for writing and for designing | Owner |
| `POST /runs` | Gains the two model choices | Editor |

### Frontend

| Screen | Change |
|---|---|
| Settings → Models (owners) | Each model with its endpoint's host, its model name, when its key was saved, its last test, and whether it is a default. Add, change, replace the key, test, delete. The key field is write-only and is not filled in by the browser |
| New run | "Model that writes the tasks" and "Model that designs the tasks", each listing the saved models and, if there is one, the server's |
| Run | Unchanged: it already names the models used |

### Tests

- Each route: the normal case, no session, a role below the least role, another workspace.
- A key: stored encrypted, in no response, replaced without being read; saving refused without an encryption key.
- An endpoint: each refused form, including a host that resolves to a private address; an operator-allowed host accepted.
- The test job: a model that answers; one that refuses the key; one whose key cannot be decrypted; the result stored without the key.
- A run: uses the models chosen; falls back to the server's; fails before any work if a chosen model is gone, cannot be decrypted, or its endpoint is no longer allowed; a resumed run builds the same models again.
- Deleting: refused while a run in progress uses the model; allowed otherwise, and a default pointing at it is cleared.
- `reencrypt-credentials` moves model keys as well as repository tokens.
- Frontend: the Models section and its write-only key; the two choices on the new-run form and what they send; the fallback and the "no models" state.

### Done when

- With `docker compose up`, an owner saves a model in the browser and its test reports that it answered.
- A run started with that model chosen completes, and its page names that model.
- A model saved with a wrong key tests as refused, and a run that chooses it fails at once, saying so.
- A run with no model chosen still uses the server's.
- CI passes.

**The first two need a real key typed into the form by you.** I will not enter your key anywhere. I can check everything else: a made-up key being refused by the real endpoint, the fallback to the server's models, and every rule above.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose. Every key used was made up. **The two checks that need a real key have not been done:** a saved model whose test reports that it answered, and a run that completes with a saved model. They are yours to do, by typing a key into the form.

| Checked | Result |
|---|---|
| Endpoints that are not https, name another port, or point at this machine, a private address, the cloud metadata address, or the product's own services (`api`, `postgres`) | Each refused when saving, with its reason |
| Saving a model with a made-up key | Saved. The response, the database row and every service's log do not contain the key |
| Testing it, from the browser and by request | The page showed "Testing…" and then the provider's own refusal of the key (a 401), with the provider's masked form of the key and not the key |
| A run that chose it for both kinds of work | Failed at once in the propose stage with the same refusal. The key is not in the run, its events or any log |
| Removing the model while that run was in progress | Refused. Allowed once the run had ended |
| A run naming a model that does not exist | Refused before it was stored, saying which kind of work it was chosen for |
| Settings and the new-run form in the browser | The saved model with its endpoint, key date and last test; the two defaults; and on the form, the server's model and the saved one offered for each kind of work |

That run sent the first request of a run, an outline of the repository, to the endpoint the made-up model named. The repository was `click`, which is public, and the request was refused for its key.

A run with no model chosen was not started again here, because it spends the server's own model. The path is the one every earlier slice used, and the tests cover that such a run asks the worker for nothing new.

Found while building, and fixed:

- **A failed test named the engine's role** ("the model endpoint for REASONING rejected the API key"), which is nothing the person chose. The role is dropped from what is shown.
- **A refusal about a model did not say which of the two it was about,** so the form could not put it beside the right field. It says which now.

Details settled while building:

- **Moving a model to another endpoint needs its key again.** A saved key is only ever sent to the endpoint it was saved with; changing the address alone would send it somewhere else.
- **Changing the key, the endpoint or the model's name forgets the last test.** Renaming keeps it.
- **A test's result is recorded only for the request that asked for it.** A slow test that ends after a newer one was asked for is dropped. A test that never ends is ended as failed after five minutes by the scheduler.
- **The endpoint is checked three times:** when saved, when changed, and by the worker each time the model is used, before its key is decrypted.
- **Hosts inside the operator's network are allowed only by `MODEL_ENDPOINT_ALLOWED_HOSTS`,** set by whoever runs the server, on the API and the worker. Such a host may use http and any port.
- **A run records the ids of the models it was asked to use,** and none for the server's own. If a model was removed, cannot be decrypted or is no longer allowed when the run starts, the run fails before it clones or asks anything. It never falls back to another model.
- **The API knows the server's own models by name only,** to offer them on the form. It is given no endpoint or key.
- **The solver uses the model that writes the tasks,** as it does with the server's models.
- **An editor sees a saved model's name and model name,** to choose it. The endpoint and the test are the owner's.
- **Re-encrypting after a key change covers model keys** as well as repository tokens.

Not done in P6c: a provider other than an OpenAI-compatible endpoint, a reasoning-effort setting (both parts of STG-02), a spending limit, and generation defaults (P6c2).

## P6s. Settings layout

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** Settings looks and works like the design template: a menu of sections on the left, one page per section with its own address, and each page laid out as the template draws it. Nothing about what Settings can do changes.

Until now Settings has been one page with every section stacked on it. That was enough for one section and is already long with three. The template has eleven. This slice makes the change while there are three, before generation defaults (P6c2) adds a fourth.

The template is the design canvas "Task Factory UI Template": artboards 8 (model providers), 9 (users) and 16 (source control).

### In scope

- A menu of sections inside Settings, with the template's group headings.
- A page and an address for each section that exists: members, models, source control.
- Each page's heading, description and main action placed as in the template.
- The members list and the credentials list drawn as the template's tables; a saved model drawn as the template's card.
- The top bar naming the section: "Settings / Members".

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| The template's other eight sections | Not built. A menu entry appears when its section does, never before | P6c2, P6f and later slices |
| Named providers with a list of models, reasoning effort | Needs the API and the worker | A later models slice, designed first |
| The spending limit drawn on the models page | Needs usage records | Usage and limits |
| "Connections" to a hosting service, SSH keys | Not built | A later source control slice |
| A member's "Last active" | Not recorded. The column shows when they joined; nothing is invented | With the audit log, if wanted |
| "Resend" for an invitation | No email is sent yet, and a link is shown once | The email slice |
| Any change to an API route, the database or a worker | This is the screen only | |

### Sections and addresses

| Group | Section | Address | Template |
|---|---|---|---|
| Workspace | Members | `/settings/members` | 9, "Users" |
| Generation | Model providers | `/settings/models` | 8 |
| Generation | Source control | `/settings/source-control` | 16 |

- `/settings` goes to the first section.
- A group with no section yet ("Oversight") is not shown.
- The first section keeps the name **Members**, not the template's "Users": invitations, roles and every other screen already say "member".
- The menu marks the current section, and is a list of links, so each section can be bookmarked and the browser's back button works.
- At phone width the menu sits above the page, as the template wraps it.

### Who sees what

Unchanged. Settings is the owner's (STG-01). Anyone else who opens any Settings address sees one message saying so, and no menu. The API already refuses them; the screen does not ask it.

### Each page

**Members.** Heading and description, with **Invite** at the top right, which opens the invitation form in place. One table: name and email, role, status, joined, actions. People who have been invited and have not accepted are rows in the same table, with the status "Invited" and **Revoke**. Below it, the template's "What each role can do" card, in place of the sentence under the role field.

**Model providers.** Heading and description, with **Add model** at the top right, which opens the form in place. Each saved model is a card: its name, a "Default" tag saying for which work, and a status: "Connected", "Not tested", "Testing" or "Failed", in words as well as colour (USA-03). Its buttons are **Test connection**, **Change** and **Remove**. The two defaults stay as one card below. The description says, as the template does, that parts of a repository are sent to the model chosen.

**Source control.** Heading and description. One "Git credentials" card with **Add credential** at its top right and a table: name, host, used by, last used, and **Replace** and **Remove**.

A form that was opened closes when it is saved or cancelled. The rules about a secret's field (never read back, `NO_AUTOFILL`) are unchanged.

### Tests

- The menu lists exactly the sections that exist, under their groups, and marks the current one.
- `/settings` goes to the first section; each address shows its own section and only that.
- A member who is not an owner sees the one message at every Settings address, and the API is not asked for anything an owner would see.
- Each main action opens its form, and saving or cancelling closes it.
- A pending invitation is a row with the status "Invited"; a status is never shown by colour alone.
- Every existing test of members, models and credentials still passes, changed only where the page's structure changed.

### Done when

- With `docker compose up`, each of the three addresses shows its section beside the menu, at desktop and phone width.
- Each page is compared with its artboard, and what differs is listed.
- Everything Settings could do before still works in the browser: invite, change a role, save and test a model, save a credential.
- CI passes.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose, in a browser at desktop width.

| Checked | Result |
|---|---|
| `/settings` | Opens the Members section |
| Each of the three addresses | Its own section beside the menu, with the current one marked and the top bar reading "Settings / Members" and so on |
| An address under Settings that is not a section | Not found |
| Members | The table, with the reader marked, the status in words, and the roles card. **Invite** opens the form in place, and Cancel closes it |
| Model providers | The saved model as a card with its state as a pill ("Failed", from the earlier test with a made-up key), the defaults card, and **Add model** at the top right |
| Source control | The credentials table, with **Add credential** at the top right of its card |

**Not checked: phone width in a browser.** The browser window could not be made narrow from here. The layout stacks the menu above the page below 768 px by its styles, and each table scrolls inside its own box, but nobody has looked at it on a narrow screen.

**Not clicked through in the browser after the change:** sending an invitation, saving a model, saving a credential. They make the same requests as before, and their tests pass with the new layout.

Compared with the template's artboards, what differs:

- **Members, not "Users";** "Joined", not "Last active"; **Revoke**, not "Resend". As designed.
- **A credential's button is "Change", not "Replace":** it changes the name and the user name as well as the token, so "Replace" would say less than it does.
- **The menu lists three sections, not eleven.**
- **The models page has no provider name, model list, reasoning effort or spending limit,** and has a "Defaults" card the template does not, because there are two defaults.
- **Source control has no "Connections" card and no "Kind" column:** there is one kind of credential.
- **The search box in the top bar** is not there yet (P6e).
- **The menu is inside the page's width,** not flush against the icon rail as the template draws it.

Found while building, and fixed:

- **The second group's heading sat directly under the first group's last link.** The space is between groups now.

Details settled while building:

- **With nothing saved yet, a section's form is already open,** because it is what the page is for. Once something is saved the form is opened from the button.
- **`/settings` redirects in the page, not with a redirect response:** the layout reads who is signed in before it can show anything.
- **A status has a word and a mark as well as a colour,** through one shared component, with a new warning colour in the tokens for "Invited" and "Not tested".
- **Each section still shows nothing to someone who is not an owner,** as well as the page around it saying so.

## P6c2. Generation defaults

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** an owner sets what a new run in the workspace starts from: how many tasks, which types and sizes, how many repairs and test runs, and which advisory checks are on. The new-run form opens with those values, and anyone starting a run can still change them for that run. The owner also sets two things a run has no field for: how alike two proposed tasks may be before one is dropped, and how many times a repository's existing tests are run when it is checked.

Until now every workspace starts from the same values, written into the product (STG-04).

The template's artboard is 17, "Settings: generation defaults".

### In scope

- One set of defaults per workspace, with a Settings section to change it and to put it back to the recommended values.
- The new-run form starting from the workspace's defaults.
- A run started without a value (from a script, later) taking the workspace's default for it.
- The duplicate threshold, used by every run started after it is changed.
- The number of baseline runs, used by every repository check started after it is changed.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| "Require a person to approve every task before export" | Today a task is always approved before it can be downloaded (P5). Switching that off changes who may export what | With export settings (STG-09) |
| The default models | Already set in Model providers | P6c, built |
| Defaults per repository | Not asked for | Later, if wanted |
| Choosing parts of the codebase, estimated cost and time on the new-run form | Need the engine | A later runs slice |
| A setting for any of the six checks that decide | They cannot be switched off, by a default or by anything else | Never |

### What is stored

One record of defaults on the workspace, or nothing. Nothing means the recommended values, so a workspace that has never opened this page behaves exactly as it does today, and a later change to the recommended values reaches it.

| Value | Limits | Recommended |
|---|---|---|
| Tasks per run | 1 to the most a run may ask for | 3 |
| Task types | At least one of feature, behaviour change, bug fix | All three |
| Sizes | At least one of small, medium, large | All three |
| Repair attempts per task | 0 to 5 | 2 |
| Test runs per task | 1 to 5 | 2 |
| Blind solve check | On or off | On |
| Partial patch check | On or off | On |
| Duplicate threshold | 10% to 100% | 60% |
| Baseline runs per repository | 2 to 5 | 2 |

The first seven have the limits a run already has. The recommended values are the engine's own; the API repeats them, and the test that holds the two together covers the two new ones.

The whole set is saved together and checked together: a record with a missing or unknown value is refused, never patched up.

### How a default is used

- **A run records the values it used.** When a run starts, each value it was not given is filled from the workspace's defaults, and the result is stored with the run. Changing the defaults afterwards changes no run that exists.
- **The duplicate threshold is copied into the run when it starts,** like the others. It is not on the new-run form and a request cannot set it: it is the workspace's.
- **Baseline runs are read when a check starts.** The check records how many it ran, as it does now.
- **A stored record that can no longer be read** (written by an older version, or changed by hand) is treated as a failure, not as "use the recommended values": starting a run is refused with a message telling an owner to save the defaults again. Fail closed: a run must not quietly use values nobody chose.

### Who may do what

| | Owner | Editor | Viewer |
|---|---|---|---|
| Read the defaults | Yes | Yes, the new-run form needs them | No |
| Change them, or reset them | Yes | No | No |

### Routes

| Route | Does |
|---|---|
| `GET /workspaces/{id}/generation-defaults` | The values in force, the recommended values, and whether the workspace has set its own |
| `PUT /workspaces/{id}/generation-defaults` | Save the whole set |
| `DELETE /workspaces/{id}/generation-defaults` | Back to the recommended values |

`POST /workspaces/{id}/runs` changes: every setting may be left out, and takes the workspace's default.

One new column on the workspace and one migration. No new job: the worker reads the values it is given, or the workspace's record.

### Frontend

**Settings → Generation defaults**, a fourth section in the "Generation" group, laid out as the artboard: the heading "What a new run starts from. Anyone starting a run can change these for that run."; a "What to generate" card (tasks per run, types, sizes, duplicate threshold with "Lower is stricter: more variety, fewer tasks kept."); a "Validation" card (baseline runs, test runs, repair attempts, the two advisory checks); the note that the six checks that decide cannot be switched off; and **Save defaults** and **Reset to recommended**.

Reset asks for confirmation only if the workspace has set its own values. The page says whether what it shows is the workspace's own or the recommended values.

**New run.** The form opens with the workspace's defaults in place of the built-in ones. Nothing else on it changes.

### Tests

- A workspace with nothing saved gets the recommended values, and they are the engine's.
- Saving, reading back, and resetting; a record with a value out of range, missing, or unknown is refused and nothing is stored.
- No type or no size cannot be saved as a default.
- A run started with nothing given uses the workspace's defaults and records them; a value given wins over the default; changing the defaults leaves an earlier run's record as it was.
- A request cannot set the duplicate threshold of a run.
- The worker passes the run's threshold to the engine, and a check runs the workspace's number of baseline runs.
- An unreadable stored record refuses a new run and says what to do.
- Normal case, no session, and another workspace, for each route; an editor reads and cannot change; a viewer cannot read.
- The API's copy of the recommended values matches the engine's.
- The Settings section: shows the values, saves the whole set, resets, and has no control for a check that decides. The new-run form starts from the defaults.

### Done when

- With `docker compose up`, an owner changes the defaults in the browser, and the new-run form opens with them.
- A run started from that form records the values, including the threshold.
- A repository checked after baseline runs is changed runs that many.
- Resetting puts the recommended values back.
- CI passes.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose.

| Checked | Result |
|---|---|
| A workspace that has set nothing | The recommended values, marked as such |
| Saving a set with one value out of range, no type, or a made-up setting named after a deciding check | Each refused whole |
| Saving a set | Read back as saved, marked as the workspace's own |
| A run started with no setting given | Recorded the workspace's values, the threshold among them, and asked for the workspace's number of tasks |
| A run that tries to set the threshold | Refused |
| A repository checked after baseline runs was set to 3 | Its record says 3 runs; the two checks before it say 2 |
| Resetting | The recommended values again |
| In the browser: the section, saving a changed number of tasks, then the new-run form | The form opened with the saved number |

The run in that check used the made-up model saved in P6c, so that it would cost nothing. Its first request, an outline of the public `click` repository, went to the endpoint that model names and was refused for its key.

**Not checked:** the effect of a changed threshold on which proposals a real run drops, which needs a run with a working model. The tests cover that the engine is given the run's threshold.

One limit differs from the design:

- **Baseline runs are 2 to 5, not 1 to 5.** Two is the fewest runs that can reveal a test that does not pass reliably, which is what the baseline is for.

Found while building, and fixed:

- **The "Saved" note never appeared.** The form is drawn again from what was stored after a save, which threw the note away with it. The page holds the note now. A test found it.

Details settled while building:

- **The rules are in one place,** `utils/generation_defaults.py`: the values, their limits, the recommended set, and the reading of a stored record. The API and the worker both use it; the API's schemas take their limits from it.
- **The threshold is stored and shown as a percentage,** a whole number, and a run records it as `duplicate_percent`. A run made before this slice has none and keeps the engine's.
- **A request to start a run may leave any setting out.** A value that is given as off or as nought is a value, not a gap.
- **An unreadable record** refuses a new run and fails a repository check before it clones. The Settings page still opens, says so, shows the recommended values to start from, and saving puts it right.
- **Reset asks first only when the workspace has its own values.**
- **The run's page does not yet show the threshold it used.** It is in the run's record and the API's answer.

## P6d. Home and notifications

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** the home page shows what needs someone, what is running and the month's figures, from the workspace's real records. A bell in the top bar counts what a person has not read, and a Notifications page lists it: a run they started ended, tasks are waiting for review, an edit of theirs passed or failed, someone joined or left. Each person chooses which of those they are told about.

Until now the home page is a placeholder, and the only way to learn that a run ended is to look at it (HOM-01, NTF-01, NTF-03, NTF-04).

The template's artboards are 28 (home) and 29 (notifications).

### In scope

- The home page: "Needs your attention", "Running now", "This month".
- Notifications in the application: written when the event happens, listed, marked read, counted in the top bar.
- A person's choice, per kind of event, of whether to be told in the application.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| "Latest evaluation", "Tasks a model no longer solves", "Next scheduled" | Evaluations and schedules are not built | Phase 3 |
| "Model spend" and a percentage of a limit | Cost is not recorded and there is no limit. The page shows what is recorded: tokens used. Nothing is invented | Usage and limits |
| "Spending nears the limit", "A model's result gets worse" | Nothing to raise them yet | With those features |
| "By email" | No mail service | The email slice. The preferences table has the column from the start |
| Anything pushed to the browser | The bell asks again every 30 seconds, as the run page already does | Later, if wanted |

### The home page

One request, `GET /workspaces/{id}/home`, answered from records that exist. Nothing on it is stored.

**Needs your attention.** A card appears only while its condition holds. With none, the section says nothing needs attention.

| Card | Condition | Leads to | Shown to |
|---|---|---|---|
| Tasks awaiting review | Accepted tasks nobody has decided on | Review | Everyone; viewers cannot act on it and the card says who can |
| Repository cannot be used | A repository whose newest check failed | That repository | Everyone |
| A run failed | A run that failed in the last 7 days, on a repository with no later run | That run | Everyone |
| A model does not answer | A saved model that is a default and whose last test failed | Model providers | Owners |
| Generation defaults cannot be read | The stored record is unreadable | Generation defaults | Owners |
| No repository yet | The workspace has none | Add repository | Editors and owners |

**Running now.** Each run in progress: repository, stage, accepted and decided so far out of the number asked for, who started it and when. Refreshed while any is running.

**This month** (the calendar month in UTC, said on the page): runs started, tasks accepted by the checks, tasks rejected by the checks, tasks approved in review, and model tokens used. A figure with nothing behind it is shown as "None yet", not as nought dressed up as a result.

### What raises a notification

| Kind | When | Who is told |
|---|---|---|
| `run_ended` | A run completes, fails or is stopped | Whoever started it |
| `review_waiting` | A run ends with tasks accepted | Editors and owners, except whoever started the run: their `run_ended` says it |
| `edit_ended` | An edit passes and becomes a revision, or fails | Whoever made it |
| `member_joined` | An invitation is accepted | Owners, except the person who joined |
| `member_left` | A member is removed | Owners, except whoever removed them |

A person is never told about what they did themselves a moment ago in the same page (stopping their own run still tells them when it has actually stopped, because that happens later).

### Rules

- **A notification is written in the same transaction as the event,** through one function (`dal/notifications.py`), by whichever side the event happens on: the worker for runs and edits, the API for members. If the event is not recorded, neither is the notification, and the other way round.
- **It is written once.** A run that is started again after its worker died ends once and tells once.
- **It belongs to a person and a workspace.** It is listed only through the workspace's route, so someone removed from a workspace no longer sees what it told them.
- **Its text is built by code from the kind and from stored facts** (a repository's name, counts, a person's name), never from anything a model wrote. It is shown as text.
- **Its link is a path inside the application built from ids,** never a stored address.
- **A person's preference is read when the notification is written.** Switching a kind off stops new ones; it removes none.
- **Notifications older than 90 days are deleted** by the scheduler.

### Routes

| Route | Does |
|---|---|
| `GET /workspaces/{id}/home` | The three sections |
| `GET /workspaces/{id}/notifications` | The caller's own, newest first, all or unread only, with the unread count |
| `POST /workspaces/{id}/notifications/read` | Mark the named ones, or all, as read |
| `GET, PUT /account/notification-preferences` | The caller's choice per kind |

No route takes a user id: each acts on whoever is signed in. Two new tables (`notifications`, `notification_preferences`) and one migration.

### Frontend

- **Home**, as artboard 28 with the sections that exist: attention cards (number, title, one line, link), "Running now" with "All runs", and "This month" as tiles.
- **A bell in the top bar** with the unread count in words for assistive technology ("Notifications, 3 unread").
- **Notifications**, as artboard 29: "All" and "Unread" tabs, rows with title, detail and time, unread ones marked in a way that is not colour alone, "Mark all as read". Opening a row marks it read and goes to its page. Beside the list, "What to tell me about": one row per kind with an "In the app" checkbox, and "Save preferences". The "By email" column is not shown until email exists.

### Tests

- Each attention card appears when its condition holds and not otherwise; owners' cards are not sent to others.
- The month's figures count only this workspace and only this month; an empty month says "None yet".
- Each kind is raised by its event, to the right people and not to the person who did it; a run started twice tells once.
- A notification is not written when its event is rolled back.
- Listing shows only the caller's own, in the workspace asked for; marking read touches only the caller's.
- A kind switched off is not written for that person, and is for others.
- Normal case, no session, another workspace, for each route.
- The pages: cards, the bell's count, tabs, marking read, preferences.

### Done when

- With `docker compose up`, a run that ends puts a notification under the bell, and opening it leads to the run.
- The home page shows a failed check, tasks awaiting review and a run in progress while they exist, and this month's figures match the records.
- Switching a kind off stops it.
- CI passes.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose.

| Checked | Result |
|---|---|
| The home page on the workspace's real records | Seven tasks awaiting review, two repositories whose newest check failed, failed runs, and the month's figures: runs started, tasks accepted, one approved, and the tokens the runs reported |
| A run started and left to end | Listed under "Running now" with its stage while it ran; when it failed, one notification for whoever started it, and the bell counted one |
| The Notifications page in the browser | The notification marked "Unread", the two tabs, and the five kinds under "What to tell me about" |

That run used the made-up model from P6c, so that it would cost nothing. Its first request, an outline of the public `itsdangerous` repository, went to the endpoint that model names and was refused for its key.

**Not checked in the running product:** opening a notification and marking it read, switching a kind off, a member joining or being removed, an edit ending, and the clean-up of old notifications. Their tests pass. Nobody has looked at these pages on a narrow screen.

Differences from the design:

- **A failed run's card shows the run's own reason,** which can quote what a model's provider answered (with any key removed). It is the reason the run's page already shows. The rule that a notification's text is never a model's still holds: notifications say only what happened and where.
- **"Running now" is refreshed every five seconds** while anything runs, and not at all otherwise.

Details settled while building:

- **Notifications are written from the one place a run or an edit is ended** (`_Writer.write`, `edits._write`), so every way of ending raises them, and by the scheduler when it gives up on one.
- **A queued run stopped by someone else tells its starter.** Stopping one's own does not.
- **Preferences are a person's, across workspaces,** and are on the Notifications page beside the list, as the template has them.
- **A notification's link is followed only if it is a path inside the application.**
- **"Approved in review" counts tasks approved this month that are still approved.**
- **An unread notification is said in a word,** not by its tint alone.


## P6e. Search

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** a search box in the top bar finds tasks, runs and repositories in the current workspace, and a results page shows them grouped by kind, with the part that matched (SRC-01).

The template's artboard is 15.

### In scope

- Tasks by title, requirement, the names of their tests, and the part of the code they touch.
- Runs by identifier, and runs holding a task that matches.
- Repositories by name and address.
- A results page with a tab per kind and the match shown in place.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Repository file paths | A repository's files are not stored: it is cloned for a job and discarded | When there is a stored index of a repository |
| Ranking by relevance, spelling tolerance, operators | Not asked for | Later, if wanted |
| Searching patches and test code | Long text that matches almost anything | Later, if wanted |
| Search across workspaces | Everything is scoped to one (ACC-05) | Never |

### How a match is found

- **A match is the words typed, found anywhere in the text, whatever the case.** Several words must all be found, in any order. No operators: what is typed is text, including `%` and `_`.
- **A task's searchable text is kept beside the task** (its title, area, requirement and test names, from its current revision), written by the one function that adds a revision. So a restored or edited task is found by what it says now.
- **Tasks rejected by the checks are found too,** by title and area, with their status shown. They have no requirement to search.
- **A query is 2 to 200 characters.** Each kind returns its first 20 and says how many there are.
- **Order:** tasks and runs newest first, repositories by name. Not a relevance ranking, and the page does not claim one.

### Rules

- **Only the current workspace,** through the same membership check as every route. A query cannot name another.
- **Everyone who can read can search,** viewers included. Search shows nothing a list does not.
- **The excerpt around a match is cut on the server and sent as plain text** with the positions of the matches. The page marks them by splitting the text. A requirement is model-written: no HTML in it is interpreted, here as elsewhere.
- **The query is in the page's address,** so a search can be shared or returned to. It is therefore in request logs; it is not a secret, and the page says nothing that suggests it is.

### Routes

| Route | Does |
|---|---|
| `GET /workspaces/{id}/search?q=…&kind=…` | Matches grouped by kind, each with its count; `kind` narrows to one and returns more of it |

One new column on tasks, filled for existing tasks by the migration, with a test on rows.

### Frontend

- **A search box in the top bar** on every page, with the template's placeholder "Search repositories, runs, tasks". Enter opens the results page. On a narrow screen it is an icon that opens the box.
- **Results**, as artboard 15: "Results for …", the number of matches, tabs "All", "Tasks", "Runs", "Repositories" with counts, and under each kind its rows: a task's title, status, repository, type and size, and where it matched ("matched in title and requirement", "matched in test …"); a run's identifier, repository and status; a repository's name. Matches are marked with `<mark>`, which is not colour alone.
- Nothing found says so and says what search covers.

### Tests

- Each kind is found by each thing it can be found by, and not by something else.
- Several words must all match; case is ignored; `%` and `_` are text.
- A task is found by its current revision's requirement after an edit, and no longer by the old one.
- Another workspace's tasks, runs and repositories are never returned.
- Too short and too long a query are refused; counts are right when there are more than a page.
- The migration fills the text of tasks that already exist.
- Normal case, no session, another workspace.
- The page: grouping, tabs, counts, marked matches with markup in a requirement shown as text, nothing found.

### Done when

- With `docker compose up`, typing a word from a real task's requirement in the top bar finds that task, marked where it matched.
- A run's identifier and a repository's name find them.
- CI passes.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose, on the tasks real runs made.

| Checked | Result |
|---|---|
| The migration, on the 12 tasks that existed | The 9 accepted ones got their requirement and test names; the 3 rejected ones have none |
| Two words from a real task's requirement | Found that task and one other, each with the text around the match, and the two runs holding them |
| `test_` | Nine tasks, each matched in a test's name |
| A repository's name | Both repositories with that name |
| One letter | Refused |
| The results page in the browser | Grouped by kind with counts, matches marked, statuses as badges, and Markdown in a requirement shown as the characters it is |

**Not checked:** the top-bar box by typing into it in the browser (the results page was opened by its address), and the narrow-screen icon.

Differences from the design:

- **Tasks are ordered by when they were decided,** as the task library orders them, not by when they were created: tasks of one run are created together.
- **The top-bar box appears from 1024 px wide.** Below that an icon leads to the results page, which has its own box.
- **A test's "name" is its file's path as well as the test functions in it.**

Details settled while building:

- **The page marks matches itself,** by splitting the text on the words typed. The server sends an excerpt as plain text and no positions.
- **The excerpt is the text around the first match,** up to 80 characters each side, cut at spaces.
- **Asking for one kind returns up to 100 of it;** every kind's count is always returned.
- **Two columns on the task hold what is searched** (`search_requirement`, `search_tests`), written only by `dal/revisions.add_revision`. Search is plain substring matching with no index of its own; at many thousands of tasks it will want one.


## P6f. API tokens

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** a member creates a token and uses it from a script to do what they could do in the browser with repositories, runs and tasks. The token's value is shown once, it expires, and it can never do more than its owner. An owner sees every token that can act on the workspace and can revoke any of them (API-01 to API-03, STG-07).

The template's artboard is 19.

### In scope

- Personal tokens: made by a member, for one workspace, to read or to read and change.
- Using a token: `Authorization: Bearer …` on the routes of that workspace.
- The member's own list on their Account page; the owner's list of all of them in Settings, with the rules for tokens.
- A short page in `docs/` on using the API from a script.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Workspace tokens that belong to no person (the template's "Create workspace token") | Every run, review and edit names the person who did it. A token with no person needs "who did this" to be able to be a token, everywhere | A later slice, designed on its own |
| Tokens that can do what an owner can (the template shows one) | A leaked token must not be able to read out a workspace's settings, change its members or replace its model keys | Not planned. Say if you want it |
| Permissions narrower than a role ("start runs, read tasks") | Two levels cover what is asked for | With workspace tokens |
| A command-line client | The engine's command line is separate | Later |

### A token

| Field | |
|---|---|
| Name | Chosen by its owner, for telling tokens apart |
| Workspace | One. It works nowhere else |
| Can | **Read** (what a viewer can) or **Read and change** (what an editor can). Never more than its owner's role when it is made |
| Expires | Required: 7, 30 or 90 days, or up to the workspace's longest lifetime |
| Value | `tf_` and random text. Shown once, when it is made. Only its hash is stored, with its last four characters for telling tokens apart |

### Rules

- **A token never does more than its owner can now** (API-03). Each request takes the lower of the token's level and its owner's present role. If the owner is made a viewer, the token reads only; if they are removed, it stops working.
- **A token works only on its workspace's routes.** Anywhere else it is as if no token had been sent. That includes everything about an account: a token cannot read or change a profile, a password, sessions, or tokens, and cannot make another token. This is by construction: a token is accepted by the workspace check alone, so a route added later is closed to tokens unless it is a workspace route.
- **A token cannot do what only an owner can:** settings, members, credentials, models.
- **What a token does is recorded as its owner's,** and says it was done with a token and which.
- **Only the hash is stored.** A value is never logged, never returned after it is made, and is refused in a URL: it is read from the header alone.
- **A wrong token is counted per address and refused after too many,** like a wrong password, and the count failing closes it (SEC-07).
- **Revoking is immediate.** The owner of a token, or an owner of the workspace, can revoke it.
- **Changing a password revokes that person's tokens,** as it ends their sessions: someone who had the password may have made one.
- **Expired and revoked tokens answer the same as an unknown one.**
- **"Last used" is written at most once a minute per token.**

### Rules an owner sets

| Rule | Default |
|---|---|
| Longest lifetime allowed: 30 days, 90 days, 1 year | 90 days |
| Members can create personal tokens | On |
| Revoke tokens unused for 60 days | On |

Turning "members can create" off stops new tokens and stops existing ones from working until it is turned on again. Shortening the longest lifetime does not shorten tokens that exist; the page says so.

### Routes

| Route | Does |
|---|---|
| `GET, POST /account/tokens` | The caller's own tokens; make one. The value is in the answer to `POST` and nowhere else |
| `DELETE /account/tokens/{id}` | Revoke one's own |
| `GET /workspaces/{id}/tokens` | Every token on the workspace: name, last four characters, owner, level, last used, expires. Owners |
| `DELETE /workspaces/{id}/tokens/{token_id}` | Revoke any. Owners |
| `GET, PUT /workspaces/{id}/token-rules` | The three rules. Owners |

The account and token routes take a session only. One new table, three columns on the workspace, one migration.

### Frontend

- **Account → API tokens:** the person's tokens, "Create token" (name, workspace, level, lifetime), and the new value shown once in the same way as an invitation link, with "Copy" and "I have saved it".
- **Settings → API tokens**, a section in the "Workspace" group, as artboard 19: the table (name with the masked value, belongs to, can, last used, expires, "Revoke"), a token unused for a long time marked in words, and the "Rules for tokens" card with "Save rules".
- The field that shows a new value is never a form field a browser could save.

### Tests

- A token reads, and with the higher level changes, what its owner can in its workspace; a read token changes nothing.
- A token gets the lower of its level and its owner's role, after the role changes; it stops when the owner is removed.
- A token cannot reach any account route, any token route, any owner route, or another workspace; a scan of the routes holds this for routes added later.
- Expired, revoked and unknown tokens get the same answer; too many wrong ones are refused; the limiter failing refuses.
- The value is in one response only, in no log, and not in the database.
- A token in a query string is ignored.
- A changed password revokes the person's tokens.
- The three rules: a lifetime over the longest is refused; "members can create" off refuses new ones and stops existing ones; unused tokens are revoked by the scheduler.
- What a token did names its owner and the token.
- Normal case, no session, another workspace, for each route.
- The pages: the value shown once and gone after, the lists, revoking, the rules.

### Done when

- With `docker compose up`, a token made in the browser starts a run with `curl` and reads its tasks.
- A read token is refused when it tries to start one.
- Revoking it in Settings stops it at once.
- CI passes.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose, from a script with no cookie and no Origin, through the same address the browser uses.

| Checked | Result |
|---|---|
| Two tokens made by request: one to read, one to read and change | Each value returned once |
| Reading tasks and searching with a token | Worked |
| The reading token starting a run | Refused |
| The other token starting a run | Started, as its owner's, naming the token |
| A token on the account routes | Refused as not signed in |
| A token on members, the token list and the token rules | Refused as an owner's |
| No token and no session | Reading refused; changing refused for its origin |
| Revoking in Settings, then using the token | Refused at once |
| A token's value in the database and in every service's log | Not present |
| Settings → API tokens and the Account page in the browser | The table and the rules; the person's own tokens |

That run used the made-up model from P6c. Its first request went to the endpoint that model names and was refused for its key.

**Not checked in the running product:** creating a token by typing into the form in the browser and seeing its value there, the three rules taking effect, a changed password revoking tokens, and unused tokens being revoked by the scheduler. Their tests pass.

Differences from the design:

- **What a token did is named on runs only.** A run records the name of the token that started it and its page shows it. A review or an edit made with a token is its owner's, as designed, but does not yet say a token made it; the server's log does.
- **A revoked token is gone from both lists.** An expired one stays, marked "Expired", until it is revoked.

Details settled while building:

- **A token is refused outside a workspace's routes before any route runs,** in the same place the origin is checked, as well as by the route's own check. A session cookie sent with a token is never looked at.
- **A request that carries a token is not asked for an Origin.** It is a script's, and it is judged by the token alone.
- **A token used on another workspace answers as not found,** like anything else in a workspace that is not the caller's.
- **An owner's own token gets the editor's view:** it lists models by name to choose one for a run, and not where they are.
- **The unused-token rule is run by the scheduler** through `dal/tokens.py`, because a worker may not import the API.
- **`docs/reference/api-tokens.md`** says how to use a token from a script.

## P7. Task sets

**Status:** built on 1 December 2026; see "As built" at the end of this section.

**When it is done:** an editor gathers approved tasks into a named set, and freezes a version of it. A frozen version records the exact revision of every task in it and never changes, whatever is edited, reviewed or removed afterwards. It can be downloaded as it was frozen (SET-01 to SET-04).

This is the first slice of Phase 3. Evaluations (P8) run against a frozen version, which is what makes two results comparable; nothing can be measured fairly against a list that moves.

The template's artboard is 34, "Task sets".

### In scope

- Sets: create, rename, describe, delete while nothing is frozen.
- A set's working list: add approved tasks from the task library, remove them.
- Freezing a version, with a note, and what changed since the version before.
- A version's page: its tasks at the revisions frozen, and a download.
- The set's mix by type, size and part of the code.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| "Evaluate models on this set", the "Evaluations" column, the "Used by" card | Evaluations and schedules are not built | P8, P10 |
| Deleting a set that has a frozen version | A version is a record others will point at. Hiding one is a separate decision | With P8, as archiving |
| Sets across workspaces, copying a set | Not asked for | Later, if wanted |
| SWE-bench style export of a version | The export format is its own slice | P4b |

### How a set works

A set has a **working list** and **versions**.

- **The working list** is what the next version will hold. Tasks are added to it and removed from it freely. It names tasks, not revisions: it always means each task as it is now.
- **A version** is the working list at the moment it was frozen: for each task, the revision that was current and approved then. Versions are numbered from 1.
- **After a freeze the working list carries on.** Adding, removing, or an edit to a task in it, makes the set differ from its newest version, and the page says by how much. This is the template's "Start a new version": there is nothing to start, only something to freeze when it differs.

### Rules

- **Only an approved task can be added** (SET-01): accepted by the checks and approved in review, at its current revision.
- **A version can be frozen only when every task in the working list is approved.** A task that was edited or rejected in review after it was added stays in the list, marked, and blocks the freeze until it is approved again or removed. Fail closed: a version never holds a revision nobody approved.
- **An empty list cannot be frozen,** nor one that is the same as the newest version.
- **A frozen version never changes** (SET-02). There is no route that changes one. Its rows are written once, in one transaction, and name `(task, revision)` pairs that are themselves never changed.
- **What a version points at cannot be removed.** A repository holding a task in a frozen version cannot be removed while that version exists; the refusal says which sets. (A task is removed only with its repository.)
- **Editing a task, or changing a list, touches no frozen version** (SET-03). A test freezes, edits, and reads the version back.
- **"What changed" is worked out, not typed:** tasks added, removed, and changed to a newer revision since the version before. The note is the person's own words beside it.
- **A set's name is unique in the workspace.**

### Who may do what

| | Owner | Editor | Viewer |
|---|---|---|---|
| See sets, versions and their tasks | Yes | Yes | Yes |
| Create and change sets, freeze | Yes | Yes | No |
| Download a version | Yes | Yes | No, as with tasks |

### Routes

| Route | Does |
|---|---|
| `GET, POST /task-sets` | The sets, each with its counts and newest version; create one, optionally with tasks |
| `GET, PATCH, DELETE /task-sets/{id}` | One set with its working list, mix and versions; rename or describe; delete if nothing is frozen |
| `POST /task-sets/{id}/tasks` · `DELETE /task-sets/{id}/tasks/{task_id}` | Add tasks to the working list; remove one |
| `POST /task-sets/{id}/versions` | Freeze, with an optional note |
| `GET /task-sets/{id}/versions/{number}` | A version: its tasks at the revisions frozen, and what changed |
| `GET /task-sets/{id}/versions/{number}/download` | The version as one zip, a folder for each task, with a list of what is in it |

Four new tables (`task_sets`, `task_set_tasks`, `task_set_versions`, `task_set_version_items`) and one migration. No background job: freezing is a few rows.

The download goes through `utils/task_package.py`, like every other. A version one of whose packages can no longer be read is not downloaded in part.

### Frontend

**Task sets**, reached from the task library and shown under "Tasks" in the rail, as the artboard: the sets in a column on the left, each with its number of tasks and its state ("version 3 frozen", "draft, not frozen yet"); the chosen set on the right.

- **The set's summary:** its name, a pill saying "Version 3 frozen", "Changed since version 3" or "Draft", who made it, and the mix as the artboard's chips (by type, by size, parts of the code).
- **Freeze:** "Freeze version 4", with a field for the note. When a task blocks it, the page says which and why.
- **Tasks in this set:** the working list, each with its review status and "Remove". The artboard has no such list; without one nothing could be removed.
- **Versions:** the artboard's table without its last column: version, frozen (when and by whom), tasks, what changed. Each leads to the version's page, which lists its tasks at their frozen revisions and has "Download".
- **Task library:** with tasks ticked, "Add to a set" beside "Download", offering the existing sets and "New set". Only approved tasks can be ticked for it, as for download.

### Tests

- A set is created, renamed, and deleted while it has no version; a second set of the same name is refused.
- Only approved tasks can be added; another workspace's task is refused like one that does not exist.
- Freezing records each task's current revision; the numbers count up; an empty list, an unchanged list, and a list with an unapproved task are each refused.
- **A frozen version reads back the same** after a task in it is edited to a new revision, rejected in review, and removed from the list.
- "What changed" counts added, removed and changed.
- A repository with a task in a frozen version cannot be removed; one whose tasks are only in working lists can, and they leave those lists.
- The download holds exactly the frozen revisions, and is refused whole if a package cannot be read.
- Normal case, no session, another workspace, for each route; a viewer reads and cannot change or download.
- The pages: the list and the detail, the mix, freezing with and without a blocker, the versions, adding from the task library.

### Done when

- With `docker compose up`, an editor ticks approved tasks in the task library, makes a set of them and freezes version 1.
- After editing one of those tasks and approving it again, version 2 can be frozen, says one task changed, and version 1 still downloads the old revision.
- CI passes.

### As built

Verified on 1 December 2026 with every service running from its image under Docker Compose, on tasks real runs made.

| Checked | Result |
|---|---|
| A set made of three approved tasks | A draft, with its mix by type and its repository |
| Freezing it | Version 1; freezing again refused as unchanged |
| Adding a task that is not approved | Refused |
| Editing one of its tasks (a real edit, validated by the checks) | The task went to revision 2, awaiting review; the set showed as changed and could not be frozen |
| Approving the edit, then freezing | Version 2, recorded as one task changed |
| Reading both versions back | Version 1 holds revisions 1, 1, 1; version 2 holds 1, 1, 2 |
| Downloading both | Each a zip with a list of its contents. Version 1 has none of the reworded requirement; version 2 has it once |
| Deleting the set | Refused: it has a frozen version |
| Removing the repository its tasks came from | Refused, naming the set |
| In the browser | The sets and the chosen set, a version's page, and "Add to a set" in the task library offering the set |

To have three approved tasks, two tasks in the test workspace were approved by request as the test owner.

**Not clicked in the browser:** the freeze form, removing a task, creating and deleting a set, and the download button. They make the requests above, and their tests pass. Nobody has looked at these pages on a narrow screen.

Differences from the design:

- **The download's list of contents is a file named `task-set.json`** at the top of the zip: the set's name, the version, when it was frozen, and each task's folder, title and revision.
- **A version's page links each task to the revision that was frozen,** not to the task as it is now, and says when the task has moved on.
- **A new, empty set can be made on the Task sets page** as well as from the task library.

Details settled while building:

- **Four tables:** `task_sets`, `task_set_tasks` (the working list), `task_set_versions`, `task_set_version_items`. A version's item points at `(task, revision)` with a rule that forbids removing what it points at, which is what stops a repository in a frozen version from being removed even if the API's own check were missing.
- **A set with a version cannot be removed by the database either:** a version forbids removing its set.
- **Freezing holds the set and its tasks for the length of the request,** so two freezes cannot take the same number and a task cannot be edited between being found approved and being written down.
- **What changed is stored with the version** as three counts, worked out when it is frozen.
- **Tasks are checked before a set is made,** so a refusal leaves no empty set behind. A test found one left behind.
- **The working list keeps the order tasks were added in,** and a version keeps that order.
- **Task sets sit under "Tasks"** in the rail, and the top bar reads "Tasks / Task sets".

## P8. Evaluations

**Status:** built on 1 December 2026; see "As built" at the end of this section.

**When it is done:** an editor starts an evaluation of a frozen task set version against one or more models. Each model attempts every task from the requirement and the repository alone, and its change is judged by the task's own tests. The results page shows what each model solved and, for each task and model, solved or why not (EVA-01 to EVA-05, EVA-08).

This is the centre of Phase 3. Until now the product makes and curates tasks; this is what uses them.

The template's artboards are 7 (the result of an evaluation) and 14 (new evaluation).

### How a model works on a task

**Decided: the single-request solver the engine already has** (`engine/solver.py`), the one the blind-solve check uses. It makes two requests and cannot run code: shown the requirement and a map of the repository, it names the files it needs; shown those files, it returns its edits. `docs/TDD.md` lists this choice and recommends it as the start.

What that means for a result, said on the page: a model is measured on writing a correct change in one go, without running anything. A model that would have succeeded by trying, reading an error and trying again is counted as not solving the task. An agent with tools is a later slice; a result records how it was produced, so the two can stand side by side and are never mixed in one comparison.

### In scope

- Starting an evaluation: a frozen version, one or more models, attempts per task, a time limit per attempt.
- The job: every model attempts every task; each result is stored as it is decided; it can be stopped, and carries on after a worker dies.
- The results page, by model and by task, with the change each model wrote.
- The list of evaluations, and "Evaluate models on this set" on a task set.
- A notification when an evaluation you started ends.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Comparing two evaluations | Its own screen and rules (EVA-06, EVA-07) | P9 |
| Running one on a timetable | Schedules | P10 |
| Average cost per task, estimated cost and time | Cost is not recorded. The page shows tokens and time, which are | Usage and limits |
| An agent with tools | A different, much larger solver | A later slice |
| Evaluating tasks that are not in a frozen version (the template offers "all approved tasks") | A result must be about a list that cannot move (EVA-01) | Not planned |
| Several attempts or models at once | One worker runs one job, as for runs | When there is more than one worker |

### What is judged, and by what

- **A task is solved by a model only if every new test of the task passes and no reliably passing existing test breaks** (EVA-03). That is decided by running the tests in the sandbox and comparing results, by the same code as the blind-solve check. Nothing a model says decides it, including the model being evaluated.
- **The model is given** the requirement and the repository at the task's base commit, with a bug-fix task's defect planted. **It is never given** the reference patch or the new tests (EVA-02): they are not in the copy it reads, and the tests are written in only after it has answered.
- **A model may not add or change tests.** An answer that does is unusable.
- **The task is the frozen revision.** Its requirement, tests and expected results are read from the version, not from the task as it is now.
- **Fail closed.** No test report, an unreadable answer, a time limit reached, a model that could not be asked: each is "not solved", with its reason. Nothing is counted as solved without a passing run.

### Outcomes of an attempt

| Outcome | Shown as |
|---|---|
| Solved | "Solved" |
| Some new tests did not pass | "Failed · 2 of 6 tests" |
| A reliably passing existing test broke | "Failed · broke 1 existing test" |
| The answer could not be used (no edits that apply, tests changed, an unsafe path) | "Failed · answer could not be used" |
| The model could not be asked, or gave no answer | "Failed · model did not answer" |
| The time limit was reached | "Failed · timed out" |
| The evaluation was stopped first | "Not run" |

With more than one attempt, a task is solved by a model if any attempt solved it, and the page says on which. Each attempt is kept.

### Starting one

- **Task set version:** any frozen version in the workspace. Opened from a set, it is that set's newest.
- **Models:** the workspace's saved models and the server's own, as on the new-run form. A saved model whose last test did not pass is marked, and the summary warns (EVA-08).
- **Attempts per task:** 1 to 3. **Time limit per attempt:** 5 to 60 minutes, covering the model's requests and the test run.
- **The summary** shows tasks, models and attempts in total (tasks × models × attempts), and says that the requirement and parts of each repository are sent to every model chosen.
- **Limits:** at most 5 models and 500 attempts in one evaluation. One evaluation of a version at a time.

### Rules

- **An evaluation records what it used:** the version, each model's name and model name, the settings, and how the model worked. Never an endpoint or a key.
- **A saved model is opened as a run opens one:** its endpoint is checked again, its key decrypted in the worker, the key removed from anything stored or logged. A model that cannot be opened fails its attempts with that reason; the other models go on.
- **The job stores each result as it is decided,** and a second start finds them and carries on. It never asks a model again for a result it has.
- **A model's change is model-written code.** It runs only in the sandbox, with no network, and is shown on the page as data, as a patch is.
- **Stopping** ends it after the attempt in progress; what was decided is kept.
- **Its environment is the one the task's run used.** If that image is gone it is rebuilt, as for an edit.
- **Editors and owners start and stop; viewers read.**

### Routes

| Route | Does |
|---|---|
| `GET, POST /evaluations` | The evaluations, newest first; start one |
| `GET /evaluations/{id}` | One, with its models' totals and every task's result per model |
| `GET /evaluations/{id}/results/{result_id}` | One attempt: its outcome, the tests that did not pass, and the change the model wrote |
| `POST /evaluations/{id}/stop` | Stop it |

Two new tables (`evaluations`, `evaluation_results`), one migration, one job. The engine gains one function, beside the blind-solve check, that attempts a task with a solver and returns what was observed. The API and the worker agree on the job's name as for the others.

### Frontend

- **Evaluations**, a new entry in the rail as the template has it: a list (name, task set and version, models, state, when), which the template lacks, and "New evaluation".
- **New evaluation**, as artboard 14: "Tasks" (name, the version), "Models to compare" (checkboxes, with "Connection not tested" where it applies), "Rules" (attempts, time limit, and the sentence about what a model sees), and the "Summary" beside it with "Start evaluation".
- **An evaluation**, as artboard 7: the heading with its state; "Results by model" (tasks solved, solve rate as a bar with its number, average time, tokens); the three tiles "Solved by every model", "Solved by some models", "Solved by no model"; and "Results by task", a column per model. A cell leads to the attempt: what did not pass, and the model's change. While it runs, the page refreshes and shows how far it is, with "Stop".
- **A task set:** "Evaluate models on this set", and the versions table's "Evaluations" column.

### Tests

- A solver whose change makes the tests pass is "solved"; one that breaks an existing test, leaves a new test failing, changes a test, or gives an unusable answer is not, each with its outcome.
- The solver's copy of the repository holds neither the reference patch nor the new tests.
- The frozen revision is what is attempted, after the task has been edited.
- A model that cannot be opened fails its own attempts and the others go on; a key is in no result and no log.
- The job stores results as it goes, carries on after a second start without asking again, and stops when asked.
- Totals: solved per model, the three groups, any-attempt-solves.
- Starting: a version that is not frozen here, no model, too many attempts, and a second evaluation of the same version are each refused.
- Normal case, no session, another workspace, for each route; a viewer reads and cannot start or stop.
- The pages: the form's summary and warning, the results by model and by task, the tiles, an attempt's page with markup in a model's change shown as text.

### Done when

- With `docker compose up`, an evaluation of a real frozen version against a real model runs to the end, and the page shows which tasks it solved.
- A model saved with a wrong key fails its attempts with that reason while another model's results stand.
- Stopping one keeps what was decided.
- CI passes.

**The first of these spends real tokens:** two requests per task per model per attempt. For the three-task set in the test workspace and one model, that is six requests.

### As built

Verified on 1 December 2026 with every service running from its image under Docker Compose: one real evaluation of a frozen version of three real tasks, against the server's own model and a model saved with a made-up key.

| Checked | Result |
|---|---|
| The real evaluation | Ran to the end. The server's model solved 2 of 3 tasks, in about 11 seconds an attempt; its change for a solved task was 11 lines in the one file the task touches |
| The task it did not solve | "Answer could not be used": the block it asked to replace is not in the file. A genuine result of the single-request solver |
| The model with the made-up key | Each of its attempts failed with the provider's refusal, and the other model's results stood |
| The three groups | None solved by every model, two by some, one by none |
| A second evaluation of the same version while the first ran | Refused |
| An evaluation stopped while queued | Stopped, with nothing decided |
| The starter | Told "Evaluation finished" |
| Both keys, in every service's log and in the stored results | Not present |
| The results page and the new-evaluation form in the browser | By model, the three tiles, by task; the form with the models and the summary |

The real evaluation made six requests to the server's model and used 31,547 tokens as the model reported them. The made-up model's requests, an outline of the public `itsdangerous` repository, went to the endpoint it names and were refused.

**Not checked in the running product:** stopping an evaluation that is running, one that carries on after its worker is killed, more than one attempt per task, and an attempt's page in the browser. Their tests pass. Nobody has looked at these pages on a narrow screen.

Found while building, and fixed:

- **A refused key was recorded as "answer could not be used",** which says the model answered. The client raises a configuration error for a refused key, not a model error. Everything the solver raises, other than an unsafe path, is now "model did not answer". Found in the real evaluation; the results of that evaluation were stored before the fix and still say the old words. A later one of the same model says "model did not answer".
- **The attempts field could not be cleared and typed again.** It is a choice of 1, 2 or 3. A test found it.
- **The engine's role name was in a model's failure** ("the model endpoint for REASONING rejected the API key"). It is dropped.

Differences from the design:

- **"Evaluate models on this set" is on a set; the versions table has no "Evaluations" column yet.**
- **A model's tokens are shown as one number,** input and output together; the two are stored apart.
- **The average is per attempt, not per task,** which is what was measured.
- **An attempt that could not be made at all** (the repository could not be cloned, the frozen package could not be read) is "Not run · could not be attempted", beside the outcomes designed.

Details settled while building:

- **One job for an evaluation,** like a run: models one after another, each task in turn. `docs/TDD.md` had planned a job per task and model; with one worker that buys nothing, and one job is what makes "carries on from what it stored" simple.
- **Tasks made in one environment share one clone and one restored image.**
- **The engine's `attempt_task`** (`engine/evaluate.py`) is the only thing that decides an outcome. It never raises for a failed attempt.
- **What a model used for an attempt is its client's count after the attempt less before,** stored with the result, so it survives a second start.
- **A result records the revision attempted** and points at it with a rule that forbids removing it.
- **The API repeats three of the engine's names** (the outcomes, "solved", the solver) and the worker's key for the server's model; the test that holds the API to the engine covers them.
- **The change a model wrote is a diff worked out from the files it returned,** shown with the same viewer as a task's patch.

## P9. Comparing evaluations

**Status:** built on 1 December 2026; see "As built" at the end of this section.

**When it is done:** two evaluations of the same frozen version are put side by side: for each model, how many tasks it solved before and after, and every result that changed (EVA-06). Nothing else can be compared (EVA-07).

This is what a frozen version was for. The same tasks, at the same revisions, attempted twice: a difference is about the model, not about the tasks.

The template's artboard is 31, "Compare evaluations".

### In scope

- Comparing two completed evaluations of one version.
- Choosing them: from an evaluation's page, and on the comparison itself.
- By model: solved before and after, and the verdict in words.
- Every result that changed, and how many did not.
- What the two had in common and where their settings differed.
- Downloading the comparison.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Comparing evaluations of different versions or sets | The tasks differ, so a difference says nothing about a model (EVA-07) | Never |
| Comparing more than two, a trend over time | A chart over many runs is its own screen | With schedules, P10, if wanted |
| Saying whether a difference is real or chance | That needs repeated runs and a statistic the product does not have. The page says so in words | Later, if wanted |
| A notification when a model gets worse (NTF-02) | Needs evaluations that repeat | P10 |
| The "Evaluations" column on a task set's versions | Deferred from P8 | P10, with schedules, which is what fills it |

### What can be compared

- **Two evaluations of the same frozen version,** in the same workspace. Any other pair is refused, and is never offered.
- **Both completed.** One that was stopped or failed has results for only some tasks; putting it beside a whole one would show tasks as "got worse" for want of a result.
- **Both made the same way** (the single-request solver). When another way exists, results made differently are not compared.
- **Their settings may differ** (attempts per task, the time limit). The page says what each used, and says plainly when they differ, because more attempts alone solves more tasks.

The earlier of the two is the one started first, whichever order they are given in.

### What is compared

- **A model is matched by what it is in the workspace:** the same saved model, or the server's own. A model in only one of the two is listed as such and not compared. If the same saved model had a different model name at the two times (it was changed in between), both names are shown.
- **A task counts as solved by a model as on the results page:** if any attempt solved it.
- **A result changed** when a task was solved in one and not in the other. "Improved": not solved, then solved. "Got worse": solved, then not.
- **Not solved both times, for a different reason** (failed tests, then timed out) is not a change in what was solved. It is counted with "the same", and the page's count says what "the same" means.

### Rules

- **The comparison is worked out when it is asked for,** from stored results. Nothing is stored, and nothing a model said is weighed: it compares what the tests decided.
- **The download is a CSV:** a row for each task and model in both, with the outcome each time and the change. A task's title is model-written and is opened by spreadsheets: a cell that begins with `=`, `+`, `-` or `@` is written so that it is text, not a formula. It is sent to be saved, with `nosniff`.
- **Everyone who can read can compare. Editors and owners can download,** as with tasks.

### Routes

| Route | Does |
|---|---|
| `GET /evaluations/compare?a=…&b=…` | The comparison of two evaluations |
| `GET /evaluations/compare/download?a=…&b=…` | The same, as a CSV |
| `GET /evaluations?version_of=…` | The evaluations of the same version as one given, for choosing |

No new table, no migration, no job.

### Frontend

- **An evaluation's page:** "Compare with…", listing the other completed evaluations of the same version by date and name. Not shown when there is none.
- **Compare evaluations**, as the artboard:
  - the heading, with the set, the version and "the same N tasks, run twice";
  - "Earlier run" and "Later run", two selects of that version's completed evaluations, and "Download comparison";
  - "Tasks solved, by model": a card for each model with earlier → later "of N" and "Improved by 1 task", "Got worse by 2 tasks" or "No change". A model that got worse is marked in words as well as by its border;
  - "Results that changed", with "3 changed · 51 the same": task, model, the result each time in the results page's words, and "Improved" or "Got worse". Each result leads to its attempt;
  - "Reading this comparison": what the two had in common, where their settings differed, that a model's answers vary from run to run so a difference of one task can be chance, and that the model behind a name is the provider's and can change.

### Tests

- Two evaluations of one version compare: counts by model, each changed result with its direction, the count of the rest.
- Different versions, another workspace's evaluation, an evaluation with itself, one not completed, and one that does not exist are each refused.
- The earlier is the one started first, whichever is given first.
- A model in only one is listed and not compared; a model whose name changed shows both.
- Any-attempt-solves is used on both sides; "failed differently" is not a change.
- Differing settings are reported.
- The CSV has a row for each task and model, and a title beginning with `=` is written as text.
- Normal case, no session, another workspace; a viewer compares and cannot download.
- The page: the cards with their verdicts, the changed results, the counts, the chooser, the notes with a settings difference, and nothing to compare with.

### Done when

- With `docker compose up`, the real evaluation from P8 and a second real one of the same version are compared, and the page shows what changed for the server's model.
- An evaluation of the other version is not offered.
- CI passes.

**The second real evaluation spends tokens:** three tasks and one model, six requests, as the first did.

### As built

Verified on 1 December 2026 with every service running from its image under Docker Compose: the real evaluation from P8, and a second real one of the same version against the same model.

| Checked | Result |
|---|---|
| The second real evaluation | Completed; the server's model solved 2 of 3, as before |
| What an evaluation can be compared with | The two evaluations of that version, and no evaluation of the other version |
| The comparison | The first is the earlier whichever is named first. The server's model: 2, then 2, of 3. Nothing changed, three the same |
| The model saved with a made-up key | It took part only in the first, so it is listed as such and not compared |
| The download | A CSV with a row for each task |
| An evaluation of the other version | Refused: the tasks differ |
| In the browser | The comparison page, and "Compare with…" on an evaluation |

**A real change was not seen.** The model solved the same two tasks both times, so the real comparison shows "No change". That a changed result is found, named "Improved" or "Got worse", and counted is covered by tests. The second run was a real one: its answers differ a little from the first's, attempt by attempt.

The second evaluation made six requests to the server's model.

**Not checked in the running product:** choosing another pair with the two selects, the download button in the browser, and a pair whose settings differ. Their tests pass. Nobody has looked at this page on a narrow screen.

Differences from the design:

- **The download holds each outcome by its name** (`solved`, `tests_failed`), not in the page's words.
- **The route for the evaluations of the same version is a filter on the list,** `GET /evaluations?version_of=…`, as designed; it includes the evaluation asked about.

Details settled while building:

- **Nothing is stored.** The comparison is worked out from the two evaluations' results by the same rule as the results page: any attempt that solved the task counts.
- **A task with no result on one side is not compared.** A completed evaluation has a result for every task, so this does not arise; if it did, nothing is guessed.
- **The two comparison routes are declared before the route for one evaluation,** or "compare" would be read as an evaluation's id.
- **"Compare with…" is shown only on a completed evaluation that has another to be compared with.**
- **A cell of the CSV that begins with `=`, `+`, `-`, `@`, a tab or a carriage return is written with a leading apostrophe.**

## P10. Schedules

**Status:** built on 1 December 2026; see "As built" at the end of this section.

**When it is done:** an editor makes a schedule that starts an evaluation, a generation run, or a re-check of every repository, by itself, on a timetable. The list shows what each last did and when it starts next, and each can be switched off and on. When a scheduled evaluation finds a model solving fewer tasks than the time before, the people who asked to hear are told (SCH-01, SCH-02, SCH-04, SCH-05, NTF-02).

This is the last slice of Phase 3. It is what turns an evaluation from something a person remembers to run into a watch on the models.

The template's artboard is 32, "Schedules".

### In scope

- Schedules on a timetable, for three kinds of work: an evaluation, a generation run, a re-check of the workspace's repositories.
- The list, with last result and next start; switching off and on; changing and deleting.
- "Run now".
- The notification when a model gets worse, and the "Evaluations" column on a task set's versions (both deferred from P9).

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Starting "when a repository's branch changes" (the other half of SCH-01) | Needs the worker to ask each Git host for a branch's newest commit, with its credential, on a timer. A slice of its own | A later slice |
| Skipping when the spending limit is reached (SCH-03) | There is no spending limit: cost is not recorded | Usage and limits |
| A time zone for the workspace | Times are in UTC, and the page says so | With workspace settings, if wanted |
| An evaluation that follows a set's newest version | Two evaluations of different versions cannot be compared. A schedule names one version | Not planned |

### A schedule

| Field | |
|---|---|
| Name | Chosen by whoever makes it |
| What it does | One of the three kinds, with what that kind needs (below) |
| When | Every day, every week on a chosen day, or on the first day of every month; at a chosen hour and minute, UTC |
| On or off | Off: it starts nothing, and "Next" reads "Paused" |
| Made by | The person whose work it starts as |

**What each kind needs, and starts:**

| Kind | Chosen when it is made | Starts |
|---|---|---|
| Evaluation | A frozen version, models, attempts, time limit: the new-evaluation form's choices | An evaluation of that version, exactly as "New evaluation" would |
| Generation run | A repository and a run's settings: the new-run form's choices | A run on that repository at its newest ready check |
| Re-check | Nothing | An environment check of every repository in the workspace |

A schedule stores the choices, not the results of them: a saved model is named by what it is in the workspace, so a model removed since makes the scheduled start fail with that reason, as it would for a person.

### Rules

- **A scheduled start is the same start a person makes.** The rules for starting a run, an evaluation and a check are in one place, used by the API when a person asks and by the scheduler when a schedule is due. A schedule cannot start anything a person could not: an evaluation of a version that already has one in progress is refused the same way.
- **It starts work as the person who made it** (SCH-05), and only while that person is an editor or an owner of the workspace. If they have left, or are now a viewer, the schedule is paused with the reason, and starts nothing. A schedule is also paused when its maker is removed from the workspace, at that moment.
- **It never starts a second copy** (SCH-04). If the work it started last time is still going, this time is skipped and the schedule says so. It does not queue up behind it.
- **Each due time starts at most once.** The scheduler moves a schedule's next time forward in the same transaction that claims it, before starting anything, so a scheduler that runs twice, or dies half way, cannot start the work twice.
- **Times that were missed are not made up.** After the product has been down, a schedule starts once, at the next check, and then waits for its next time: not once for every time it missed.
- **What happened last is recorded on the schedule:** started (with what), skipped (and why), or could not start (and why), each with its time. A refusal's reason is the same text a person would have been shown.
- **A schedule that starts model work spends tokens with nobody watching.** The form says so, and the most frequent timetable is daily.
- **Editors and owners make, change and delete schedules; viewers see them.** Anyone who can change a schedule can change anyone's, but changing what it does makes them its maker: the work is then theirs.

### When a model gets worse

When a scheduled evaluation completes, it is compared with the last completed evaluation of the same schedule, by the rule of P9 (same version, any attempt that solved a task counts). For each model in both that solved fewer tasks than before, a notification is written: which model, how many before and now, leading to the comparison.

- **Who is told:** the schedule's maker, and every editor and owner who has not switched this kind off. It is a new kind in "What to tell me about".
- **It says what was measured, not what it means:** "solved 12 of 18, down from 14". The comparison page already says that one task's difference can be chance.
- Only a fall is told. A rise, or no change, is on the schedule's "Last time" line.

### Routes

| Route | Does |
|---|---|
| `GET, POST /schedules` | The schedules, with last result and next start; make one |
| `GET, PATCH, DELETE /schedules/{id}` | One; change it or switch it off and on; delete it |
| `POST /schedules/{id}/run` | Start it now, as its maker, by the same rules |

One new table (`schedules`), a column on runs and on evaluations saying which schedule started them, one migration. One new timed job, every minute, that starts what is due.

The rules for starting move from the routes into the data layer, where the scheduler can use them too. Nothing about them changes.

### Frontend

- **Schedules**, reached from Runs and shown under "Runs" in the rail, as the artboard: "Schedule" (name, made by), "What it does" (for example "Evaluate 3 models" / "on version 3 of Storefront"), "When" in words ("Every Monday, 03:00 UTC"), "Last time" (a link to what it started, with a line such as "No change from the time before" or "5 of 6 accepted", or why it was skipped), "Next", and the "On" switch. A paused schedule says why.
- **New schedule:** the name, what it does, then that kind's own choices (the same fields as the new-run and new-evaluation forms), and when. The summary says how often it will start and, for model work, that it spends tokens each time.
- **"How scheduled work behaves":** the artboard's notes, as they are true here: whose permissions, never a second copy, missed times are not made up, times are UTC.
- **A run's and an evaluation's page** say which schedule started them.
- **A task set's versions** get their "Evaluations" column, leading to that version's evaluations.

### Tests

- Each timetable gives the right next time, including month ends and a time already past today.
- A due schedule starts its kind of work, as its maker, and records what it started; a second pass of the scheduler does not start it again.
- A schedule whose last work is still going is skipped and says so; one whose maker left or became a viewer is paused with the reason; removing a member pauses their schedules.
- A start that a person would be refused is refused the same way, with the same words, and is recorded.
- Missed times start once.
- A scheduled evaluation that solved fewer tasks than the one before tells the right people once; one that solved as many or more tells nobody; one with no evaluation before it tells nobody.
- The starting rules behave as before for a person: every existing test of starting a run, an evaluation and a check still passes unchanged.
- Normal case, no session, another workspace, for each route; a viewer reads and cannot change.
- The pages: the list in words, the switch, the form for each kind, the notes.

### Done when

- With `docker compose up`, a schedule made in the browser for a re-check starts one by itself at its time, and the list shows it.
- "Run now" on an evaluation schedule starts an evaluation as its maker.
- A schedule whose work is still going skips its next time.
- CI passes.

**Cost to verify:** a re-check uses no model. One "Run now" of an evaluation schedule on the three-task set is six requests, as before.

### As built

Verified on 1 December 2026 with every service running from its image under Docker Compose.

| Checked | Result |
|---|---|
| A re-check schedule, made due | Started by itself within a minute: a check of each of the five repositories, requested as its maker. Its next time moved to its timetable's |
| A minute later | Still one start, and no further checks |
| Switching it off and on | Off: nothing next. On: a next time again |
| "Run now" on an evaluation schedule | Started a real evaluation as its maker, marked as that schedule's. It completed; the server's model solved 2 of 3 |
| "Run now" again while that evaluation was going | Refused: "The evaluation it started last time is still going." |
| The starter | Told "Evaluation finished" |
| A task set's versions | The number of evaluations of each |
| The Schedules page in the browser | Both schedules in words, with last time, next and the switch |

A schedule was made due by setting its next time in the database to a minute ago; nothing else was touched. The real evaluation made six requests to the server's model.

**Not checked in the running product:** a run schedule; a schedule paused because its maker left; the notification when a model gets worse (the model solved the same tasks as before); the new-schedule form, the switch and "Run now" as clicked in the browser. Their tests pass. Nobody has looked at this page on a narrow screen.

Found while building, and fixed:

- **A skipped time hid what the schedule had started before it.** After "Run now" was refused, the list no longer led to the evaluation the first "Run now" had started. The last thing a schedule started is now always given, with how it stands. Found in the running product.

Differences from the design:

- **What a schedule does cannot be changed.** Its name, its timetable and its switch can; to change what it does, delete it and make another. The design had changing it make the changer its maker.
- **Switching on a schedule the product paused makes it the caller's.** This is how a schedule whose maker has left is taken over.
- **A run schedule asks for a repository and a number of tasks;** the rest are the workspace's generation defaults when it starts, not a copy made when the schedule was made.
- **"Next" and "Last time" are shown in the reader's own time; "When" is said in UTC,** which is how it is stored.
- **A re-check skips a repository that is already being checked** and checks the rest.

Details settled while building:

- **The rules for starting are in `dal/starting.py`.** The three routes that start work call it and turn a refusal into their own error; the scheduler calls the same functions. Every test of starting that existed passed without a change to any test file.
- **The scheduler is one timed job, every minute, run by a worker** (`dal/schedules.run_due`). It takes one due schedule at a time under a lock another scheduler skips, moves its next time forward, starts its work and commits, and only then sends the jobs.
- **The next time is counted from now, not from the time that was missed.**
- **A bug while starting one schedule does not stop the others,** and does not leave that one due for ever.
- **The worker is given the names of its own models** from the same settings the API reads them from, so that "the server's model" means the same in a schedule as on the form.
- **"A model got worse" is a new kind of notification,** on by default, written when a scheduled evaluation completes. It compares with the last completed evaluation of the same schedule and version.
- **A run and an evaluation record the schedule that started them,** and their pages say so.

## P11. Usage and cost

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** the product records what model work cost, shows it, and can stop new model work when a monthly limit is reached. An owner sees what the workspace generated, how much passed, why the rest was rejected and what it cost, for a month and by repository (STG-05, STG-06, SCH-03, and the cost half of EVA-04 and HOM-01).

Until now the product records tokens and no cost, so five things are missing or reduced: the spending limit, a schedule skipping at it, the usage page, cost on an evaluation, and spend on the home page. Schedules made it matter more: they spend with nobody watching.

The template's artboards are 10 (usage and limits) and the "Spending" card of 8 (model providers).

### In scope

- A price for each model, and cost worked out from it when the work is recorded.
- A monthly limit for the workspace, with the choice to stop new model work when it is reached.
- The usage page: runs, tasks accepted, acceptance rate, evaluations, spend against the limit, tasks per week, why tasks were rejected, by repository.
- Cost on an evaluation's results and on the home page.
- Notifications when spending nears and reaches the limit, and when a schedule is skipped for it.

### Not in scope, and where it goes

| Left out | Why | Where |
|---|---|---|
| Estimated cost before starting a run or an evaluation | What a model will use is not known until it has answered. Nothing is invented | Not planned |
| Stopping work that is already going when the limit is reached | Tasks accepted so far would be the only thing lost; the limit stops what is new | Later, if wanted |
| Several currencies, invoices, payment | This is spend on the customer's own model accounts, not billing for the product | Phase 4 |
| Reading prices from a provider | Providers publish prices in different ways and change them | Later, if wanted |
| A workspace time zone | The month is the calendar month in UTC, and the page says so | With workspace settings |

### Prices

Cost cannot be measured, only worked out: tokens, which the model reports, times a price, which somebody states.

- **A saved model has two optional prices,** for input and for output, per million tokens. Its owner enters them beside its endpoint and model name.
- **The server's own models are priced by whoever runs the server,** in its settings, the same way.
- **A model with no price has no cost.** Its tokens are recorded and shown; its cost is unknown, and is shown as "not priced", never as nought.
- **One currency for the server,** stated by whoever runs it (`PRICE_CURRENCY`, by default US dollars), shown beside every amount. Prices in different currencies are never added together, because there is only one.

### Recording

- **Every piece of model work writes a line to one ledger:** which workspace, when, what it was for (a run and which agent, or an attempt of an evaluation), which model, the tokens in and out as the model reported them, and the cost at the price in force then, if there was one.
- **The line is written with the work it describes,** in the same transaction: an attempt's with its result, a run's when the run ends.
- **A line is never changed.** Changing a price changes what later work costs, not what earlier work cost.
- **The ledger outlives what it describes.** Removing a repository removes its runs; what they spent stays spent.
- **Work recorded before this slice is carried over with its tokens and no cost,** because no price was in force.

### The limit

- **An owner sets a monthly limit** and whether reaching it stops new model work. Set on the Model providers page, as the template has it.
- **"Reached" is the month's known spend at or over the limit.** The month is the calendar month in UTC.
- **When it stops new work, it is refused where all work starts** (`dal/starting.py`): a run or an evaluation started by a person, by a token or by a schedule is refused in the same words. A re-check uses no model and is never refused for it.
- **A model with no price cannot be counted against a limit.** While a limit that stops work is set, starting work with an unpriced model is refused, with that reason: fail closed. Without such a limit, unpriced models work as before, and the usage page says their spend is not counted.
- **Work already going is not stopped.** The limit is checked when work starts, so the month can end a little over it: by what was already running.
- **A schedule refused for the limit is skipped and its maker is told** (SCH-03), once for each month.
- **Owners are told when the month's spend passes 80% of the limit and when it reaches it,** once each a month.

### The usage page

For a month, chosen from the months that have anything in them:

- **Tiles:** runs, tasks accepted, acceptance rate ("96 of 119 decided"), evaluations.
- **Model spend against the monthly limit:** the amount, the percentage as a meter with its number, the limit and when the month ends; "Change limit". With no limit: the amount alone. With unpriced work in the month: how many tokens are not counted.
- **Tasks per week:** accepted and rejected, as bars with their numbers.
- **Why tasks were rejected:** by the check that failed, for tasks rejected by the checks after every repair attempt.
- **By repository:** runs, accepted, rejected, acceptance rate, spend.
- **By model:** tokens and spend, with "not priced" where it applies. The template has no such table; without it nobody can see which model the money went on.

A removed repository's past spend is in the totals and in the table under its name as it was.

### Who may do what

| | Owner | Editor | Viewer |
|---|---|---|---|
| The usage page, prices, the limit | Yes | No | No |
| The month's spend on the home page; cost on an evaluation | Yes | Yes | Yes |

### Routes

| Route | Does |
|---|---|
| `GET /usage?month=YYYY-MM` | The usage page's figures for a month, and the months there are |
| `GET, PUT /spending-limit` | The limit and whether it stops new work |
| The model routes | A saved model's two prices, in and out |
| The home, evaluation and attempt routes | Gain cost |

One new table (the ledger), prices on a saved model, the limit on the workspace, a cost on a run and on an evaluation result; one migration that carries earlier usage into the ledger, with a test on rows.

### Frontend

- **Settings → Usage and limits,** in a new "Oversight" group, as artboard 10 with the "By model" table added.
- **Model providers:** two price fields on a saved model, and the template's "Spending" card: the limit and "Stop new runs and evaluations when the limit is reached".
- **Home:** the "Model tokens used" tile becomes "Model spend", with the tokens beneath.
- **An evaluation:** "Cost" beside "Tokens used" by model, and on an attempt.
- **A refusal for the limit** on the new-run and new-evaluation forms reads as any other refusal, and says who can change the limit.

### Tests

- Cost is tokens times the price in force when the work was recorded; a price changed afterwards does not change it; no price gives no cost, not nought.
- A ledger line is written with a run's end and with each attempt, in the same transaction, once.
- The month's spend counts this workspace and this month only, and survives the removal of a repository.
- With a limit that stops work: a run and an evaluation are refused at the limit, by a person and by a schedule, in the same words; a re-check is not; an unpriced model is refused; work under the limit starts.
- With a limit that only warns, and with none, nothing is refused.
- Owners are told at 80% and at the limit, once each a month; a schedule's maker is told once that it was skipped.
- The usage figures: acceptance rate, rejection reasons by check, per repository, per model, tasks per week.
- The migration carries earlier runs and attempts into the ledger with their tokens and no cost.
- Normal case, no session, another workspace; an editor cannot read the usage page or set the limit.
- The pages: the meter with its number, "not priced", the tables, the price fields, the spending card.

### Done when

- With `docker compose up`, a saved model given a price costs something when an evaluation uses it, and the usage page, the evaluation and the home page show that amount.
- A limit below the month's spend, set to stop work, refuses a new evaluation and makes a schedule skip.
- The server's unpriced model shows as "not priced", and is refused while that limit is set.
- CI passes.

**Cost to verify:** one small evaluation with a priced model: six requests, as before. The prices used will be made up for the test and said to be.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose. The prices and limits used were made up for the check, and were removed afterwards.

| Checked | Result |
|---|---|
| Migration 0017 on the data already there | Earlier usage carried into the ledger: 9 lines from runs and 9 from evaluation attempts, with their tokens and no cost. The tokens in the ledger equal the tokens on the attempts |
| A saved model given a price of 3 in and 15 out for a million tokens | Saved without its key; its last test was kept. Half a price was refused |
| One real evaluation with that model | Completed. 27,812 tokens in and 3,606 out; cost recorded as 0.137526, which is those tokens at that price |
| The usage page, the home page, the evaluation | Each showed that amount. Work by models with no price was shown beside it as tokens, never as nought |
| A limit below the month's spend, set to stop work | A new evaluation with the priced model was refused: the limit was reached. One with the server's own model, which has no price, was refused for that |
| A schedule using the priced model, run twice at the limit | Skipped both times, left switched on, and its maker told once |
| A re-check schedule at the limit | Started: it uses no model |
| The price removed afterwards | The spend already recorded stayed as it was |
| The pages in a browser | Usage and limits, and the Spending card on Model providers |
| Keys | In no log line and no ledger line; the ledger holds no address |

The real evaluation made six requests to the saved model.

**Not checked in the running product:** a generation run writing its lines with a cost (the real work was an evaluation; a run's lines are tested); the notifications at 80% of the limit and at the limit (the limit was set after the money was spent, so no line crossed a threshold); the server's own models given a price through its settings; the price fields and the limit as typed in a browser (they were set through the API); a month other than the present one. Their tests pass. Nobody has looked at these pages on a narrow screen.

Differences from the design:

- **A run's usage goes to the ledger as the run goes,** each time its usage is stored (when the proposals are kept, when each task is decided, when it ends), as what was used since the time before. The design had one line when the run ends. A long run therefore counts against the limit while it is still going.
- **A run that fails now records what it used up to the failure.** Before, only what had been stored with its last finished step was kept.
- **A run's page does not show its cost.** The cost is in the ledger and on the usage page, by repository and by model. The design gave a run a cost of its own.
- **A schedule refused because a model has no price is recorded as refused, not skipped.** Skipped is for the limit having been reached, which ends by itself with the month.
- **The period is a month.** The template also offers "Last 90 days"; the limit is monthly, and so is the page.
- **Setting a limit that is already passed tells nobody.** Owners are told when a piece of work takes the spend past a threshold; the owner who sets the limit sees the spend beside it.
- **A removed repository's runs and tasks are gone from the counts;** what it spent stays, under its name.

Details settled while building:

- **Cost is kept to a millionth of the currency** and sent as decimal text, so nothing is lost on the way to the page. The page shows two decimals, or up to four for an amount under one.
- **The server's own models are priced by `<ROLE>_PRICE_INPUT` and `<ROLE>_PRICE_OUTPUT`.** A role that names its own model does not take the `DEFAULT_MODELS_` prices: a price belongs to a model. A price that cannot be read stops the API and the worker at start-up; it is not treated as no price.
- **The API and the worker read those prices in one place** (`utils/pricing.py`), and a test holds the two together.
- **The limit is the last reason given.** It is asked when everything else about a start is in order.
- **Changing a price does not forget the model's last test,** and does not need its key.
- **An editor sees whether a saved model is priced;** only an owner sees the prices.
- **A rejected task is counted under the first hard check that failed.** A soft check that failed is not why it was rejected.
- **Weeks run Monday to Sunday,** cut off at the month's first and last day.
- **Two new kinds of notification,** both on by default: the spending limit, and a schedule skipped for it.

## P12. SWE-bench style export

**Status:** built on 29 November 2026; see "As built" at the end of this section. This is the slice earlier sections call P4b.

**When it is done:** an editor downloads a frozen version of a task set, or one approved task, as records in the shape SWE-bench uses: one line of JSON for each task, with the repository, the base commit, the requirement, the reference patch, the tests as a patch, and the names of the tests that must go from failing to passing and of those that must keep passing (TSK-09).

Many tools that evaluate coding models read this shape. The product already has everything a record needs, in each stored package.

### What it is, and what it is not

- **It is the record shape.** The field names and their meaning are SWE-bench's.
- **It is not a claim that the official SWE-bench harness will run these records as they are.** That harness knows how to install and test a fixed list of repositories; ours are not on it. Each record therefore also carries how its own repository is installed and tested, and the download says this in its README. Nothing in the product or its documents says "SWE-bench compatible".
- **The field list is checked against SWE-bench's published description of its dataset when this is built,** not taken from memory. If it differs from the list below, the published one wins and this section is corrected.

### A record

| Field | From |
|---|---|
| `instance_id` | The repository and the task: `owner__name-<task>-r<revision>`. Unique within a download |
| `repo` | `owner/name`, from the repository's address; the address without credentials when it has no such form |
| `base_commit` | The package's base commit |
| `problem_statement` | `instruction.md`, as it is |
| `patch` | `solution/patch.diff`, byte for byte |
| `test_patch` | The package's test files, as a patch that adds them |
| `FAIL_TO_PASS` | The package's fail-to-pass tests |
| `PASS_TO_PASS` | The new tests that already passed without the patch, and the existing tests that passed reliably when the environment was checked |
| `created_at` | When the revision was made |
| `hints_text`, `version`, `environment_setup_commit` | Empty, empty, and the base commit: SWE-bench's own fields, which have no other meaning here |
| `task_factory` | Ours, kept apart under one key: task id and revision, type and size, Python version, install command, test command, and how test names are written |

- **Test names are written as they were validated:** `module.path::test_name`, the form the test report gives. They are not rewritten into another form. Rewriting needs to know which part of a name is a file and which a class, and a guess would name a test that does not exist. The record says which form it uses.
- **What is validated is what is exported.** A record is built only from a stored package that passes the same check the page and the package download go through (`utils/task_package.py`); the patch is the validated patch.

### Left out, and said so

| Left out | Why |
|---|---|
| Bug-fix tasks | Their starting state is the base commit plus a planted defect. The record shape has no place for that, and a reader who ignored an extra field would get a task whose tests already pass. They are listed in the download as left out, with this reason |
| A task whose package cannot be read | As everywhere: fail closed. Listed as left out |
| Running the official harness | See above |
| Pytest's own form of test names | See above. Later, if the environment check records each test's file |
| Export of an arbitrary selection from the library | A frozen version is the unit that is evaluated and compared. One task can be exported on its own |

A download in which every task was left out is refused, saying why.

### The download

A zip holding `tasks.jsonl` (one record a line), `README.md` (what the records are, what they are not, and how to reproduce one by hand), and `manifest.json` (the set, the version, how many records, and each task left out with its reason).

### Routes

| Route | Does |
|---|---|
| `GET /task-sets/{id}/versions/{n}/download?format=swe-bench` | The version as records. Without `format`, task packages as now |
| `GET /tasks/{id}/download?format=swe-bench` | One task as a record, by the rules its package download already has |

No new table. The records are built by `utils/swe_bench.py`, plain code with no model, from the package's own files.

### Frontend

- A frozen version's page: "Download" offers two things, "Task packages" and "SWE-bench style records", with one sentence on what the second is and is not.
- A task's page: the same choice, for an approved task.
- A version with bug-fix tasks says how many will be left out before the download.

### Tests

- A record's fields from a package: each field's source; the patch byte for byte; the test patch adds exactly the package's test files and applies to an empty tree; names unchanged.
- The same package always gives the same record.
- A bug-fix task is left out with its reason; a package that cannot be read is left out; all left out is refused.
- **A record is enough to reproduce its task:** on the fixture repository, the base commit plus `test_patch` fails exactly `FAIL_TO_PASS`, and adding `patch` passes them and every `PASS_TO_PASS`. Run by the engine's own validation, with no model.
- Nothing private in a record: no credential in `repo`, no endpoint, no person.
- Normal case, no session, another workspace, a viewer, a task that is not approved.
- The page: the choice, the sentence, the count left out.

### Done when

- With `docker compose up`, the real frozen version downloads as records, and one record is reproduced by hand in a container: its failing tests fail at the base commit with the test patch, and pass with the patch.
- CI passes.

**Cost to verify:** no model request.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose. No model was asked anything.

| Checked | Result |
|---|---|
| The field list | Read from SWE-bench's published dataset card before building. It is the list in this section |
| The real frozen version, downloaded as records | A zip of `tasks.jsonl`, `README.md` and `manifest.json`: two records, and the version's one bug-fix task listed as left out with the reason |
| One record reproduced by hand | A fresh clone of the repository at `base_commit`, `test_patch` applied with `git apply`, installed and tested in a `python:3.12` container with the record's own commands. Before the patch: none of the 14 `FAIL_TO_PASS` tests passed. With `patch` applied: all 14 passed, and all 299 `PASS_TO_PASS` tests passed |

**Not checked in the running product:** the download buttons as clicked in a browser; one task downloaded on its own. Their tests pass.

Differences from the design:

- **A package that cannot be read refuses the whole download;** it is not left out and listed. That is the rule the package download already has: a version is never downloaded in part. Only a bug-fix task is left out.
- **One task is downloaded from the route its package already has,** `GET /tasks/{id}/package?format=swe-bench`. A bug-fix task answers that it cannot be written in this shape, and its page does not offer it.
- **`repo` is `owner/name` for any host whose address has exactly those two parts,** not only for one host.

Details settled while building:

- **The records are built by `utils/swe_bench.py`** from the package's own files: `task.toml` for the repository, the commit, the commands and the tests that must start to pass; `evidence.json` for the existing tests that passed reliably.
- **The test patch adds files and nothing else.** The engine only accepts tests in files that did not exist.
- **A record's lists never share a test.**
- **The same input gives the same bytes,** as every download here does.
- **A test proves the claim end to end:** a task accepted by a real run of the engine on the fixture repository, written as a record, and worked through as the README says.

## P13. Schedules that start when a branch changes

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** a schedule can start when a repository's branch gets a new commit, as well as on a timetable. This is the other half of SCH-01.

### What it can start

| When the branch changes | Does |
|---|---|
| Re-check | Rebuilds and re-tests that repository at the new commit |
| Re-check, then generate | The same, and when that check is ready, starts a run of the chosen number of tasks on it |

- **A run always follows a check.** A run uses the commit of the repository's newest ready check, so generating "on the new commit" means checking it first. If the check fails, no run starts, and the schedule says so.
- **An evaluation is not offered.** It attempts a frozen version, which no branch changes.

### How a change is noticed

- **A worker asks the Git host for the branch's newest commit,** every fifteen minutes, without cloning. It compares the answer with the commit the schedule saw last.
- **The first look only records the commit.** Making a schedule starts nothing.
- **Several commits between two looks are one change.** The work starts once, on the newest.
- **Asking goes through the same rules as cloning** (`utils/git_address.py`): the address is checked again, a credential goes only to the host it was saved for and is decrypted only in the worker, and nothing it answers is stored or logged without the secret taken out.
- **A repository pinned to a commit cannot be watched:** a commit never changes. Refused when the schedule is made. No branch named means the repository's default branch.
- **A host that cannot be asked** (no network, a credential that no longer works) is recorded on the schedule, in words, and asked again next time. It starts nothing.
- **No webhook.** A Git host calling the product needs an address reachable from the internet and set-up at each host. Later, if fifteen minutes is too slow.

### Rules that stay

Everything a timetable schedule holds to: it starts work as its maker and is paused when they can no longer start work; never a second copy; refused in the words a person would be; skipped at the spending limit; each change starts at most once, because the commit seen is moved forward in the transaction that claims the schedule, before anything starts.

### Data and routes

- A schedule gains its trigger (timetable or branch), the repository it watches, the commit it saw last, when it last looked, and the check it is waiting on.
- `POST /schedules` and `PATCH` take the trigger. A branch schedule has no timetable; switching it on again takes the branch as it is then, so changes made while it was off start nothing.
- One more timed job, or one more step of the existing one: look at the branches that are due, and start the runs whose checks have become ready.

### Frontend

- New schedule: "When" is "On a timetable" or "When a branch changes"; the second asks for the repository and what to do.
- The list: "When main of itsdangerous changes"; "Next" says "Watching", with when it last looked and the commit it saw; a failed look is shown where "Last time" is.

### Tests

- The first look records and starts nothing; the same commit again starts nothing; a new commit starts once; several commits start once.
- "Then generate": the run starts when the check is ready, by the starting rules; not when it fails; not twice.
- A host that cannot be asked starts nothing and says why, with no secret in what is stored.
- The address is checked again; a credential is sent only to its host.
- Maker removed, work still going, spending limit: as for a timetable.
- A pinned commit is refused; an evaluation with a branch trigger is refused.
- Routes: normal, no session, another workspace, a viewer.
- The form and the list.

### Done when

- With `docker compose up`, a schedule watching a branch of a repository I control starts a re-check within fifteen minutes of a push, once, and not again without another push.
- CI passes.

**To verify for real I need a repository whose branch I can change.** I would use a small public repository made for the test, or a local Git server in the test stack; I will say which before building. No model request for a re-check; "then generate" with one task would make a handful.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose, against a public repository on its real host.

| Checked | Result |
|---|---|
| A schedule watching a repository's default branch | Within a minute the worker asked the host and recorded the newest commit, the same commit the host gives when asked directly. Nothing was started |
| The commit it had seen set back, as if the branch had since moved | At the next look: one check of the repository started, as the schedule's maker |
| Looked at again with no change | Still one start, and no further check |
| The repository pointed at a branch that does not exist | "The repository has no branch or tag named …", shown on the schedule; nothing started |
| "Re-check, then generate" | The change started a check and the schedule said a run would follow. When the check was ready, one run started, as its maker and marked as the schedule's. It was stopped at once, after one model request |
| Keys | In no log line |
| The list in a browser | A watching schedule, with when it last looked and the commit it saw |

**How a change was made.** I cannot push to that repository. The commit the schedule had seen was set back in the database, and nothing else was touched; the question to the host, the comparison and everything after it were real. **A local Git server was not used,** though the design offered one: the product talks to Git hosts only over https on the public internet, and a setting to relax that for a test would be a way round the rule in every installation.

**Not checked in the running product:** a real push to a watched branch; a private repository looked at with its credential; a generated run going on to its end; the form as clicked in a browser. Their tests pass. Nobody has looked at this on a narrow screen.

Differences from the design:

- **Looking is a step of the every-minute job,** not a job of its own. Each branch is looked at when fifteen minutes have passed since it last was.
- **A repository that is already being checked is not checked twice.** A re-check is skipped; "then generate" waits for the check that is going and runs after it.
- **Removing a repository removes the schedules that watch it.**
- **A tag can be watched as well as a branch:** an annotated tag is followed to its commit.
- **Only a full commit is refused when the schedule is made.** A short one cannot be told from a branch's name; the first look then says there is no such branch.

Details settled while building:

- **The host is asked with `git ls-remote`,** given the options a clone is given: only https, no redirect, the address that was checked, and the branch by its full name so that nothing a person wrote is read as an option (`utils/git_address.remote_commit`).
- **The comparison is made under a lock on the schedule,** in the transaction that moves the commit seen and starts the work. Two workers that ask at the same moment start one piece of work.
- **The question is asked with no transaction open.** It can take a minute.
- **A failed look keeps what was seen before,** so a change made while the host could not be reached is still noticed.
- **An unexpected failure is recorded without its text.**
- **The run that follows a check is started by `dal/schedules.start_waiting`,** by the rules for starting any run: its maker's permissions, the spending limit, the workspace's defaults.
- **Switching the schedule off forgets what it was waiting for;** switching it on forgets what it had seen.

## P14. Audit log

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** an owner opens Settings → Audit log and reads who did what in the workspace: runs and evaluations started and stopped, tasks reviewed and edited, what was downloaded, and every change to settings and access. They filter it by person, kind and period, and download it. Nothing in the product can change or remove an entry (STG-10, SEC-09, DAT-03).

The template's artboard is 22.

### What is recorded

An entry is written when someone changes something or takes something out. Reading a page is not recorded.

| Kind | Actions |
|---|---|
| Runs | Started, stopped. A repository added, removed, re-checked, its check's commands changed |
| Evaluations | Started, stopped |
| Task review | Approved, rejected in review; an edit submitted; an earlier revision restored. A task set created, changed, frozen, removed |
| Exports | Packages downloaded (one task, a selection, a frozen version); SWE-bench style records downloaded; a comparison downloaded; the audit log downloaded |
| Settings and access | A member invited, an invitation revoked, a member joined, a role changed, a member removed. A model saved, changed, its key replaced, removed; the default models; a model's price. A source credential saved, replaced, removed. Generation defaults. The spending limit. An API token created or revoked; the token rules. A schedule made, changed, switched off or on, removed |

- **Work a schedule or a token starts is recorded too,** with what started it: "Ada, through the schedule Weekly benchmark"; "API token · CI pipeline".
- **Not recorded, and where it goes:** signing in and out, password changes and sessions are about an account, not a workspace; they belong with the account's own "recent activity", a later slice. What a worker does by itself (a check finishing, a run failing) is in the run's own events, not here.

### An entry

- **When,** set in code.
- **Who:** the person, by id and by their name as it was; and the API token's name or the schedule's name, if one acted for them. A person who has since left is still named.
- **What:** the action, as a short code the page turns into words, and its kind.
- **On what:** the thing's type, id and name as it was, so the entry still reads after the thing is gone. A link is offered only while the thing exists.
- **A few facts** where they say what changed: the role given, the number of tasks downloaded, the limit set, which settings changed.

Rules:

- **Never a secret.** No key, token value, password, access token or link's secret, and no endpoint. "Replaced the key of Main model" says that it happened, not what the key is. The facts of an entry are built field by field from a fixed list for each action; nothing a request sent is copied in as it came.
- **Names are stored facts, shown as text.** A task's title is model-written: it is shown as data, and written to the download through `csv_cell`.
- **Written with the change it describes,** in the same transaction, by one function (`dal/audit.record`). A change that fails leaves no entry; an entry is never written for a change that did not happen.
- **A refused request is not recorded.** The log is of what was done.

### It cannot be changed

- **There is no route, and no function, that changes or removes an entry.** A test scans for one.
- **The database refuses too.** A trigger on the table rejects every update and every delete, so a mistake in the product, or a hand on the database through the product's own account, cannot rewrite the record. Entries name people and things by plain ids, not by references the database would have to follow when those are removed.
- **One exception, for retention.** If whoever runs the server sets `AUDIT_RETENTION_DAYS`, the scheduler removes entries older than that, through the one function allowed to. Unset, entries are kept for as long as the workspace exists. The page says which it is; no period is invented.

### Reading it

Owners only.

- **Filters:** person or token; kind of action; period (the last 7 days, the last 30 days, or two dates). Newest first.
- **"Load more"** for the next entries, and how many match.
- **Download:** the entries that match the filters, as a CSV, written with `csv_cell`. The download is itself recorded.
- **It starts when this is built.** Earlier changes were not recorded and are not reconstructed; the page says from when its entries begin.

### Routes

| Route | Does |
|---|---|
| `GET /audit?actor=&kind=&from=&to=&before=` | A page of entries, the people and tokens that can be filtered by, how many match, and whether there are more |
| `GET /audit/download` | The same filters, as a CSV |

One new table, `audit_entries`, with its trigger; one migration. Entries are written from the routes that make each change, and from `dal/starting.py` for work a schedule starts, so that the scheduler's starts are recorded by the same code as a person's.

### Frontend

- **Settings → Audit log,** under "Oversight", as artboard 22: the three filters, the table (When, Who, Action, On), "Download log", and under it how many entries match, from when entries begin, and how long they are kept.
- Differences from the template: "Evaluations" among the kinds; a custom period has its two date fields; "Load more"; the date is written in full, because a log is read months later.

### Tests

- Each recorded action writes one entry, with the right person, kind, target and facts; through an API token and through a schedule it says so.
- A refused or failed change writes none.
- No entry holds a secret: every route that takes one is called with a marked value, and the table is searched for it.
- An entry cannot be updated or deleted: through the database directly, both are refused. No route or function does either; a scan checks.
- Retention: unset removes nothing; set, only older entries go, and only through the one function.
- Filters, paging and the count; another workspace's entries are never seen; a removed member and a removed thing are still named.
- The download: the filtered entries, formula-like text written as text, and itself recorded.
- Normal case, no session, another workspace; an editor and a viewer are refused.
- The page: filters, words for each action, a link only where the thing exists, the notes under the table.

### Done when

- With `docker compose up`, real actions (a run started and stopped, a task approved, a download, a member invited, a key replaced) appear in the log with the right person and words, and the log downloads.
- An update and a delete tried directly on the table are refused by the database.
- No secret used during the check is in the table.
- CI passes.

**Cost to verify:** at most one model request: a run started and stopped at once.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose. The key and the address used were made up for the check.

| Checked | Result |
|---|---|
| A run started and stopped; a task approved; a task and a frozen version downloaded; someone invited and the invitation revoked; a model's key replaced; the spending limit set and removed | Ten entries, each under the right person, kind and words, naming what it was done to |
| An entry's target | Offered as a link where the thing exists; named, without a link, where it has no page or is gone |
| Filters | By kind: 2 for runs, 5 for settings and access |
| The download | A CSV of the ten entries; the download was itself the next entry |
| An update, a delete and a truncate sent directly to the database, through the product's own account | Each refused: "audit entries cannot be changed or removed". All entries still there, unchanged |
| The made-up key and the invitation link's secret | In no entry; no address in any entry |
| The page in a browser | The filters, the table, and the notes under it |

The run was stopped before it asked a model anything.

**Not checked in the running product:** work started with an API token or by a schedule (their entries are tested); a member joining; retention with a period set; the filters and "Load more" as clicked in a browser; more than one page of entries. Nobody has looked at this page on a narrow screen.

Differences from the design:

- **The words of an entry are built by the API,** in one place (`dal/audit.describe`), from the entry's stored facts. The page and the download then say the same thing; the design had the page turn a code into words.
- **A download of more than 20,000 entries is refused,** saying how many there are and to choose a shorter period. It is never cut short without a word.
- **A change that changes nothing is not recorded:** saving the same value again, or stopping something that has already stopped.
- **A rejection's note is not copied into the log.** It is prose a person wrote, and stays with the review.
- **Adding a repository is one entry,** though it also starts the first check.
- **"Run now" on a schedule has no entry of its own:** what it starts is recorded, with the schedule's name.
- **The period also offers "All".**

Details settled while building:

- **Each action has a fixed list of facts it may hold** (`dal/audit.ACTIONS`). A fact that is not on the list, or an action nobody declared, is an error: nothing a request sent can be copied in as it came.
- **Three triggers protect the table:** updates and deletes of rows, and emptying the table. Retention's one deletion says so to the database for its own transaction.
- **A workspace with entries cannot be removed by the database,** so a record is not lost by removing what it describes. People and things are named by plain ids and by their names as they were.
- **A test lists every route that changes something in a workspace** as recorded, or as not recorded with the reason. A new route fails that test until someone decides.
- **A retention period that cannot be read stops the API and the worker at start-up.** It is not taken as "keep nothing" or as "keep all".
- **Periods are whole days in UTC.**

## P15. Email

**Status:** built on 29 November 2026; see "As built" at the end of this section.

**When it is done:** the product sends mail. An invitation reaches the person invited; someone who forgot their password resets it themselves; and a person can choose to be told by email about the things they are already told about in the application (ACC-02, NTF-03).

Today an owner copies an invitation's link and sends it by hand, a forgotten password needs someone to run a command on the server, and a notification reaches only someone who is looking.

The template has no artboard for this. What it adds to existing screens is listed under "Frontend".

### How mail is sent

- **Over SMTP,** which every mail service and every company's own server accepts. Whoever runs the server sets `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_SECURITY` and `MAIL_FROM`. Changing provider is a change of settings.
- **Encrypted in transit unless told otherwise.** `SMTP_SECURITY` is `starttls` (the default) or `tls`. `none` exists for a mail catcher on the same machine and must be chosen in so many words; a server that does not offer encryption is otherwise refused, not fallen back to.
- **By a worker, never by the API.** The API stores the message, commits, and sends a job by name, as it does for everything else. Only the worker holds the mail server's password.
- **Plain text.** No HTML, no images, no tracking.
- **No new dependency:** the standard library speaks SMTP.

### When mail is not set up

Fail closed, and say so. Nothing pretends to send.

- An invitation works as it does today: the link is shown once, to be copied. The page says mail is not set up.
- "Forgot your password?" says that this server cannot send mail and that whoever runs it can reset the password.
- Notifications by email cannot be switched on.

### The three kinds of message

**An invitation.** When an owner invites someone, the message goes to that address with the link. The link is still shown once to the owner as well.

**A password reset.**

- On the sign-in page, "Forgot your password?" asks for an address.
- **The answer is the same whether or not there is such an account,** and takes the same time, so the form cannot be used to find out who has one.
- If there is one, a message goes to it with a link that works once and for one hour. Only a hash of the link's secret is stored, and the secret travels in the part of the address after `#`, as an invitation's does.
- Following it, the person sets a new password. Every session they have ends, and their API tokens are revoked, as when a password is changed.
- **Asking is counted,** by address and by where the request came from, under the same guard as sign-in. If asks cannot be counted, none is accepted.
- A new ask replaces an earlier link. Using a link, or changing the password any other way, ends every link.
- The command an operator runs stays, for a server without mail.

**A notification.** Each person chooses, for each kind of event, "in the application" and "by email" (NTF-03). Email is off until they switch it on.

- A mail is written when the notification is, in the same transaction: both or neither.
- Its words are the notification's own, built by code from stored facts, with the link to the page it is about and a line saying where to switch it off.
- One mail for one notification. No digest.

### A message that carries a secret

An invitation and a password reset hold a link's secret, and the product stores only hashes of those. A message waiting to be sent would break that.

- **The secret is encrypted while the message waits,** with the server's keys (`utils/crypto.py`), and decrypted only in the worker, at the moment of sending. It is removed from the record once the message has gone, or has been given up on.
- **Without `ENCRYPTION_KEYS`, a message with a secret is refused,** and the product behaves as when mail is not set up. A secret is never stored in the clear to get a mail out.

### Sending, and when it fails

- A message is tried up to five times over about an hour, then marked failed with the mail server's reason, with the password taken out.
- A message that fails is not an error to the person who caused it: the invitation exists and its link was shown; the reset answer is the same either way.
- An owner sees, on the members page, that an invitation's mail could not be sent, with the reason.
- The messages themselves are kept for thirty days, without their secrets, then removed.
- **Not built:** reading bounces. A mail the server accepted and later returned is not noticed.

### What is never in a mail

- A password, a key, an access token, an API token.
- Anything a model wrote. A notification's text is already held to that.
- Anything a person typed into a field that becomes a header: an address and a subject are single lines, checked.

### Data and routes

- One new table, the messages to send: who to, which kind, the subject and the text, the encrypted secret if any, how it stands, the tries, the reason it failed.
- One new table, the reset links: the person, the hash, when it ends, when it was used.
- The preference a person sets for "by email" already has its column.

| Route | Does |
|---|---|
| `POST /auth/password-reset` | Ask for a reset. Always the same answer |
| `POST /auth/password-reset/confirm` | Set a new password with a link's secret |
| `GET /mail` (owners) | Whether mail is set up, and the address it comes from |
| The preferences route | Takes "by email" for each kind |
| The invitations routes | Say how an invitation's mail stands |

One new job: send a message. The scheduler re-sends a message that was never picked up, and removes old ones.

One new command: `task-factory-admin send-test-email --to you@example.com`, so that whoever runs the server can check their settings.

### Frontend

- **Sign-in:** "Forgot your password?", the form that asks, and the page that sets a new password from the link.
- **Members:** whether invitations are mailed, and for each waiting invitation whether its mail was sent, is waiting, or failed and why.
- **Notifications:** a second switch beside each kind, "By email", shown when mail is set up.

### Tests

- A message is sent with the right address, subject and text; over an encrypted connection; refused if the server offers none and `none` was not chosen.
- A failed send is tried again and then given up on, with the reason and without the password. A message is sent once, however many workers receive the job.
- The secret is encrypted while the message waits, decrypted only when sending, and gone afterwards. Without keys, no message with a secret is stored.
- Reset: the same answer and the same work for a known and an unknown address; a link works once; an old link stops when a new one is asked for, when the password changes, and after an hour; sessions end and tokens are revoked; asks are counted, and refused when they cannot be.
- An invitation's mail holds the link that the invitation's own hash matches.
- A notification is mailed only to someone who switched that kind on, once, with its link.
- No route returns a reset secret; no log line holds one; a header cannot be injected through an address or a name.
- Without mail: invitations as before, the reset form says so, email preferences refused.
- Normal case, no session where one is needed, another workspace.
- The pages.

### Done when

- With `docker compose up` and a mail catcher on the same machine, an invitation, a password reset and a notification each arrive, and each link works.
- With mail not set up, the product says so in the three places and nothing is queued.
- No secret is in any stored message after it was sent, and none in any log.
- CI passes.

**Cost to verify:** no model request. A mail catcher (Mailpit) is added to the test services; nothing leaves this machine.

### As built

Verified on 29 November 2026 with every service running from its image under Docker Compose, and a mail catcher (Mailpit) on the same machine as the mail server. No mail left the machine. Every account and password used was made up.

| Checked | Result |
|---|---|
| An invitation | The mail arrived at the address invited, as plain text, from the product's address, saying who invited them to what and as what. Its link held the invitation's own secret, after the `#`, and let the person join |
| A forgotten password | Asking answered the same for her address and for one with no account; only hers got a message. Its link set a new password: her earlier session ended, the old password stopped working, the new one signed in. The link did not work a second time |
| A notification by email | Off until chosen. The owner chose it for "a member joins"; someone joined; within a minute a mail arrived with the notification's own words, a link into the application, and where to switch it off |
| The operator's command | `send-test-email` reported the message sent, and it arrived |
| What was stored afterwards | Five messages sent; none still held a secret. No link's secret and no password in any stored message or log line |
| A mail server that offers no encryption, with encryption asked for | Nothing was sent in the clear. The message waited with the reason: "The mail server does not offer encryption…" |
| Mail not set up | The product said so; the reset form answered that the server cannot send mail; an invitation was made with its link and no mail; "by email" was refused; nothing was queued |

**Not checked in the running product:** a real mail service over an encrypted connection (`starttls` and `tls` are tested against a scripted server, and the refusal to send without encryption was checked for real); a message given up on after its fifth try; the two password pages and the "also by email" switches as clicked in a browser. Nobody has looked at these pages on a narrow screen.

Found while building, and fixed:

- **A mail that was being tried again did not say why.** With the mail server refusing, the members page said the invitation's mail was "on its way" until it was given up on an hour later. The reason is now shown from the first refusal. Found in the running product.
- **A revoked invitation's mail went on being tried.** It would have delivered a link that no longer worked. An invitation that is revoked, or replaced by a second one to the same address, now gives up on its unsent mail and removes its secret. Found in the running product.
- **Docker's disk filled during verification,** from this project's many image rebuilds; a migration failed with "no space left on device". Not a defect of the product. Untagged images and unused build cache were removed.

Differences from the design:

- **"The same time" is not claimed for the reset form.** The answer is the same for a known address and an unknown one, and the link's secret is made either way; a known address then costs a few database writes more. Every ask is counted under sign-in's guard, five in a quarter of an hour from one place, so the difference cannot be measured over many tries. The design said the two take the same time.
- **A notification's mail is sent within a minute, by the scheduler,** not at once: nothing sends a job when a notification is written, because notifications are written inside other work's transactions. An invitation and a reset are sent at once.
- **The test command sends through a worker,** as every message is sent, so it checks the settings the worker really uses. It needs a worker running.
- **Whether mail is set up is told to anyone signed in** (`GET /mail`), not only owners: the notifications page needs it for every member.

Details settled while building:

- **The text of a message never holds the link.** It holds a marker; the worker puts in the application's address and the link at the moment of sending. The secret is stored apart, encrypted and tied to the message's own id.
- **Sent once.** A message is claimed with one conditional update, so a job received twice sends once. A message claimed by a worker that died is put back after ten minutes.
- **A subject is always one line,** whatever it was built from, and an address or subject with a line break is refused before the mail server is spoken to.
- **A password never crosses in the clear.** `SMTP_SECURITY=none` with a user name and password is refused at start-up.
- **Half a configuration stops the API and the worker at start-up.** It is not taken as "no mail".
- **The API is never given the mail server's password.** It reads only whether mail is set up and the address it comes from.
- **A reset link ends** when it is used, when a newer one is asked for, when the password is changed any other way, and after an hour. A password that is refused does not spend it.
- **Messages are kept thirty days after they end,** without their secrets, then removed.

## P16. Sandbox limits and export settings

**Status:** built on 29 November 2026, as designed, with the differences listed under "As built" at the end of this section.

**When it is done:** an owner sets, for the workspace, the limits a test run is held to and which Python versions a repository may be built on (STG-08); and what a download contains, in which format, and who may download (STG-09).

The template's artboards are 20 (sandbox limits) and 21 (export formats). Both pages go under "Generation" in Settings. The template disagrees with the product's rules in several places; each is listed under "Decisions" with what is proposed.

### Sandbox limits

**Always on.** The page states what cannot be changed, and states only what the product itself enforces:

- No network access for code under test.
- No credentials inside the container.
- A fresh container for each test run, removed afterwards.

**Limits per test run,** for the workspace:

| Limit | Recommended | Allowed |
|---|---|---|
| Time limit | 15 minutes | 1 to 60 |
| Memory | 4 GB | 1 to 16 |
| Processor cores | 2 | 1 to 8 |

- The recommended values are the engine's own, held to them by the test that already holds the generation defaults.
- They apply to every test run the workspace causes: an environment check, a generation run, the validation of an edit, an evaluation.
- **Whoever runs the server can set a ceiling** below the allowed maximum (`SANDBOX_MAX_MINUTES`, `SANDBOX_MAX_MEMORY_GB`, `SANDBOX_MAX_CPUS`), because a workspace must not ask for more than the machine has. A stored value above the ceiling is refused when saved and held to the ceiling when used.
- **A stored record that cannot be read is a failure,** never a reason to fall back to the recommended values: work must not run under limits nobody chose. The same rule as generation defaults.
- A run and an evaluation record the limits they used.

**Allowed Python versions.** The engine builds a repository's container from `python:<version>-slim`, so "allowed base images" is a list of Python versions.

- An owner ticks which of the versions the server supports may be used. At least one.
- A check whose detected or chosen version is not allowed fails before anything is built, saying which versions are.
- The page shows, for each version, how many repositories' newest check uses it. A version in use can still be unticked: those repositories fail at their next check, and the page says so before saving.

### Export settings

**Default format:** task packages, or SWE-bench style records. It decides which download is the main button; the other stays one click away.

**Included with each task.** The requirement and the new tests are always there. Three things can be left out:

| Part | Default | Leaving it out |
|---|---|---|
| Reference patch | In | For a dataset that goes to the people or models being tested |
| Validation evidence | In | Always left out when the patch is: the evidence can show a solver's patch, and how the reference change was judged |
| Model and settings used to generate it | In | Removed from the evidence |

- **A download with something left out is not a package,** and says so: `task-factory validate` needs the whole of one. Its manifest lists what was left out, and it is named differently.
- **A bug-fix task keeps its setup patch even without the reference patch,** because the task cannot be started without it. The page says that this patch shows where the defect is.
- What is stored is never changed. The parts are left out when the download is built, by the one module that builds downloads (`utils/task_package.py`).

**Rules.**

- **"Only approved tasks can be downloaded"** (on). Off: an editor may also download a task the checks accepted that nobody has reviewed yet (TSK-08). A task rejected in review is never downloaded, and a frozen version holds approved revisions whatever this says.
- **"Viewers can download"** (off). On: a viewer, and an API token with read access, may download what they can already read on the page.

Every download is already in the audit log; it now also says what was left out.

### Decisions

Where the template and the product's rules disagree, or the template draws something the product cannot honestly offer:

| The template | Proposed | Why |
|---|---|---|
| "Runs apart from the application: containers run on separate machines" as an always-on fact | Not stated | It is how a server is deployed, not something the product enforces. In the development stack it is not true |
| "Containers at once" as a workspace limit | Left out | It is how many jobs the server's workers run, set by whoever runs the server. A workspace cannot raise it |
| A free list of base images with "Add image" | A tick-list of Python versions | The engine builds from `python:<version>-slim`. Any other image would be code the product runs that nobody checked |
| "Custom template" as a format | Left out | A layout the customer defines needs a template language and its own checks |
| "Review history (who approved or edited)" in a download | Left out | A package names no person. That is a rule of the package format |
| "Send exports to: your storage bucket" | Left out | It needs the customer's storage credentials and a worker that writes there. A download in the browser is the only destination |
| "Only approved tasks can be exported", untickable | Built as drawn | The requirements allow it (TSK-08). Review never decides whether a task is valid |
| "Viewers can export" | Built as drawn | A viewer can already read everything a download holds |

### Data and routes

- Two JSON records on the workspace, as generation defaults are: the sandbox limits, and the export settings. Each is read only through its own module in `utils/`, which holds the limits and the recommended values.

| Route | Does |
|---|---|
| `GET, PUT, DELETE /sandbox-limits` | The limits and allowed versions, the ceilings, and how many repositories use each version. Delete goes back to the recommended |
| `GET, PUT, DELETE /export-settings` | The export settings |
| The download routes | Follow the export settings |

Owners change them. Editors read them, because a download and a check follow them.

### Frontend

- **Settings → Sandbox limits** and **Settings → Export formats**, under "Generation", as artboards 20 and 21 with the differences above. Each has "Save" and "Reset to recommended", like generation defaults.
- The download buttons follow the default format and say what a download leaves out.
- A check that failed for a version that is not allowed says so on the repository's page, with which are.

### Tests

- Limits: recommended values equal the engine's; out-of-range and above-ceiling refused; a stored record that cannot be read fails the work, never falls back.
- The limits reach the container: a check, a run, an edit's validation and an evaluation each run with the workspace's time, memory and cores.
- A version that is not allowed fails the check before a build; an allowed one builds; the list cannot be emptied.
- Export: each part left out is absent from the download and listed in its manifest; evidence goes with the patch; a bug-fix task keeps its setup patch; a download with nothing left out is byte for byte what it is today.
- "Only approved" off lets an editor download an unreviewed accepted task, never one rejected in review, never one the checks rejected. A frozen version is unaffected.
- "Viewers can download" on lets a viewer and a read token download; off refuses them.
- The audit log records each change to either setting, and what a download left out.
- Normal case, no session, another workspace; an editor reads and cannot change.
- The two pages.

### Done when

- With `docker compose up`, a memory limit and a time limit set on the page are the ones a real check's container runs with.
- A Python version unticked makes a repository's next check fail saying so.
- A version downloaded without its reference patch holds no patch and no evidence, and says what it left out.
- CI passes.

**Cost to verify:** no model request. One or two real environment checks.

### As built

**Where it lives.**

| Part | Place |
|---|---|
| The limits, their ranges, the recommended values, the ceilings | `utils/sandbox_limits.py` |
| The export settings and what they leave out | `utils/export_settings.py` |
| Storage | `workspaces.sandbox_limits`, `workspaces.export_settings` (JSON; migration 0021). Empty means the recommended values |
| Putting limits on a job | `workers/sandbox.limited`, called by the four jobs that run tests |
| Recording the limits at a start | `dal/starting.py` (`_sandbox`): on a run's and an evaluation's settings |
| Trimming a download | `task_package.without`, `zip_packages`, `left_out_note`; `swe_bench.record(include_patch=...)` |
| Who may download, and what | `export_rules` and `_downloadable` in `server/routers/tasks.py`, asked by every download route |
| Routes | `server/routers/workspace_settings.py` |
| Pages | `frontend/src/components/settings/sandbox-limits.tsx`, `export-formats.tsx`; `frontend/src/lib/export-rules.ts` for the download buttons |

**How the limits reach a container.** The engine's settings carry the time limit. Memory and cores belong to the container runner, which the worker shares between jobs, so a job is given a runner of its own with the workspace's values. Limits that cannot be read, or a Python version the workspace does not allow, give the job a runner that refuses every build and test run with the reason. The refusal then takes the path each job already has for an environment that cannot be built: a check fails at its build step, a run fails in preparing before any model is asked, an edit does not become a revision, an evaluation's attempts are not solved.

**A download with parts left out.**

- A file `LEFT-OUT.md` at the top says what each task is without and that this is not a whole package. A frozen version's `task-set.json` lists the same under `left_out`.
- Its name ends `-partial.zip`.
- SWE-bench style records have an empty `patch`, and their manifest has `reference_patch_included: false`.
- With nothing left out, a download is byte for byte what it was before this slice.

**Differences from the design.**

| Designed | Built | Why |
|---|---|---|
| Editors read both settings; viewers neither | Every member reads the export settings | A viewer's page must know whether it may offer a download |
| A start with unreadable limits: not stated | Starting a run or an evaluation is refused (409), by the page and by a schedule alike | Work must not start under limits nobody chose |
| "Only approved" off applies to every download | It applies to one task's download and to a selection sent to the API. The task list's tick boxes still offer approved tasks only | The same tick boxes feed "Add to a set"; changing what can be ticked is left for when it is asked for |
| The export switches accept anything a form sends | A switch must be exactly on or off | Found by a test: "no" was read as off |

**What the template has that was not built** is listed under "Decisions" above; nothing was added to that list while building.

**Verified in the running product** (Docker Compose, images built from this branch, 29 November 2026):

- Limits of 2 GB and 1 core were saved on the page's route and an environment check was started on a real repository. Its test container, inspected while it ran, had `Memory=2147483648`, `NanoCpus=1000000000` and `NetworkMode=none`. The check ended ready.
- With Python 3.12 unticked, the same repository's next check failed at the build step: "Python 3.12 is not one of the versions this workspace allows (3.11, 3.13)."
- With the reference patch left out: one task's download and a frozen version's download held no patch and no evidence, held the requirement and the tests, held the note, and were named `-partial.zip`; the version's records had empty patches and kept their test patches. After a reset, the task's download was the same bytes as before.
- The audit log recorded each change and what each download left out.
- Both pages were opened in a browser from the built image.

**Not verified by a real run:** the time limit stopping a real container (covered by tests of the value each job passes on, not by letting a container run past it); a real run, edit or evaluation under changed limits (tests only); a viewer downloading in a browser (API tests only); the server's ceilings set in a real deployment (tests only).

**Tests added:** 34 for the two settings modules and what a download leaves out, 17 for the limits in the jobs, 25 for the routes and the download rules, 2 that hold the recommended limits to the engine's and the API's ceilings to the worker's, and 16 for the pages and the download buttons.

## P17. Production deployment

**Status:** built on 29 November 2026, as designed, with the differences listed under "As built" at the end of this section. Tried on one machine with a stand-in for the sandbox host; not on two real machines.

**When it is done:** someone other than the developer can install the product on two machines from a written procedure, reach it over HTTPS, upgrade it, back it up and restore it; and model-written code runs on a machine that holds nothing worth stealing.

Until now the product has only run as `docker compose up` on one machine, with the worker holding that machine's Docker socket. `docs/TDD.md`, section 8.4, says that is not acceptable in production: whoever holds the socket has root on the machine, and that machine holds the database, the encryption keys and the model keys.

### What is wrong today

Found by reading the code as it is, not assumed:

| Finding | Where | Consequence in production |
|---|---|---|
| The worker is given the local Docker socket and runs as root | `docker-compose.yml` | Code that escapes a test container owns the machine that holds every secret |
| A working copy reaches a test container as a folder mounted by path | `engine/runner/docker.py`, `run_argv` | The worker and the Docker daemon must share a disk. Pointing `DOCKER_HOST` at another machine, as the technical design says to, does not work as built |
| The frontend passes on whatever `X-Forwarded-For` a client sends | `frontend/src/app/api/[...path]/route.ts` | Reached directly, a client can name any address and so escape the sign-in attempt limit. Safe only behind a proxy that replaces the header |
| No response carries security headers | Frontend and API | No content security policy, no frame refusal, no transport security |
| Test images are never removed and carry no label | `engine/runner/docker.py` | The sandbox's disk fills. It filled the development machine on 29 November 2026 (58 GB) |
| There is no backup, and no procedure to restore | Nowhere | A lost disk loses every task. Without `ENCRYPTION_KEYS` a restored database cannot open its stored credentials |
| PostgreSQL and Redis are published on the host, and Redis has no password | `docker-compose.yml` | Right for development and tests; wrong on a server |
| Nothing says which version is running | `/api/v1/health` | An upgrade cannot be confirmed |

Object storage (MinIO, `S3_*`) is in the technical design and was never built: packages and evidence are in PostgreSQL. So the database is the only thing that holds data that cannot be made again.

### The two machines

```
            internet
               │ 443
        ┌──────▼───────┐
        │    proxy     │  HTTPS, certificates, headers
        └──────┬───────┘
  application  │                          sandbox host
  host         ▼                          (nothing but Docker)
     frontend ─► api ─► postgres
                  │      redis             ┌───────────────┐
              worker ─────── TLS, both ───►│ Docker daemon │
              beat          sides proven   │ test images   │
              backup                       │ test containers│
                                           └───────────────┘
```

- **The application host** runs everything that holds data or secrets. Only the proxy is published.
- **The sandbox host** runs a Docker daemon and nothing else. It holds no database address, no key and no customer credential. The worker reaches it over TLS with a certificate on each side, on a port open only to the application host.
- **What an escape from a test container then gets:** root on the sandbox host. That is: the working copies of repositories being tested at that moment, the images built for them, and the power to make later test results there untrustworthy. It does not get the database, the encryption keys, the model keys, sessions or credentials. The installation guide says this plainly, and says to rebuild the sandbox host if it is ever suspected.

### Files reach a test container by copy, not by mount

The one change to the engine. `DockerRunner` gains a second way to give a container its files:

| Way | Used | How |
|---|---|---|
| Mount (as now) | Development, the command line, tests | The working copy and the report folder are mounted by path |
| Copy | The platform in production | The container is created, the working copy is copied in with `docker cp`, the container is started and waited for, the report is copied out, the container is removed |

- Everything else about a test run is unchanged: no network, the memory, core and process limits, the time limit, the same command.
- The result is still read only from the JUnit report, and a report that is missing or unreadable is still a failure (fail closed).
- The container is removed in every case, including a timeout, and a job's start removes any container an earlier, killed start left behind (REL-06).
- Building an image already sends its files to the daemon; it needs no change.
- Chosen by the worker's setting `SANDBOX_FILES` (`mount` or `copy`). The engine learns it as a constructor argument; it reads no platform setting.

### Production refuses unsafe settings

A new setting, `DEPLOYMENT`, is `development` (the default) or `production`. In production the API and the worker refuse to start, saying which setting is at fault, when:

| Refused | Why |
|---|---|
| `APP_ORIGIN` is not `https` | Session cookies would travel unencrypted |
| `ENCRYPTION_KEYS` is not set | Credentials and saved model keys could not be stored |
| The worker's Docker daemon is a local socket | The finding this slice exists to fix |
| The worker's Docker connection does not verify the daemon's certificate | The worker would send customer source to whoever answers |
| `SANDBOX_FILES` is not `copy` | A mount cannot reach another machine |
| `SMTP_SECURITY=none` | A reset link would travel unencrypted |

There is no setting that turns one of these checks off. An installation that cannot meet them is a development installation and says so on its sign-in page.

### HTTPS and headers

- **The proxy is Caddy,** in the production Compose file. It gets and renews certificates for the configured name, redirects port 80 to 443, and sends everything to the frontend.
- **It replaces `X-Forwarded-For`** with the address it saw. The frontend is not published, so no request reaches it any other way. A test asserts that a client-sent value does not reach the API through the proxy.
- **Headers on every response:** `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, and a content security policy that allows only the application's own origin. They are set by the frontend, so they are also there in development, where the policy is the same and transport security is left out.
- **An organisation that brings its own certificates or proxy** leaves Caddy out and must do the same three things: HTTPS only, replace `X-Forwarded-For`, publish nothing else. The guide lists them.

### The production Compose file

`docker-compose.prod.yml`, used on its own, not layered over the development file:

- Publishes only the proxy's ports 80 and 443.
- PostgreSQL and Redis on an internal network, not published. Redis with a password.
- No Docker socket and no shared folder on the worker. The worker runs as the unprivileged user, with the client certificate mounted read-only.
- `restart: unless-stopped` on everything except the scheduler, which still fails visibly, and a limit on each service's log size.
- The worker's `--concurrency` from `WORKER_CONCURRENCY` (default 2).
- Images built on the server from a checkout at a version tag. Publishing images to a registry is left for later: the repository is private, and CI cannot run until its billing is fixed.

The sandbox host has its own small Compose file and a script that makes the certificates: a private authority, a server certificate for the sandbox host's name, a client certificate for the worker.

### Backup and restore

- **What is backed up:** the PostgreSQL database, whole. Nothing else holds data that cannot be made again: Redis holds only queued job names, which the scheduler sends again; working copies and test images are rebuilt.
- **How:** a `backup` service on the application host runs `pg_dump` once a day into a folder the operator chooses, keeps the newest `BACKUP_KEEP_DAYS` (default 14), and writes the time of the last good backup where the health check can read it. The operator copies that folder off the machine; the guide says so and does not pretend the product does it.
- **`ENCRYPTION_KEYS` are not in the backup,** on purpose: a backup that held them would be a copy of every stored credential in the clear. The guide says to keep the keys somewhere else, and that a database restored without them keeps its tasks and loses its stored credentials and saved model keys, which must be entered again.
- **Restore** is a documented command into an empty database, followed by the migrations. A restored database from an older version is brought forward by the same migrations.
- **A backup that fails is not silent:** the service exits with an error, the health answer says how old the last good backup is, and an owner is not told in the application (a notification would be lost with the database it describes).

### Upgrade

- A version is a Git tag. The procedure: back up, check out the tag, build, `up -d`. The API runs the migrations when it starts, as now; workers wait for it.
- **Going back** is restoring the backup taken before the upgrade and starting the earlier version. The guide does not offer running migrations backwards on live data: the downward migrations exist and are not tested on rows.
- `/api/v1/health` gains the version and the migration the database is at, so an upgrade can be confirmed. Nothing else is added to it: it is readable without signing in.

### Checking an installation

`task-factory-admin check-deployment`, run on the application host, asks each thing an installation depends on and prints one line each, passed or failed with what to do:

- the database is reachable and at the newest migration;
- Redis is reachable; a worker answers; exactly one scheduler has run in the last two minutes;
- the sandbox's Docker daemon answers over a verified connection, and a container started there has no network;
- the ceilings in `SANDBOX_MAX_*` are not above what the sandbox host has;
- mail is set up, or is not, and which;
- the last good backup and its age.

It exits with an error if anything a production installation needs has failed. It prints no secret and no address that holds one.

### Clearing the sandbox

- Every image the product builds gets a label. Once a day the worker removes labelled images that no test run has used for `SANDBOX_IMAGE_DAYS` (default 14), and stopped containers with the label.
- An image that is still wanted is built again from the repository when next needed; nothing is lost but time.
- Images and containers without the label are never touched.

### Decisions for the product owner

| Question | Proposed | Why |
|---|---|---|
| Is one machine ever "production"? `docs/SRS.md` PRT-01 and `docs/PRODUCT_PLAN.md` decision 7 say the platform starts on a single server; `docs/TDD.md` 10.3 says one server plus one sandbox host. The documents disagree | Two machines for production. One machine stays possible as a development installation, which says what it is. PRT-01 is reworded to say so | A single machine with the Docker socket cannot be made safe by a setting |
| Which proxy | Caddy | Certificates without a second tool; one short file |
| How the worker reaches the sandbox | TLS with a certificate on each side | Docker supports it directly. SSH would need a key and a shell account on the sandbox host |
| Images from a registry | Later | Private repository; CI blocked |
| Where backups go | A folder on the application host, copied off by the operator | Sending them to a customer's storage needs that storage's credentials, as with exports |

### Not in this slice

- Deployment into a customer's own cloud, Kubernetes or Helm.
- More than one application host, or a database that fails over.
- Single sign-on and billing (the rest of Phase 4).
- A limit on containers at once per workspace (SCL-02): still the worker's concurrency.
- Object storage: packages stay in PostgreSQL.
- Metrics and dashboards beyond the health answer and the check command.

### Tests

- The copy way: the same test run gives the same results as the mount way; a missing report is a failure; the container is removed after success, failure and timeout; a leftover container from a killed start is removed.
- The isolation flags are the same in both ways.
- Production refuses each unsafe setting, naming it; development starts with all of them.
- The headers are on a page and on an API answer.
- The check command: each line passes and fails as it should, and prints no secret.
- The image label is on a built image; clearing removes only labelled, unused images.
- The health answer has the version and migration and nothing more.
- A backup made from a database with rows restores to the same rows (opt-in, with containers).

### Done when

- On this machine, with a second Docker daemon standing in for the sandbox host (reached only over TLS, sharing no folder with the worker), the product from `docker-compose.prod.yml` checks a real repository, and the test container is seen on the second daemon and not on the first.
- The product is reached over HTTPS through the proxy, and a forged `X-Forwarded-For` does not reach the API.
- A backup is taken, the database is emptied, the backup is restored, and a task from before is downloaded.
- `check-deployment` passes, and fails when the sandbox is stopped.
- Someone follows `docs/DEPLOYMENT.md` from the top without help.

**What cannot be verified here:** a real second machine, a real certificate from a public authority for a real name, and a real firewall between the two hosts. Those need a server and a domain, which are the product owner's to provide. Until then the guide is tested only on one machine with a stand-in.

**Cost to verify:** no model request. Real environment checks on a public repository.

### As built

**Where it lives.**

| Part | Place |
|---|---|
| The two ways to give a container its files; the label; the report rule | `engine/runner/docker.py` (`run_argv`, `create_argv`, `_isolation`, `_report`, `LABEL`) |
| What production must have | `utils/deployment.py`, read by `server/settings.py` and `workers/settings.py` |
| The worker's look at the sandbox; clearing it | `workers/deployment.py` (`inspect_sandbox`, `clear_sandbox`), jobs `check_sandbox` and `clear_sandbox` in `workers/app.py` |
| The installation check | `server/deployment_check.py`, `task-factory-admin check-deployment`; the report's shape and the Redis keys in `utils/deployment_check.py` |
| Version, migration and kind of installation | `GET /api/v1/health` |
| Headers | `frontend/next.config.ts`; transport security in `deploy/Caddyfile` |
| The production stack | `docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/backup.sh`, `deploy/restore.sh` |
| The sandbox host | `deploy/sandbox/make-certs.sh`, `daemon.json`, and `stand-in.compose.yml` for trying it on one machine |
| The guide | `docs/DEPLOYMENT.md` |

**Differences from the design.**

| Designed | Built | Why |
|---|---|---|
| A job's start removes any container an earlier, killed start left behind | Every container carries a label; once an hour the worker removes labelled containers that have stopped and ends labelled ones started more than two hours ago | A container does not know which job started it. Two hours is above the longest time limit a test run can have |
| Images removed when no test run has used them for N days | Images removed N days after they were built | Docker does not record when an image was last used. One still wanted is built again |
| `check-deployment` confirms exactly one scheduler | It confirms the scheduler's task ran in the last two minutes | A second scheduler cannot be seen from outside. The Compose file starts one |
| The health answer gains the version and the migration, and nothing else | It also says `development` or `production` | The sign-in page needs it to say that an installation is a development one |
| All headers set by the frontend | Transport security is set by the proxy | It belongs to whatever ends HTTPS |
| A content security policy that allows only the application's own origin | That, with `'unsafe-inline'` for scripts and styles | The framework writes inline scripts into each page. Allowing only those, by a nonce for each request, would make every page render on each request (the framework's own guide, "Without Nonces"). The policy still refuses scripts, frames, forms and requests to or from any other origin |
| A backup that fails makes the service exit | It says so and tries again in fifteen minutes; `check-deployment` fails once the newest is over 26 hours old | A service that exits is restarted at once and would loop |
| The engine learns the way to give files as a constructor argument | As designed; and a report that is a link is no report in both ways | Found while writing it: the code under test writes the report, and a link there would have the worker read whatever it points at |

**Found by running it, and fixed.** With the sandbox stopped, the installation check said the daemon had answered and blamed the ceilings: `docker info` prints zeros and exits with success when there is no daemon. The worker now asks the daemon for its version first. A test mirrors the failure.

**Verified by running it** (29 November 2026, one machine; the production stack from `docker-compose.prod.yml` built from this branch, and a second Docker daemon as the sandbox, reached only over TLS with certificates from `make-certs.sh`, sharing no folder with the worker):

- The sandbox daemon refused a connection without TLS, and the Docker client refused the daemon when reached by a name its certificate was not made for.
- The stack started with `DEPLOYMENT=production`. The worker ran as user 10001 with no Docker socket. Only the proxy's two ports were published.
- Over HTTPS: the health answer said version, migration and `production`; a page and an API answer carried the policy, the frame and type headers and transport security; plain HTTP was redirected; the session cookie was marked secure.
- A request sent with a forged `X-Forwarded-For` reached the API with the address the proxy saw; the forged address appeared nowhere in the API's log.
- A real public repository was added and checked twice, and both checks ended ready. During the second, its test containers were seen on the sandbox daemon and none on this machine's own. One, inspected, had no network, the memory and core limits, and no mounts. None was left behind.
- `check-deployment` passed with every line; with the sandbox stopped it exited with an error naming the sandbox; started again, it passed.
- The worker, started with `SANDBOX_FILES=mount`, and the API, started with an `http` address, each refused with the setting named.
- A backup was taken; an owner was added after it; the backup was restored with `deploy/restore.sh`. The earlier owner signed in and found the repository with its ready check; the later owner did not exist.
- The engine's container tests ran both ways on a real daemon: the same results from mount and copy, including a file the working copy had removed and one it had added; a timeout stopped and removed the container; a run with no report was a failed run; a built image carried the label.

**Verified afterwards with real model work** (29 November 2026, the same production stack and stand-in sandbox, rebuilt from `main` at `9331f3e`, with the server's own models):

- **A generation run** of one task on a real repository completed in 85 seconds. Three tasks were proposed, one was built, and it was accepted on its second attempt after a repair (the first failed `new_tests_pass_with_patch`). Four test containers were seen on the sandbox daemon during it and none on this machine's own. The run recorded the limits it ran under.
- **An edit** of that task (its requirement reworded) was validated in 10 seconds: the six hard checks and the partial patch check passed, and it became revision 2. Its two test containers were on the sandbox daemon.
- **An evaluation** of the frozen task by one model completed: the model solved it, judged by the task's seven new tests with none failing and no existing test broken. The container count was not captured for this one, because the script watching it stopped on its own printing error after the evaluation had finished; the worker has no other Docker daemon to use.
- **The task's package was downloaded** over HTTPS, whole (five files), and again after a backup and a restore.
- **The downloaded package was validated independently** with `task-factory validate` on this machine's own Docker, which gives containers their files by mount: every check passed, with 7 new tests and 297 existing ones. So a task built and accepted through the copy way is one the mount way accepts too (REL-04).
- **What it used:** 45,227 input and 10,339 output tokens across the run, the edit's none, and the evaluation. The models had no price set on that stack, so the product recorded the tokens and no cost, as it should.

**Not verified.**

- Two real machines, a firewall between them, and a certificate from a public authority for a real name (the proxy made its own for `localhost`).
- The steps in `docs/DEPLOYMENT.md` for the sandbox host's own daemon (systemd, `daemon.json`): written from Docker's documentation and not run. The stand-in starts its daemon with the same flags.
- Nobody but the author has followed the guide.
- Clearing really removing an old image: on the real sandbox it ran and removed nothing, as nothing was old. Removal is covered by tests of the commands it sends.
- A CI job for the production stack was not added: CI cannot run at present, and a job nobody has seen pass is worse than none. The development stack's `images` job is unchanged.

**Tests added:** 73 in Python (the suite went from 1,496 to 1,569 passed; 4 more need real containers and are opt-in, and were run and passed) and 6 in the frontend (405 to 411). They cover the copy way's command and the report rule, what production must have, the installation check, the sandbox inspection and clearing, the two sides' settings, the health answer, the headers and the sign-in notice.
