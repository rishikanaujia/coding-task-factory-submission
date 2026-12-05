"""Request and response bodies.

These are the API's contract: the OpenAPI description is generated from them,
and the frontend's types are generated from that.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from task_factory.dal import starting
from task_factory.utils import generation_defaults as defaults
from task_factory.utils import sandbox_limits
from task_factory.utils.pricing import LIMIT_MAX, PRICE_MAX

RoleName = Literal["owner", "editor", "viewer"]


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    # No minimum here: a wrong password of any length gets the same answer.
    password: str = Field(min_length=1, max_length=1000)


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)


class PasswordResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The link's secret. Sent here, in a body, and never in an address.
    token: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=1000)


class MailOut(BaseModel):
    """Whether this server sends mail. Never where through, or as whom it
    signs in.
    """

    configured: bool
    # The address mail comes from. None when mail is not set up.
    sender: str | None
    # Whether a message that carries a link (an invitation, a password
    # reset) can be sent: mail is set up and the server has an encryption
    # key to hold the link with while the message waits.
    links: bool


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    name: str


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    # The caller's role in this workspace.
    role: RoleName


class MeOut(BaseModel):
    user: UserOut
    workspaces: list[WorkspaceOut]


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    redis: bool
    # What is running, so that an upgrade can be confirmed: the product's
    # version, and the migration the database is at (null if it cannot be
    # read). Readable without signing in, so nothing else is added here.
    version: str
    migration: str | None
    # "development" or "production". A development installation says so
    # on its sign-in page.
    deployment: Literal["development", "production"]


class ErrorDetail(BaseModel):
    code: str
    message: str
    reference: str


class ErrorOut(BaseModel):
    error: ErrorDetail


# --- repositories ----------------------------------------------------------------

CheckStatusName = Literal["queued", "running", "ready", "failed"]
StepName = Literal["clone", "detect", "build", "baseline"]

# A Python version as the container image names it: 3.9 to 3.99.
_PYTHON_VERSION = r"^3\.\d{1,2}$"


class RepositoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str = Field(min_length=1, max_length=500)
    # Left out or empty: taken from the last part of the address.
    name: str | None = Field(default=None, max_length=200)
    # A branch, tag or commit. Left out or empty: the default branch.
    ref: str | None = Field(default=None, max_length=200)
    # The credential to clone with. Left out: the repository is public.
    credential_id: uuid.UUID | None = None


class RepositoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    ref: str | None = Field(default=None, max_length=200)
    # An SPDX name such as BSD-3-Clause. Given as null or empty: not recorded.
    license: str | None = Field(default=None, max_length=100)
    # Given as null: stop using a credential.
    credential_id: uuid.UUID | None = None


class CheckRequest(BaseModel):
    """What to use instead of detecting it. Anything left out is detected."""

    model_config = ConfigDict(extra="forbid")

    install_cmd: str | None = Field(default=None, max_length=2000)
    test_cmd: str | None = Field(default=None, max_length=2000)
    python_version: str | None = Field(default=None, pattern=_PYTHON_VERSION)


class CheckSummary(BaseModel):
    """A check as shown in the repository list."""

    id: uuid.UUID
    status: CheckStatusName
    step: StepName | None
    commit: str | None
    passing_count: int | None
    failing_count: int | None
    flaky_count: int | None
    queued_at: datetime
    finished_at: datetime | None


class CheckOut(CheckSummary):
    """A check in full, as shown on the repository page."""

    failed_step: StepName | None
    error: str | None
    log_tail: str | None
    install_cmd: str | None
    test_cmd: str | None
    python_version: str | None
    # False when the user gave the command, true when it was detected.
    install_cmd_detected: bool
    test_cmd_detected: bool
    image: str | None
    failing_tests: list[str]
    flaky_tests: list[str]
    started_at: datetime | None


class CredentialRef(BaseModel):
    """Which credential a repository is cloned with: its name, nothing more."""

    id: uuid.UUID
    name: str


class RepositoryOut(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    ref: str | None
    license: str | None
    credential: CredentialRef | None
    created_at: datetime
    # The newest check, or none if it has never been checked.
    check: CheckOut | None


class RepositorySummary(BaseModel):
    id: uuid.UUID
    name: str
    address: str
    ref: str | None
    credential: CredentialRef | None
    created_at: datetime
    check: CheckSummary | None


class RepositoryList(BaseModel):
    repositories: list[RepositorySummary]


# --- source credentials ----------------------------------------------------------

# A secret is one line of printable characters. A line break would let it say
# something else to Git's credential protocol, which is line based.
_ONE_LINE = r"^[^\x00-\x1f\x7f]+$"
# The same, but may be empty.
_ONE_LINE_OR_EMPTY = r"^[^\x00-\x1f\x7f]*$"


class CredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    # A host name only, for example github.com.
    host: str = Field(min_length=1, max_length=255)
    # Left out or empty: a default that hosts taking a token accept.
    username: str | None = Field(
        default=None, max_length=200, pattern=_ONE_LINE_OR_EMPTY
    )
    secret: str = Field(min_length=1, max_length=4000, pattern=_ONE_LINE)


class CredentialUpdate(BaseModel):
    """Anything left out stays as it is. The host cannot be changed."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    username: str | None = Field(
        default=None, max_length=200, pattern=_ONE_LINE_OR_EMPTY
    )
    secret: str | None = Field(
        default=None, min_length=1, max_length=4000, pattern=_ONE_LINE
    )


class CredentialOut(BaseModel):
    """A credential as shown. There is no field for the secret, in whole or
    in part: once saved it can only be replaced or removed (STG-11).
    """

    id: uuid.UUID
    name: str
    host: str
    username: str
    created_at: datetime
    secret_changed_at: datetime
    last_used_at: datetime | None
    # How many repositories are cloned with it.
    repository_count: int


class CredentialList(BaseModel):
    credentials: list[CredentialOut]
    # False when the server has no encryption key, so none can be saved.
    can_save: bool


# --- runs ------------------------------------------------------------------------

RunStatusName = Literal[
    "queued", "running", "stopping", "completed", "failed", "stopped"
]
StageName = Literal["prepare", "map", "propose", "build"]
TaskStatusName = Literal["pending", "building", "accepted", "rejected", "skipped"]
# The engine's task types and sizes. The API does not import the engine, so
# they are repeated here; `task_factory/tests/test_api_matches_engine.py` fails
# if the two ever differ.
TaskTypeName = Literal["feature", "behaviour_change", "bug_fix"]
TaskSizeName = Literal["small", "medium", "large"]

# Most tasks one run may ask for. A run builds its tasks one after another and
# each takes minutes, so this bounds a run to hours, not days.
MAX_TASKS_PER_RUN = defaults.MAX_TASKS_PER_RUN


def _limit(name: str) -> dict[str, int]:
    """The lowest and highest value allowed, from the one place that says."""
    lowest, highest = defaults.LIMITS[name]
    return {"ge": lowest, "le": highest}


def _sandbox_limit(name: str) -> dict[str, int]:
    lowest, highest = sandbox_limits.LIMITS[name]
    return {"ge": lowest, "le": highest}


class RunCreate(BaseModel):
    """What a run is asked to do. Anything left out takes the workspace's
    default for it (`utils/generation_defaults.py`). The six hard checks are
    not here: they cannot be switched off. Nor is the duplicate threshold:
    that is the workspace's, not a run's.
    """

    model_config = ConfigDict(extra="forbid")

    repository_id: uuid.UUID
    task_count: int | None = Field(default=None, **_limit("task_count"))
    types: list[TaskTypeName] | None = Field(default=None, min_length=1)
    sizes: list[TaskSizeName] | None = Field(default=None, min_length=1)
    # Extra attempts the author gets after a failed check.
    max_repairs: int | None = Field(default=None, **_limit("max_repairs"))
    # Times a candidate is tested with its patch applied.
    validation_runs: int | None = Field(default=None, **_limit("validation_runs"))
    # The two advisory checks, run on tasks that passed every hard check.
    blind_solve: bool | None = None
    partial_patch: bool | None = None
    # The saved model that writes the tasks, and the one that designs them.
    # Left out: the workspace's default for each, or failing that the
    # server's own model.
    author_model_id: uuid.UUID | None = None
    designer_model_id: uuid.UUID | None = None


class RunSettings(BaseModel):
    task_count: int
    types: list[TaskTypeName]
    sizes: list[TaskSizeName]
    max_repairs: int
    validation_runs: int
    blind_solve: bool
    partial_patch: bool
    # Word overlap, as a percentage, at which a proposed task was dropped as
    # a duplicate. Absent from runs made before it could be set.
    duplicate_percent: int | None = None
    # The saved models the run was asked to use. None means the server's own
    # model. Absent from runs made before models could be saved.
    author_model_id: uuid.UUID | None = None
    designer_model_id: uuid.UUID | None = None


class RunCounts(BaseModel):
    # None until the designer has answered.
    proposed: int | None
    dropped_as_duplicate: int | None
    dropped_as_invalid: int | None
    accepted: int
    rejected: int
    # Kept proposals not yet decided.
    remaining: int
    # Kept proposals the run ended without deciding.
    skipped: int


class RepositoryRef(BaseModel):
    id: uuid.UUID
    name: str


class UserRef(BaseModel):
    id: uuid.UUID
    name: str


class ModelUse(BaseModel):
    """One agent's model in a run. Never an endpoint or a key."""

    agent: str
    model: str | None
    requests: int | None
    # None when the model's API did not report them.
    input_tokens: int | None
    output_tokens: int | None


class RunTask(BaseModel):
    id: uuid.UUID
    position: int
    title: str
    type: TaskTypeName
    size: TaskSizeName
    area: str
    status: TaskStatusName
    attempts: int
    # Why it was rejected; none otherwise.
    reason: str | None
    # What was wrong with each failed attempt, in order.
    attempt_failures: list[list[str]]
    files_changed: int | None
    lines_changed: int | None
    duration_s: float | None


class RunSummary(BaseModel):
    """A run as shown in the list."""

    id: uuid.UUID
    repository: RepositoryRef
    status: RunStatusName
    stage: StageName | None
    requested: int
    counts: RunCounts
    started_by: UserRef | None
    # The name of the API token it was started with, if it was started with
    # one: it is then its owner's run, started by a script.
    started_with_token: str | None = None
    # The name of the schedule that started it, if one did.
    started_by_schedule: str | None = None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunOut(RunSummary):
    """A run in full, as shown on its page."""

    settings: RunSettings
    # The commit every task is judged against.
    commit: str | None
    dropped_as_duplicate: list[str]
    dropped_as_invalid: list[str]
    models: list[ModelUse]
    error: str | None
    failed_stage: StageName | None
    stop_requested_at: datetime | None
    tasks: list[RunTask]


class RunList(BaseModel):
    runs: list[RunSummary]


class RunEventOut(BaseModel):
    seq: int
    kind: str
    message: str
    data: dict | None
    created_at: datetime


class RunEventList(BaseModel):
    events: list[RunEventOut]


# --- tasks -----------------------------------------------------------------------

# Most tasks in one page of the library, and in one download. A download is
# built in memory, so the second bounds what a request can ask the server to
# hold: 200 packages of a large repository are tens of megabytes.
TASKS_PAGE_MAX = 100
EXPORT_MAX_TASKS = 200


class RunRef(BaseModel):
    id: uuid.UUID
    queued_at: datetime


# Whether a task the checks accepted is also wanted. A person's decision.
ReviewStatusName = Literal["awaiting", "approved", "rejected"]
ReviewDecisionName = Literal["approved", "rejected"]


class TaskSummary(BaseModel):
    """A task as shown in the library."""

    id: uuid.UUID
    title: str
    type: TaskTypeName
    size: TaskSizeName
    area: str
    # The checks' verdict.
    status: TaskStatusName
    # A reviewer's verdict on a task the checks accepted; none for any other
    # task, which is never reviewed.
    review_status: ReviewStatusName | None
    attempts: int
    files_changed: int | None
    lines_changed: int | None
    repository: RepositoryRef
    run: RunRef
    finished_at: datetime | None


class TaskList(BaseModel):
    tasks: list[TaskSummary]
    # How many tasks match, on every page together.
    total: int


class TaskCheck(BaseModel):
    name: str
    passed: bool
    # True for the six checks that decide; false for an advisory check.
    hard: bool
    detail: str


class TaskFile(BaseModel):
    path: str
    content: str


class TaskEnvironment(BaseModel):
    python_version: str | None
    install_cmd: str | None
    test_cmd: str | None
    image: str | None


class TaskModel(BaseModel):
    """A model that worked on the task. Never an endpoint or a key."""

    agent: str
    model: str | None


class TaskPackage(BaseModel):
    """What an accepted task's package holds, as its page shows it."""

    instruction: str
    patch: str
    # The patch that plants the defect, for a bug-fix task; otherwise empty.
    setup_patch: str
    tests: list[TaskFile]
    # New tests that fail before the change and pass after it.
    fail_to_pass: list[str]
    # New tests that pass either way.
    pass_to_pass: list[str]
    # The commands that were run to validate it.
    commands: list[str]
    environment: TaskEnvironment
    # How many existing tests had to keep passing.
    existing_tests: int | None
    models: list[TaskModel]


class TaskReviewOut(BaseModel):
    """One review decision."""

    # The number of the revision that was decided on.
    revision: int
    decision: ReviewDecisionName
    note: str | None
    # None if the member has since been removed.
    by: UserRef | None
    at: datetime


EditStatusName = Literal["queued", "running", "valid", "invalid", "failed"]


class EditSummary(BaseModel):
    """An edit of a task, and where validating it stands."""

    id: uuid.UUID
    status: EditStatusName
    # The number of the revision that was edited.
    based_on: int
    # The number of the revision it became, if it passed.
    revision: int | None
    # Why it could not be validated, when it could not.
    error: str | None
    by: UserRef | None
    queued_at: datetime
    finished_at: datetime | None


class TaskOut(TaskSummary):
    """A task in full, as shown on its page."""

    # The newest edit of the revision shown that has not become a revision:
    # one being validated, or one that did not pass.
    edit: EditSummary | None

    # The number of the revision shown: what is reviewed and downloaded. A
    # review decision must name it. None for a task that was not accepted.
    revision: int | None
    # Every review decision on this task, newest first.
    reviews: list[TaskReviewOut]

    # Its id within the run, as its package is named: 001-add-discounts.
    slug: str
    position: int
    summary: str
    target_files: list[str]
    # The commit the task starts from.
    commit: str | None
    # Why it was rejected; none otherwise.
    reason: str | None
    # What was wrong with each failed attempt, in order.
    attempt_failures: list[list[str]]
    checks: list[TaskCheck]
    # The end of the last attempt's test output, for a rejected task that got
    # as far as running tests.
    log_tail: str | None
    # None for a task that was not accepted.
    package: TaskPackage | None


class TaskExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_ids: list[uuid.UUID] = Field(min_length=1, max_length=EXPORT_MAX_TASKS)


class TaskApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The revision that was read. Refused if the task has changed since.
    revision: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=4000)


class TaskReject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    # Why. Required: a rejection nobody can act on helps nobody.
    note: str = Field(min_length=1, max_length=4000)


# --- editing a task --------------------------------------------------------------

# Limits on a submitted edit. A requirement is prose and a patch or a test
# file is code, so these are far above real use and still bound what a request
# can make the server store and run.
EDIT_INSTRUCTION_MAX = 100_000
EDIT_PATCH_MAX = 1_000_000
EDIT_TEST_FILE_MAX = 500_000
EDIT_TEST_FILES_MAX = 50


class EditFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=EDIT_TEST_FILE_MAX)


class TaskEditCreate(BaseModel):
    """A change to a task. Everything is sent, changed or not: what is
    validated is exactly what was on the page when it was submitted.
    """

    model_config = ConfigDict(extra="forbid")

    # The revision that was edited. Refused if the task has changed since.
    based_on: int = Field(ge=1)
    instruction: str = Field(min_length=1, max_length=EDIT_INSTRUCTION_MAX)
    patch: str = Field(min_length=1, max_length=EDIT_PATCH_MAX)
    # The content of each test file the task has. The set of files cannot be
    # changed.
    tests: list[EditFile] = Field(min_length=1, max_length=EDIT_TEST_FILES_MAX)


class EditOut(EditSummary):
    """An edit in full: what was submitted, and what validating it found."""

    checks: list[TaskCheck]
    log_tail: str | None
    instruction: str
    patch: str
    tests: list[TaskFile]


class EditList(BaseModel):
    edits: list[EditSummary]


RevisionOriginName = Literal["generated", "edit", "restore"]


class RevisionSummary(BaseModel):
    number: int
    origin: RevisionOriginName
    # None for a revision a run generated.
    by: UserRef | None
    at: datetime
    # True for the revision the task is now.
    current: bool
    # The latest review decision on this revision, if there was one.
    review: ReviewDecisionName | None


class RevisionList(BaseModel):
    revisions: list[RevisionSummary]


class RevisionOut(RevisionSummary):
    package: TaskPackage
    checks: list[TaskCheck]


class FileDiff(BaseModel):
    # The file's path within the package.
    path: str
    # What changed, as a unified diff.
    diff: str


class RevisionCompare(BaseModel):
    """What differs between two revisions. Files that are the same are not
    listed.
    """

    # The earlier revision compared against, and the one being looked at.
    base: int
    revision: int
    files: list[FileDiff]


# --- members and invitations -------------------------------------------------------

# An email address, loosely: something, an @, something with a dot. Whether
# it reaches anyone is found out by the person opening the link.
_EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class MemberOut(BaseModel):
    user_id: uuid.UUID
    name: str
    email: str
    role: RoleName
    joined_at: datetime
    # True for the member who is asking.
    is_you: bool


class MemberList(BaseModel):
    members: list[MemberOut]


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: RoleName


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320, pattern=_EMAIL)
    role: RoleName

    @field_validator("email", mode="before")
    @classmethod
    def _trim(cls, value: object) -> object:
        # A pasted address often has a space at either end. Trimmed before it
        # is checked, so that is not a reason to refuse it.
        return value.strip() if isinstance(value, str) else value


class InvitationOut(BaseModel):
    """An invitation that can still be accepted. Never its token."""

    id: uuid.UUID
    email: str
    role: RoleName
    invited_by: UserRef | None
    created_at: datetime
    expires_at: datetime
    # How the invitation's mail stands: "queued", "sending", "sent" or
    # "failed". None: no mail was sent, and the link is to be copied.
    mail: str | None = None
    # Why its mail failed, or has not gone yet and is being tried again, in
    # words that are safe to show.
    mail_error: str | None = None


class InvitationCreated(InvitationOut):
    # The link's token. Given here, once, and never again: only its hash is
    # stored.
    token: str


class InvitationList(BaseModel):
    invitations: list[InvitationOut]


class InvitationToken(BaseModel):
    """The token from an invitation link. Sent in the body, never in an
    address, so that it is not written to a server's request log.
    """

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=20, max_length=200)


class InvitationPreview(BaseModel):
    """What the person holding the link is shown before accepting."""

    workspace_name: str
    email: str
    role: RoleName
    # Whether an account exists for that address: it decides whether they
    # set a password or sign in.
    has_account: bool
    expires_at: datetime


class InvitationAccept(InvitationToken):
    # For a new account. Not used when the address already has one.
    name: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, max_length=1000)


class InvitationAccepted(BaseModel):
    workspace: WorkspaceOut


# --- your own account ------------------------------------------------------------


class AccountUpdate(BaseModel):
    """What a person may change about themselves here. Not the email: a new
    address would have to be proved first.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # No minimum on either: a wrong or weak one gets a message, not a
    # validation error that would say less.
    current_password: str = Field(min_length=1, max_length=1000)
    new_password: str = Field(min_length=1, max_length=1000)


class SessionOut(BaseModel):
    """A place a person is signed in. Never its token or the token's hash:
    the id names the record and cannot be used to sign in.
    """

    id: uuid.UUID
    # What the browser said it was.
    user_agent: str
    # Where it was last seen from.
    address: str
    created_at: datetime
    # Written at most every few minutes, so approximate.
    last_used_at: datetime
    # True for the session making this request.
    current: bool


class SessionList(BaseModel):
    sessions: list[SessionOut]


class SessionsEnded(BaseModel):
    ended: int


# --- models ----------------------------------------------------------------------

ModelTestName = Literal["untested", "testing", "ok", "failed"]


class ModelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    endpoint: str = Field(min_length=1, max_length=500)
    # The model's name at that endpoint.
    model: str = Field(min_length=1, max_length=200, pattern=_ONE_LINE)
    key: str = Field(min_length=1, max_length=4000, pattern=_ONE_LINE)
    # What it costs for a million tokens, in and out, in the server's
    # currency. Both or neither.
    price_input: Decimal | None = Field(default=None, ge=0, le=PRICE_MAX)
    price_output: Decimal | None = Field(default=None, ge=0, le=PRICE_MAX)


class ModelUpdate(BaseModel):
    """Anything left out stays as it is. The two prices go together: if
    either is given, both are taken as given, and none clears a price.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    endpoint: str | None = Field(default=None, min_length=1, max_length=500)
    model: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=_ONE_LINE
    )
    key: str | None = Field(
        default=None, min_length=1, max_length=4000, pattern=_ONE_LINE
    )
    # What it costs for a million tokens, in and out, in the server's
    # currency. Both or neither.
    price_input: Decimal | None = Field(default=None, ge=0, le=PRICE_MAX)
    price_output: Decimal | None = Field(default=None, ge=0, le=PRICE_MAX)


class ModelOut(BaseModel):
    """A saved model. There is no field for its key: once saved it can only
    be replaced or removed.

    An editor sees what is needed to choose one. The rest is the owner's,
    and is none for anyone else.
    """

    id: uuid.UUID
    name: str
    model: str
    default_for_author: bool
    default_for_designer: bool
    # Whether it has a price, so that its work has a known cost.
    priced: bool
    # Owners only.
    price_input: Decimal | None
    price_output: Decimal | None
    endpoint: str | None
    key_changed_at: datetime | None
    test_status: ModelTestName | None
    test_message: str | None
    test_seconds: float | None
    tested_at: datetime | None


class ModelList(BaseModel):
    models: list[ModelOut]
    # The names of the server's own models, if it has any: what a run uses
    # when no saved model is chosen. None when the server offers none.
    server_author_model: str | None
    server_designer_model: str | None
    # Whether whoever runs the server gave each of those a price.
    server_author_priced: bool
    server_designer_priced: bool
    # The one currency every price and limit on this server is in.
    currency: str
    # False when the server has no encryption key, so none can be saved.
    can_save: bool


# --- the audit log ---------------------------------------------------------------

AuditKind = Literal["runs", "evaluations", "review", "exports", "settings"]


class AuditTarget(BaseModel):
    """What an entry was done to: its name as it was then."""

    type: str
    id: uuid.UUID | None
    name: str
    # Whether it is still there to be opened.
    exists: bool


class AuditEntryOut(BaseModel):
    """One thing someone did. There is no field for a secret."""

    id: uuid.UUID
    at: datetime
    # None when the account is no longer known; the name as it was is kept.
    user: UserRef | None
    user_name: str
    # What acted for them, if something did.
    token_name: str | None
    schedule_name: str | None
    action: str
    kind: AuditKind
    # What was done, in words built from the entry's stored facts.
    text: str
    target: AuditTarget | None


class AuditOut(BaseModel):
    entries: list[AuditEntryOut]
    # How many entries match the filters, and whether there are more after
    # these.
    total: int
    more: bool
    # Everyone who appears in the log, to filter by.
    people: list[UserRef]
    # When the workspace's first entry was written. None: there is none.
    first_at: datetime | None
    # How long entries are kept, in days. None: for as long as the
    # workspace exists.
    retention_days: int | None


# --- usage and cost --------------------------------------------------------------


class SpendingLimitUpdate(BaseModel):
    """The workspace's monthly limit on model spend. None: no limit."""

    model_config = ConfigDict(extra="forbid")

    limit: Decimal | None = Field(gt=0, le=LIMIT_MAX, decimal_places=2)
    # Whether reaching it refuses new runs and evaluations.
    stops: bool


class SpendingLimitOut(BaseModel):
    limit: Decimal | None
    stops: bool
    currency: str
    # The month counted, as "2026-11", in UTC, and what was spent in it as
    # far as it is known.
    month: str
    spent: Decimal
    # Tokens used this month by work with no known cost: not in `spent`.
    uncounted_tokens: int


class UsageWeek(BaseModel):
    """Tasks decided in one week of the month, Monday to Sunday, cut off at
    the month's ends.
    """

    starts: date
    ends: date
    accepted: int
    rejected: int


class UsageRejection(BaseModel):
    # The hard check that failed, by its name. None: the task was rejected
    # before any check could be made.
    check: str | None
    count: int


class UsageRepository(BaseModel):
    # None when the repository has been removed since: what it spent stays.
    repository_id: uuid.UUID | None
    name: str
    runs: int
    accepted: int
    rejected: int
    # None: none of its work had a known cost.
    spend: Decimal | None
    uncounted_tokens: int


class UsageModel(BaseModel):
    # The model's name as its API knows it. Never an endpoint or a key.
    model: str
    requests: int | None
    input_tokens: int | None
    output_tokens: int | None
    # None: none of its work had a known cost.
    spend: Decimal | None
    uncounted_tokens: int


class UsageOut(BaseModel):
    """What the workspace generated in a month, how much of it passed, and
    what it cost as far as that is known.
    """

    # The month, as "2026-11", in UTC; whether it is the present one; and
    # the months there is anything to show for, newest first.
    month: str
    current: bool
    months: list[str]
    currency: str
    runs: int
    evaluations: int
    tasks_accepted: int
    tasks_rejected: int
    spend: Decimal
    uncounted_tokens: int
    limit: Decimal | None
    limit_stops: bool
    weeks: list[UsageWeek]
    rejections: list[UsageRejection]
    repositories: list[UsageRepository]
    models: list[UsageModel]


class ModelDefaults(BaseModel):
    """The workspace's default for each kind of work. None clears it."""

    model_config = ConfigDict(extra="forbid")

    author_model_id: uuid.UUID | None
    designer_model_id: uuid.UUID | None


# --- generation defaults ---------------------------------------------------------


class GenerationDefaults(BaseModel):
    """What a new run in a workspace starts from. The whole set is saved
    together: nothing may be left out, and nothing unknown is accepted. The
    limits are in `utils/generation_defaults.py`.
    """

    model_config = ConfigDict(extra="forbid")

    task_count: int = Field(**_limit("task_count"))
    types: list[TaskTypeName] = Field(min_length=1)
    sizes: list[TaskSizeName] = Field(min_length=1)
    max_repairs: int = Field(**_limit("max_repairs"))
    validation_runs: int = Field(**_limit("validation_runs"))
    blind_solve: bool
    partial_patch: bool
    duplicate_percent: int = Field(**_limit("duplicate_percent"))
    # Times a repository's existing tests are run when it is checked.
    baseline_runs: int = Field(**_limit("baseline_runs"))


class GenerationDefaultsOut(BaseModel):
    # The values in force: the workspace's own, or the recommended ones.
    values: GenerationDefaults
    recommended: GenerationDefaults
    # True when the workspace has saved its own.
    is_custom: bool
    # True when what the workspace saved can no longer be read. `values` are
    # then the recommended ones, for the form to start from; no run starts
    # until an owner saves again.
    unreadable: bool


# --- sandbox limits and export settings ------------------------------------------


class SandboxLimits(BaseModel):
    """The limits a test run is held to, and the Python versions a
    repository may be built on. The whole set is saved together. The ranges
    are in `utils/sandbox_limits.py`.
    """

    model_config = ConfigDict(extra="forbid")

    time_limit_minutes: int = Field(**_sandbox_limit("time_limit_minutes"))
    memory_gb: int = Field(**_sandbox_limit("memory_gb"))
    cpus: int = Field(**_sandbox_limit("cpus"))
    python_versions: list[str] = Field(min_length=1, max_length=10)


class PythonVersionUse(BaseModel):
    version: str
    # How many repositories' newest check was built on it.
    repositories: int


class SandboxLimitsOut(BaseModel):
    # The limits in force: the workspace's own, or the recommended ones.
    values: SandboxLimits
    recommended: SandboxLimits
    is_custom: bool
    # True when what the workspace saved can no longer be read. No test
    # runs until an owner saves again.
    unreadable: bool
    # The highest each limit may be on this server.
    ceilings: dict[str, int]
    # Every version the server can build on, with how many use it.
    versions: list[PythonVersionUse]


class ExportSettings(BaseModel):
    """What a download contains, which format is offered first, and who may
    download. The whole set is saved together.
    """

    model_config = ConfigDict(extra="forbid")

    default_format: Literal["packages", "swe-bench", "harbor"]
    include_patch: StrictBool
    include_evidence: StrictBool
    include_models: StrictBool
    only_approved: StrictBool
    viewers_can_download: StrictBool


class ExportSettingsOut(BaseModel):
    values: ExportSettings
    recommended: ExportSettings
    is_custom: bool
    unreadable: bool
    # What a download made now leaves out, in words. Empty: a whole package.
    left_out: list[str]


# --- search ----------------------------------------------------------------------

SearchKind = Literal["tasks", "runs", "repositories"]
# Where in a task the words were found.
TaskMatch = Literal["title", "area", "requirement", "test"]


class TaskHit(BaseModel):
    id: uuid.UUID
    title: str
    type: TaskTypeName
    size: TaskSizeName
    area: str
    status: TaskStatusName
    review_status: ReviewStatusName | None
    repository: RepositoryRef
    matched_in: list[TaskMatch]
    # The part of the requirement around the first match, as plain text.
    # Model-written: shown as text, never interpreted.
    excerpt: str | None
    # The first test name that matched.
    test: str | None


class RunHit(BaseModel):
    id: uuid.UUID
    status: RunStatusName
    repository: RepositoryRef
    queued_at: datetime
    # True when the run's own identifier matched.
    matched_id: bool
    # How many of its tasks matched.
    matching_tasks: int


class RepositoryHit(BaseModel):
    id: uuid.UUID
    name: str
    address: str


class SearchOut(BaseModel):
    query: str
    # How many of each kind match, whatever was asked for.
    task_count: int
    run_count: int
    repository_count: int
    # The first of each; only the kind asked for, when one was.
    tasks: list[TaskHit]
    runs: list[RunHit]
    repositories: list[RepositoryHit]


# --- home and notifications ------------------------------------------------------

AttentionKind = Literal[
    "review_waiting",
    "check_failed",
    "run_failed",
    "model_failing",
    "defaults_unreadable",
    "no_repository",
]


class AttentionItem(BaseModel):
    """Something that needs someone. The page words it from the kind."""

    kind: AttentionKind
    # How many there are.
    count: int
    # The name of the one it is about, when there is exactly one: a
    # repository, a model.
    name: str | None
    # Why, in the product's own words. Never a model's.
    detail: str | None
    # A path inside the application.
    link: str


class MonthFigures(BaseModel):
    # The first day of the month counted, in UTC.
    since: datetime
    runs_started: int
    tasks_accepted: int
    tasks_rejected: int
    tasks_approved: int
    # Tokens the runs started this month reported. None when no run
    # reported any: unknown is not nought.
    model_tokens: int | None
    # What model work cost this month. None when none of it had a known
    # cost: not priced is not free.
    model_spend: Decimal | None
    currency: str


class HomeOut(BaseModel):
    attention: list[AttentionItem]
    running: list[RunSummary]
    month: MonthFigures


NotificationKind = Literal[
    "run_ended",
    "evaluation_ended",
    "model_worse",
    "review_waiting",
    "edit_ended",
    "member_joined",
    "member_left",
    "spend_limit",
    "schedule_skipped",
]


class NotificationOut(BaseModel):
    id: uuid.UUID
    kind: str
    title: str
    body: str
    # A path inside the application.
    link: str
    created_at: datetime
    read: bool


class NotificationList(BaseModel):
    notifications: list[NotificationOut]
    # How many the caller has not read in this workspace, whatever is listed.
    unread: int


class NotificationsRead(BaseModel):
    """Which to mark as read. Left out: all of them."""

    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID] | None = Field(default=None, max_length=200)


class NotificationPreferenceOut(BaseModel):
    kind: NotificationKind
    in_app: bool
    # Also by email. Off until the person switches it on (NTF-03).
    email: bool = False


class NotificationPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferences: list[NotificationPreferenceOut] = Field(max_length=20)
    # Whether "by email" can be chosen: this server sends mail. Given in an
    # answer; ignored in a request.
    email_available: bool = False


# --- API tokens ------------------------------------------------------------------

TokenLevel = Literal["read", "write"]


class WorkspaceRef(BaseModel):
    id: uuid.UUID
    name: str


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100, pattern=_ONE_LINE)
    # The workspace it is for. It works nowhere else.
    workspace_id: uuid.UUID
    level: TokenLevel
    # How long it lives. The workspace sets the most.
    days: int = Field(ge=1, le=365)


class TokenOut(BaseModel):
    """A token as it is listed. There is no field for its value, and none
    for its hash: the value is shown once, when it is made.
    """

    id: uuid.UUID
    name: str
    # The end of the value, for telling tokens apart.
    last_four: str
    level: TokenLevel
    workspace: WorkspaceRef
    # Whose it is.
    owner: UserRef
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    # False once it has expired or been revoked.
    active: bool


class TokenCreated(TokenOut):
    """The answer to making a token: the only place its value ever appears."""

    token: str


class TokenList(BaseModel):
    tokens: list[TokenOut]


class TokenRules(BaseModel):
    """What an owner decides about tokens in the workspace."""

    model_config = ConfigDict(extra="forbid")

    # The longest a new token may live, in days: 30, 90 or 365.
    max_days: Literal[30, 90, 365]
    members_may_create: bool
    # Revoke a token nobody has used for 60 days.
    revoke_unused: bool


# --- task sets -------------------------------------------------------------------

# How a set stands against its newest version.
SetState = Literal["draft", "frozen", "changed"]
# Why a set cannot be frozen now, if it cannot.
FreezeBlocked = Literal["empty", "unapproved", "unchanged"]


class TaskSetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200, pattern=_ONE_LINE)
    description: str = Field(default="", max_length=2000)
    # Tasks to start the working list with.
    task_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)


class TaskSetUpdate(BaseModel):
    """Anything left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=_ONE_LINE
    )
    description: str | None = Field(default=None, max_length=2000)


class TaskSetAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class TaskSetFreeze(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The person's own words about this version.
    note: str = Field(default="", max_length=2000)


class SetVersionSummary(BaseModel):
    number: int
    frozen_at: datetime
    frozen_by: UserRef | None
    task_count: int
    # Against the version before: worked out, not typed.
    added: int
    removed: int
    changed: int
    note: str
    # How many evaluations have been made of this version.
    evaluations: int = 0


class TaskSetSummary(BaseModel):
    """A set as shown in the list."""

    id: uuid.UUID
    name: str
    description: str
    # Tasks in the working list.
    task_count: int
    state: SetState
    # The newest version's number, if any is frozen.
    latest_version: int | None
    created_by: UserRef | None
    created_at: datetime


class SetTask(BaseModel):
    """A task in a set's working list, as it is now."""

    id: uuid.UUID
    title: str
    type: TaskTypeName
    size: TaskSizeName
    area: str
    repository: RepositoryRef
    review_status: ReviewStatusName | None
    current_revision: int | None
    # The revision the newest version holds, if the task is in it.
    frozen_revision: int | None


class SetMix(BaseModel):
    """What the working list is made of."""

    types: dict[str, int]
    sizes: dict[str, int]
    # Distinct parts of the code the tasks touch.
    areas: int
    repositories: list[str]


class TaskSetOut(TaskSetSummary):
    tasks: list[SetTask]
    mix: SetMix
    versions: list[SetVersionSummary]
    # None when the set can be frozen now.
    freeze_blocked: FreezeBlocked | None
    # What the next freeze would record against the newest version.
    pending_added: int
    pending_removed: int
    pending_changed: int


class SetVersionItem(BaseModel):
    task_id: uuid.UUID
    title: str
    type: TaskTypeName
    size: TaskSizeName
    area: str
    repository: RepositoryRef
    # The revision frozen, and the task's revision now.
    revision: int
    current_revision: int | None


class SetVersionOut(SetVersionSummary):
    task_set: WorkspaceRef
    items: list[SetVersionItem]


# --- evaluations -----------------------------------------------------------------

EvaluationStatusName = Literal[
    "queued", "running", "stopping", "completed", "failed", "stopped"
]
# What became of an attempt. The engine decides it from test results.
OutcomeName = Literal[
    "solved",
    "tests_failed",
    "broke_existing",
    "unusable_answer",
    "model_error",
    "timed_out",
    "could_not_run",
]
# The most models, and attempts in all, one evaluation may ask for: it runs
# as one job, each attempt taking minutes.
EVALUATION_MODELS_MAX = 5
EVALUATION_ATTEMPTS_MAX = starting.EVALUATION_ATTEMPTS_MAX


class EvaluationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200, pattern=_ONE_LINE)
    task_set_id: uuid.UUID
    # The frozen version's number.
    version: int = Field(ge=1)
    # The saved models to measure. None in the list is the server's own.
    model_ids: list[uuid.UUID | None] = Field(
        min_length=1, max_length=EVALUATION_MODELS_MAX
    )
    attempts: int = Field(default=1, ge=1, le=3)
    # For one attempt: the model's requests and the test run together.
    time_limit_minutes: int = Field(default=15, ge=5, le=60)


class EvaluationModel(BaseModel):
    """A model as an evaluation recorded it. Never an endpoint or a key."""

    key: str
    name: str
    model: str


class EvaluationSummary(BaseModel):
    id: uuid.UUID
    name: str
    status: EvaluationStatusName
    task_set: WorkspaceRef
    version: int
    task_count: int
    models: list[EvaluationModel]
    # Attempts decided so far, and the most there can be.
    decided: int
    attempts_at_most: int
    started_by: UserRef | None
    # The name of the schedule that started it, if one did.
    started_by_schedule: str | None = None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class EvaluationSettings(BaseModel):
    attempts: int
    time_limit_minutes: int
    # How a model worked on a task.
    solver: str


class ModelTotals(EvaluationModel):
    # Tasks this model has a result for, and how many of them it solved.
    tasks_decided: int
    solved: int
    # Over the attempts made. None when none was made.
    average_seconds: float | None
    # What the model reported using. None when it reported nothing.
    input_tokens: int | None
    output_tokens: int | None
    # What its attempts cost. None when none had a known cost.
    cost: Decimal | None


class CellResult(BaseModel):
    """What one model made of one task: the attempt that solved it, or the
    last one made.
    """

    result_id: uuid.UUID
    outcome: OutcomeName
    attempt: int
    new_tests: int
    not_passing: int
    broken: int


class EvaluationTask(BaseModel):
    task_id: uuid.UUID
    title: str
    type: TaskTypeName
    size: TaskSizeName
    revision: int
    # By model key. A model with no result for the task yet is absent.
    results: dict[str, CellResult]


class EvaluationGroups(BaseModel):
    """Tasks every model has a result for, by how many solved them."""

    solved_by_all: int
    solved_by_some: int
    solved_by_none: int


class EvaluationOut(EvaluationSummary):
    settings: EvaluationSettings
    totals: list[ModelTotals]
    # The currency of every cost here.
    currency: str
    tasks: list[EvaluationTask]
    groups: EvaluationGroups
    error: str | None
    stop_requested_at: datetime | None


class AttemptOut(BaseModel):
    """One attempt in full. The change is what the model wrote: data."""

    id: uuid.UUID
    task_id: uuid.UUID
    title: str
    revision: int
    model: EvaluationModel
    attempt: int
    outcome: OutcomeName
    detail: str
    new_tests: int
    new_tests_not_passing: list[str]
    existing_tests_broken: list[str]
    files_changed: list[str]
    patch: str
    seconds: float
    input_tokens: int | None
    output_tokens: int | None
    # None: not known. The model had no price, or reported no counts.
    cost: Decimal | None
    currency: str
    created_at: datetime


# --- comparing evaluations -------------------------------------------------------


class ComparedEvaluation(BaseModel):
    id: uuid.UUID
    name: str
    queued_at: datetime
    finished_at: datetime | None
    settings: EvaluationSettings


class ModelComparison(BaseModel):
    """One model in both evaluations: what it solved each time."""

    key: str
    name: str
    # The model's name at each time. They differ if the saved model was
    # changed in between.
    model_earlier: str
    model_later: str
    solved_earlier: int
    solved_later: int


class ResultChange(BaseModel):
    """A task one model solved one time and not the other."""

    task_id: uuid.UUID
    title: str
    revision: int
    model_key: str
    model_name: str
    earlier: CellResult
    later: CellResult
    change: Literal["improved", "worse"]


class ComparisonOut(BaseModel):
    task_set: WorkspaceRef
    version: int
    task_count: int
    # The one started first, whichever order they were asked for in.
    earlier: ComparedEvaluation
    later: ComparedEvaluation
    # True when attempts per task or the time limit were not the same.
    settings_differ: bool
    models: list[ModelComparison]
    # Models in one of the two only. Listed, not compared.
    only_earlier: list[EvaluationModel]
    only_later: list[EvaluationModel]
    changes: list[ResultChange]
    # Of the results compared: how many changed, and how many did not. "The
    # same" includes a task not solved both times for different reasons.
    changed: int
    same: int


# --- schedules -------------------------------------------------------------------

ScheduleKind = Literal["evaluation", "run", "recheck"]
ScheduleFrequency = Literal["daily", "weekly", "monthly"]
ScheduleTrigger = Literal["timetable", "branch"]


class ScheduleEvaluation(BaseModel):
    """The new-evaluation form's choices, kept to be made again each time."""

    model_config = ConfigDict(extra="forbid")

    task_set_id: uuid.UUID
    version: int = Field(ge=1)
    model_ids: list[uuid.UUID | None] = Field(
        min_length=1, max_length=EVALUATION_MODELS_MAX
    )
    attempts: int = Field(default=1, ge=1, le=3)
    time_limit_minutes: int = Field(default=15, ge=5, le=60)


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200, pattern=_ONE_LINE)
    kind: ScheduleKind
    # What starts it: its timetable, or a new commit on a repository's
    # branch (docs/PLATFORM_SLICES.md, P13).
    trigger: ScheduleTrigger = "timetable"
    # The timetable: needed for one, and not taken for a branch.
    frequency: ScheduleFrequency | None = None
    # The day of the week for a weekly schedule: 0 is Monday.
    weekday: int | None = Field(default=None, ge=0, le=6)
    # The time of day, in UTC.
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)
    # What the kind needs: one of these, matching `kind`; neither for a
    # re-check.
    evaluation: ScheduleEvaluation | None = None
    run: RunCreate | None = None
    # For a re-check that watches a branch: the repository to watch. A run
    # that watches a branch watches the repository it runs on.
    repository_id: uuid.UUID | None = None


class ScheduleUpdate(BaseModel):
    """Anything left out stays as it is. What a schedule does cannot be
    changed: delete it and make another.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(
        default=None, min_length=1, max_length=200, pattern=_ONE_LINE
    )
    enabled: bool | None = None
    frequency: ScheduleFrequency | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    hour: int | None = Field(default=None, ge=0, le=23)
    minute: int | None = Field(default=None, ge=0, le=59)


class ScheduleLast(BaseModel):
    """What happened the last time a schedule was due or was run."""

    at: datetime
    # "started", "skipped" or "refused".
    outcome: str
    # Why, in words that are safe to show.
    detail: str
    # The run or evaluation it started most recently, and how that stands
    # now. Still given when this last time was skipped or refused.
    run_id: uuid.UUID | None
    evaluation_id: uuid.UUID | None
    status: str | None
    # A line about how it went: "5 of 6 accepted".
    summary: str | None


class ScheduleWatching(BaseModel):
    """The branch a schedule watches, and what it last saw there."""

    repository_id: uuid.UUID
    repository_name: str
    # None: the repository's default branch.
    branch: str | None
    # The newest commit when it was last looked at. None before the first
    # look.
    seen_commit: str | None
    looked_at: datetime | None
    # Why the last look failed, in words that are safe to show.
    problem: str | None
    # A check of the new commit is going, and a run follows it.
    waiting_for_check: bool


class ScheduleOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: ScheduleKind
    trigger: ScheduleTrigger
    # For a schedule that watches a branch.
    watching: ScheduleWatching | None
    # What it does, in two lines of words: "Evaluate 3 models" and "on
    # version 3 of Storefront".
    does: str
    scope: str
    # The timetable, as stored (none for a branch), and what starts it in
    # words.
    frequency: ScheduleFrequency | None
    weekday: int | None
    hour: int | None
    minute: int | None
    when: str
    enabled: bool
    # Why the product switched it off, when it did.
    paused_reason: str | None
    # None while it is off.
    next_run_at: datetime | None
    last: ScheduleLast | None
    created_by: UserRef | None
    created_at: datetime
