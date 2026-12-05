"""Database tables, as SQLAlchemy models.

One PostgreSQL schema and one set of Alembic migrations (docs/TDD.md, 5.1).
A migration is written by hand for every change here, and a test compares the
two, so the models and the migrations cannot drift apart.

Tables are added by the slice that first uses them: identity in P1,
repositories and their environment checks in P2, source credentials in P2b,
runs, their tasks and their events in P3, a task's revisions and review
decisions in P5, edits of a task in P5b, invitations in P6a, saved models in P6c.

Every table outside identity carries `workspace_id`, and every query on it
filters by workspace, so one workspace can never read another's rows.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    and_,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    foreign,
    mapped_column,
    relationship,
)

# Explicit names for every constraint and index. Without them the database
# chooses names, and a later migration that has to drop one cannot name it.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Role(enum.StrEnum):
    """What a member may do in a workspace (docs/TDD.md, 8.2)."""

    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def _text_enum(enum_class: type[enum.StrEnum], name: str) -> Enum:
    """An enum stored as text with a check constraint, not a PostgreSQL enum
    type: adding a value is then an ordinary migration.
    """
    return Enum(
        enum_class,
        native_enum=False,
        length=20,
        values_callable=lambda members: [member.value for member in members],
        name=name,
        create_constraint=True,
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _id()
    # Stored lower-case, so sign-in does not depend on how the address was typed.
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # An Argon2id hash, including its parameters. Never the password.
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # A deactivated user cannot sign in and their sessions stop working.
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_at: Mapped[datetime] = _created_at()

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    created_at: Mapped[datetime] = _created_at()
    # What a new run starts from, if the workspace has set its own. None
    # means the recommended values. Read only through
    # `utils/generation_defaults.read`, which checks it.
    generation_defaults: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Rules an owner sets for API tokens (docs/PLATFORM_SLICES.md, P6f).
    # The longest a new token may live, in days.
    token_max_days: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="90"
    )
    # Off: no new tokens, and existing ones stop working until it is on again.
    members_may_create_tokens: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    # On: the scheduler revokes a token nobody has used for 60 days.
    revoke_unused_tokens: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    # The most the workspace means to spend on models in a calendar month,
    # in the server's currency (docs/PLATFORM_SLICES.md, P11). None: no
    # limit.
    spending_limit: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # On: reaching the limit refuses new runs and evaluations. Off: it only
    # tells the owners.
    spending_limit_stops: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # The limits a test run is held to and the Python versions a repository
    # may be built on, if the workspace has set its own
    # (docs/PLATFORM_SLICES.md, P16). None means the recommended ones. Read
    # only through `utils/sandbox_limits`, which checks it.
    sandbox_limits: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # What a download contains and who may download. None means the
    # recommended settings. Read only through `utils/export_settings`.
    export_settings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    memberships: Mapped[list[Membership]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class Membership(Base):
    """A user's role in a workspace. One row per user and workspace."""

    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "workspace_id"),)

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[Role] = mapped_column(_text_enum(Role, "role"), nullable=False)
    created_at: Mapped[datetime] = _created_at()

    user: Mapped[User] = relationship(back_populates="memberships")
    workspace: Mapped[Workspace] = relationship(back_populates="memberships")


class Session(Base):
    """A browser session (docs/TDD.md, 8.1).

    Only a hash of the session token is stored, so a copy of this table cannot
    be used to sign in. Ending a session deletes its row.
    """

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # SHA-256 of the token, hex encoded.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _created_at()
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # The earlier of the idle limit and the absolute limit; moved forward on use.
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    # Shown on the account page so a user can recognise a session. Not used to
    # decide anything.
    user_agent: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    address: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    user: Mapped[User] = relationship()


class SourceCredential(Base):
    """An access token for one Git host, used to clone private repositories
    (docs/PLATFORM_SLICES.md, P2b).

    The secret is stored encrypted (`utils/crypto.py`) and is decrypted only
    by a worker at the moment of cloning. No API route returns it.
    """

    __tablename__ = "source_credentials"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # The one host this credential may be sent to, lower-case. Fixed when the
    # credential is created: a different host is a different credential.
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    # Sent with the token. Most hosts accept anything; some need the account's.
    username: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # A random nonce followed by the AES-GCM ciphertext. Never the token.
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # Which key in `ENCRYPTION_KEYS` encrypted it, so the key can be changed.
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()
    secret_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # When a worker last cloned with it. None if it never has.
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Invitation(Base):
    """An offer to join a workspace with a role, for one email address
    (docs/PLATFORM_SLICES.md, P6a).

    The person is given a link holding a random token. Only a hash of the
    token is stored, so a copy of this table cannot be used to join. An
    invitation works once and expires.
    """

    __tablename__ = "invitations"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Stored lower-case. The invitation can be accepted only as this address.
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    role: Mapped[Role] = mapped_column(
        _text_enum(Role, "invitation_role"), nullable=False
    )
    # SHA-256 of the token, hex encoded.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # Set when it was used. It cannot be used again.
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    accepted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Set when an owner withdrew it, or a newer invitation replaced it.
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    workspace: Mapped[Workspace] = relationship()
    inviter: Mapped[User | None] = relationship(foreign_keys=[invited_by])


class ModelTest(enum.StrEnum):
    UNTESTED = "untested"
    TESTING = "testing"
    OK = "ok"
    FAILED = "failed"


class ModelCredential(Base):
    """A model a workspace has saved: where it is, what it is called there,
    and its key (docs/PLATFORM_SLICES.md, P6c).

    The key is stored encrypted (`utils/crypto.py`) and is decrypted only by
    a worker, when a run or a test starts. No API route returns it.
    """

    __tablename__ = "model_credentials"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # An address that passed `utils.model_endpoint.check_endpoint`. Checked
    # again every time the model is used.
    endpoint: Mapped[str] = mapped_column(String(500), nullable=False)
    # The model's name at that endpoint.
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    # What the model costs for a million tokens, in and out, in the
    # server's currency, as its owner stated it. Both or neither. None: not
    # priced, so its work has no known cost.
    price_input: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    price_output: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    # A random nonce followed by the AES-GCM ciphertext. Never the key.
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # The workspace's default for the agents that write tasks (the author,
    # and the solver), and for the agent that designs them. At most one
    # model has each.
    default_for_author: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    default_for_designer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    # The last test: whether the model answered one small request.
    test_status: Mapped[ModelTest] = mapped_column(
        _text_enum(ModelTest, "model_test"),
        nullable=False,
        default=ModelTest.UNTESTED,
        server_default="untested",
    )
    # Why it did not answer, when it did not.
    test_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # When the test in progress was asked for, so a result is recorded only
    # for the request it belongs to.
    test_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()
    secret_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TaskSet(Base):
    """A named list of approved tasks that models are measured against
    (docs/PLATFORM_SLICES.md, P7).

    A set has a working list (`TaskSetTask`), which changes, and versions
    (`TaskSetVersion`), which never do.
    """

    __tablename__ = "task_sets"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Set in code when it is made.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    creator: Mapped[User | None] = relationship()


class TaskSetTask(Base):
    """A task in a set's working list: what the next version will hold. It
    names the task, not a revision: it means the task as it is now.
    """

    __tablename__ = "task_set_tasks"

    task_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task_sets.id", ondelete="CASCADE"), primary_key=True
    )
    # A task goes with its repository, and then leaves the lists it was in.
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Set in code when it is added: the order tasks are shown in.
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TaskSetVersion(Base):
    """A set as it was when it was frozen. Written once, with its items, in
    one transaction, and never changed (SET-02).
    """

    __tablename__ = "task_set_versions"
    __table_args__ = (UniqueConstraint("task_set_id", "number"),)

    id: Mapped[uuid.UUID] = _id()
    # RESTRICT: a set with a version is a record others point at, and is
    # not removed by removing the set.
    task_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task_sets.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    # The person's own words about it.
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Against the version before, worked out when it was frozen.
    added: Mapped[int] = mapped_column(Integer, nullable=False)
    removed: Mapped[int] = mapped_column(Integer, nullable=False)
    changed: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    freezer: Mapped[User | None] = relationship()


class TaskSetVersionItem(Base):
    """One task in a frozen version, at the revision that was approved when
    it was frozen. Never changed.
    """

    __tablename__ = "task_set_version_items"
    __table_args__ = (
        # RESTRICT: what a frozen version points at cannot be removed. A
        # revision goes only with its task, and a task only with its
        # repository, so this is what keeps a repository in a frozen
        # version from being removed.
        ForeignKeyConstraint(
            ["task_id", "revision"],
            ["task_revisions.task_id", "task_revisions.number"],
            ondelete="RESTRICT",
        ),
    )

    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task_set_versions.id", ondelete="CASCADE"), primary_key=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # Its place in the version, in the order of the working list.
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class Schedule(Base):
    """Work that starts by itself on a timetable (docs/PLATFORM_SLICES.md,
    P10): an evaluation, a generation run, or a re-check of the workspace's
    repositories. Or when a repository's branch gets a new commit (P13): a
    re-check of that repository, which a run can follow.

    It stores the choices a person would make on the form, and starts the
    work as its maker, by the same rules (`dal/starting.py`).
    """

    __tablename__ = "schedules"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # "evaluation", "run" or "recheck". Text: a new kind is not a migration.
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # What that kind needs: the form's choices.
    target: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # "daily", "weekly" or "monthly"; the day of the week for weekly (0 is
    # Monday); the time of day, in UTC.
    # None for a schedule that watches a branch: it has no timetable.
    frequency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What starts it: "timetable", or "branch" when a repository's branch
    # gets a new commit.
    trigger: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="timetable"
    )
    # For a branch schedule: the repository it watches. The schedule goes
    # with the repository.
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # The newest commit of the branch when it was last looked at. Moved
    # forward in the transaction that claims a change, before anything is
    # started, so a change starts at most once. None until the first look,
    # which only records it.
    seen_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    looked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Why the last look failed, in words that are safe to show. None when
    # it did not.
    look_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The check of the new commit that a run is waiting for.
    waiting_check_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("environments.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    # Why it was switched off by the product, when it was: its maker left.
    paused_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When it starts next. Moved forward in the transaction that claims a
    # due time, before anything is started, so a time starts at most once.
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # What happened the last time it was due: "started", "skipped" or
    # "refused", with why in words that are safe to show, and what it
    # started.
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    last_evaluation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    # Whose work it starts.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    creator: Mapped[User | None] = relationship()
    repository: Mapped[Repository | None] = relationship()


class EvaluationStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # Asked to stop; its worker ends it after the attempt in progress.
    STOPPING = "stopping"
    COMPLETED = "completed"
    # It could not be carried out at all. What was decided is kept.
    FAILED = "failed"
    STOPPED = "stopped"


class Evaluation(Base):
    """Models measured against a frozen version of a task set
    (docs/PLATFORM_SLICES.md, P8).

    It records what it used: the version, each model's name, the settings and
    how the models worked. Never an endpoint or a key.
    """

    __tablename__ = "evaluations"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # RESTRICT: a version a result was measured against stays.
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task_set_versions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[EvaluationStatus] = mapped_column(
        _text_enum(EvaluationStatus, "evaluation_status"), nullable=False, index=True
    )
    # attempts per task, the time limit per attempt, and how a model works.
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # The models, in the order chosen: a key that names each within this
    # evaluation, the saved model's id (none for the server's own), and its
    # name and model name as they were.
    models: Mapped[list] = mapped_column(JSONB, nullable=False)
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Set in code when it is made: the order evaluations are listed in.
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    stop_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The schedule that started it, if one did.
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("schedules.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Why it failed, in words that are safe to show.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The worker carrying it out, when it last reported, and how many times
    # it has been started.
    worker: Mapped[str | None] = mapped_column(String(200), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    starter: Mapped[User | None] = relationship()
    schedule: Mapped[Schedule | None] = relationship()


class EvaluationResult(Base):
    """One attempt at one task by one model. Written once, when it is
    decided, and never changed.
    """

    __tablename__ = "evaluation_results"
    __table_args__ = (
        # One result for an attempt, however often the job is started.
        UniqueConstraint("evaluation_id", "task_id", "model_key", "attempt"),
        ForeignKeyConstraint(
            ["task_id", "revision"],
            ["task_revisions.task_id", "task_revisions.number"],
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    evaluation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("evaluations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # The revision attempted: the one the version froze.
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    model_key: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    # One of the engine's outcomes (`engine/evaluate.py`). Text: a new
    # outcome is then not a migration.
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    new_tests: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    new_tests_not_passing: Mapped[list] = mapped_column(JSONB, nullable=False)
    existing_tests_broken: Mapped[list] = mapped_column(JSONB, nullable=False)
    files_changed: Mapped[list] = mapped_column(JSONB, nullable=False)
    # The change the model wrote. Model output: shown as data.
    patch: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="", deferred=True
    )
    seconds: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    # What the model reported using for this attempt. None: not reported.
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What the attempt cost at the price in force when it was made. None:
    # not known, because the model had no price or reported no counts.
    cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    # Set in code when it is decided.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Email(Base):
    """A message to send, or one that was sent (docs/PLATFORM_SLICES.md,
    P15).

    The API stores it and a worker sends it. Its text is plain, built by
    code. A link's secret, where the message carries one, is held encrypted
    and apart from the text while the message waits, is decrypted only in
    the worker at the moment of sending, and is removed once the message
    has gone or been given up on.
    """

    __tablename__ = "emails"
    __table_args__ = (Index("ix_emails_status_next_try_at", "status", "next_try_at"),)

    id: Mapped[uuid.UUID] = _id()
    # "invitation", "password_reset", "notification" or "test".
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    to_address: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    # The text, with markers where the worker puts the application's address
    # and the link.
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # The path the message's link leads to, inside the application, with a
    # marker where the secret goes if there is one.
    link_path: Mapped[str | None] = mapped_column(Text)
    # A random nonce followed by the ciphertext of the link's secret. Never
    # the secret. None when there is none, and once the message has ended.
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_version: Mapped[int | None] = mapped_column(Integer)
    # "queued", "sending", "sent" or "failed".
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="queued"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Why the last try failed, in words that are safe to show.
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # When to try next. Set in code.
    next_try_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The invitation it carries, so the members page can say how it stands.
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invitations.id", ondelete="CASCADE"), index=True
    )


class PasswordReset(Base):
    """A link by which someone who forgot their password sets a new one.
    Only a hash of the link's secret is stored. It works once, and for an
    hour.
    """

    __tablename__ = "password_resets"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # SHA-256 of the secret, hex encoded.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEntry(Base):
    """One thing someone did in a workspace (docs/PLATFORM_SLICES.md, P14):
    who, what, to what, and when.

    Written only by `dal/audit.record`, in the transaction that makes the
    change it describes. Never changed and never removed through the
    product: there is no code that does either, and a trigger on the table
    (migration 0019) refuses both. The one exception is retention, through
    `dal/audit.delete_expired`.

    People and things are named by plain ids and by their names as they
    were, not by references: an entry must still read after they are gone,
    and removing them must not touch it.
    """

    __tablename__ = "audit_entries"
    __table_args__ = (Index("ix_audit_entries_workspace_id_at", "workspace_id", "at"),)

    id: Mapped[uuid.UUID] = _id()
    # Restricted, not cascaded: removing a workspace must not silently
    # remove its record.
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    # Set in code.
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Who did it: the person, and their name as it was.
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    user_name: Mapped[str] = mapped_column(String(320), nullable=False)
    # What acted for them, if something did: an API token's name, or a
    # schedule's.
    token_name: Mapped[str | None] = mapped_column(String(100))
    schedule_name: Mapped[str | None] = mapped_column(String(200))
    # What was done, as a code the page turns into words, and its kind.
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    # What it was done to: its type, its id, and its name as it was.
    target_type: Mapped[str | None] = mapped_column(String(30))
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_name: Mapped[str] = mapped_column(
        String(500), nullable=False, server_default=""
    )
    # A few facts that say what changed, from a fixed list for each action.
    # Never a secret.
    facts: Mapped[dict] = mapped_column(JSONB, nullable=False)


class UsageLine(Base):
    """One piece of model work: what was used, and what it cost at the
    price in force then (docs/PLATFORM_SLICES.md, P11).

    Written only by `dal/usage.record`, with the work it describes, and
    never changed: a price changed later changes what later work costs. It
    outlives the run, the evaluation and the repository it names, so that
    what was spent stays spent.
    """

    __tablename__ = "usage_lines"
    __table_args__ = (Index("ix_usage_lines_workspace_id_at", "workspace_id", "at"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    # When the work was recorded. Set in code.
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # "run" or "evaluation".
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), index=True
    )
    evaluation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("evaluations.id", ondelete="SET NULL"), index=True
    )
    repository_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repositories.id", ondelete="SET NULL")
    )
    # The repository's name as it was, for when it has been removed.
    repository_name: Mapped[str | None] = mapped_column(String(200))
    # Which agent did the work: designer, author, solver.
    agent: Mapped[str] = mapped_column(String(30), nullable=False)
    # The model's name as its API knows it. Never an endpoint or a key.
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    requests: Mapped[int | None] = mapped_column(Integer)
    # As the model reported them. None: it did not.
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    # The price in force, for a million tokens. None: there was none.
    price_input: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    price_output: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    # None: not known. Never nought in its place.
    cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))


class ApiToken(Base):
    """A member's token for using one workspace from a script
    (docs/PLATFORM_SLICES.md, P6f).

    Only a hash of the value is stored, with its last four characters for
    telling tokens apart, so a copy of this table cannot be used in a
    token's place. A token is never changed after it is made, except to be
    revoked and to note when it was last used.
    """

    __tablename__ = "api_tokens"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # SHA-256 of the value, hex encoded.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    last_four: Mapped[str] = mapped_column(String(4), nullable=False)
    # "read" (what a viewer can) or "write" (what an editor can). Never more:
    # a token cannot do what only an owner can.
    level: Mapped[str] = mapped_column(String(10), nullable=False)
    # Set in code when it is made.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[User] = relationship()


class Notification(Base):
    """Something a person is told about, in one workspace
    (docs/PLATFORM_SLICES.md, P6d). Written only by `dal/notifications.py`.

    The text is built by code from stored facts when it is written; the link
    is a path inside the application. Neither comes from a model.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        # One event tells one person once, however many times the code that
        # records it runs: a run started again after its worker died ends
        # once.
        UniqueConstraint("user_id", "kind", "subject"),
        Index(
            "ix_notifications_user_workspace_read", "user_id", "workspace_id", "read_at"
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    # What it is about, for telling one event from another of its kind: a
    # run's id, an edit's id.
    subject: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    link: Mapped[str] = mapped_column(String(300), nullable=False)
    # Set in code when it is written: see `dal/notifications.py`.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class NotificationPreference(Base):
    """A person's choice about one kind of notification. No row means they
    are told.
    """

    __tablename__ = "notification_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(40), primary_key=True)
    in_app: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Nothing sends email yet. The column is here so that choosing it later
    # is not a change of shape.
    email: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")


class Repository(Base):
    """A codebase a workspace generates tasks from."""

    __tablename__ = "repositories"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # An https address that passed `utils.git_address.check_address`. Never
    # holds a user name or password.
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    # The branch, tag or commit asked for. None means the default branch.
    ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # The repository's licence as a person recorded it, an SPDX name such as
    # BSD-3-Clause. Written into its tasks when they are downloaded as Harbor
    # tasks. None: not recorded, and the tasks say so.
    license: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The credential to clone with. None for a public repository. No
    # `ondelete`: a credential that a repository uses cannot be deleted, and
    # the check is made when the statement ends, so deleting a whole workspace
    # (which removes both) still works.
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_credentials.id"), nullable=True, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()

    credential: Mapped[SourceCredential | None] = relationship()
    environments: Mapped[list[Environment]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        order_by="Environment.queued_at.desc()",
    )


class CheckStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"


class Environment(Base):
    """One environment check of a repository (engine stage 1).

    A row per check. A repository's current environment is its newest row, so
    earlier checks stay as history.
    """

    __tablename__ = "environments"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[CheckStatus] = mapped_column(
        _text_enum(CheckStatus, "check_status"), nullable=False, index=True
    )

    # What the user asked for. None means "detect it" or "use the default".
    requested_install_cmd: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_test_cmd: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_python_version: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )

    # What the check found. Set as it goes; all set once it is ready.
    commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    install_cmd: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_cmd: Mapped[str | None] = mapped_column(Text, nullable=True)
    python_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    image: Mapped[str | None] = mapped_column(String(300), nullable=True)
    passing_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failing_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flaky_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Names of the tests that are set aside, shown on the repository page.
    failing_tests: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    flaky_tests: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    # The engine's full record of the environment, including the names of
    # every reliably passing test, which a run needs in order to validate
    # tasks. Large (thousands of names), so it is loaded only when asked for.
    engine_env: Mapped[dict | None] = mapped_column(JSONB, nullable=True, deferred=True)

    # Progress and failure. `step` is the step in progress or last reached.
    step: Mapped[str | None] = mapped_column(String(20), nullable=True)
    failed_step: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # One line saying why it failed, and the end of the output.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Which worker has it and when it last reported, so a check whose worker
    # died can be found and retried (docs/TDD.md, 7.2).
    worker: Mapped[str | None] = mapped_column(String(200), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    repository: Mapped[Repository] = relationship(back_populates="environments")


class RunStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # A member asked for it to stop; the worker has not yet reached a point
    # where it can.
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


class Run(Base):
    """One generation run: engine stages 2 to 6 for a repository
    (docs/PLATFORM_SLICES.md, P3).

    A run is tied to one environment check and judges every task against that
    check's commit and its list of reliably passing tests.
    """

    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("environments.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[RunStatus] = mapped_column(
        _text_enum(RunStatus, "run_status"), nullable=False, index=True
    )
    # The stage in progress or last reached: prepare, map, propose, build.
    stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # What was asked for: task count, types, sizes, repair attempts, test runs
    # per task, and which advisory checks are on.
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False)

    # None until the designer has answered. Then: how many it proposed, and
    # the titles that were dropped, with the reason for the invalid ones.
    proposed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dropped_as_duplicate: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    dropped_as_invalid: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)

    # Model name per agent, and the requests and tokens each used. No
    # endpoint and no key.
    models: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    failed_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)

    worker: Mapped[str | None] = mapped_column(String(200), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # The name of the API token the run was started with, if it was started
    # with one. The name as it was then: the token may be gone since.
    started_with_token: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The schedule that started it, if one did. It is then its maker's run.
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("schedules.id", ondelete="SET NULL"), nullable=True, index=True
    )
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    stop_requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    stop_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    repository: Mapped[Repository] = relationship()
    environment: Mapped[Environment] = relationship()
    starter: Mapped[User | None] = relationship(foreign_keys=[started_by])
    schedule: Mapped[Schedule | None] = relationship()
    tasks: Mapped[list[Task]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="Task.position"
    )


class ReviewStatus(enum.StrEnum):
    """Whether a task the checks accepted is also wanted. Decided by a
    person, and never able to make an invalid task valid.
    """

    AWAITING = "awaiting"
    APPROVED = "approved"
    # Turned down by a reviewer. Not the same as `TaskStatus.REJECTED`, which
    # is the checks' verdict.
    REJECTED = "rejected"


class TaskStatus(enum.StrEnum):
    PENDING = "pending"
    BUILDING = "building"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    # The run ended before this task was decided.
    SKIPPED = "skipped"


class Task(Base):
    """One proposal a run kept, and what became of it.

    Created `pending` when the proposals are selected, so a run that is
    resumed knows what is left without asking the designer again.
    """

    __tablename__ = "tasks"
    __table_args__ = (UniqueConstraint("run_id", "position"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Order within the run, from 1.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # A folder-safe id made from the position and title, as the engine names
    # packages: 001-add-percentage-discounts.
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    type: Mapped[str] = mapped_column(String(30), nullable=False)
    size: Mapped[str] = mapped_column(String(30), nullable=False)
    area: Mapped[str] = mapped_column(String(500), nullable=False)
    # The whole proposal, as the engine needs it to build the task.
    spec: Mapped[dict] = mapped_column(JSONB, nullable=False)

    status: Mapped[TaskStatus] = mapped_column(
        _text_enum(TaskStatus, "task_status"), nullable=False, index=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # What was wrong with each failed attempt, in order.
    attempt_failures: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Why it was rejected. None for an accepted task.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Each check of the last attempt: name, passed, hard, detail, data.
    checks: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # The end of the last attempt's test output, kept for a rejected task so
    # its page can show why it failed. None for an accepted task, and for a
    # task rejected before any test was run.
    log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    files_changed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lines_changed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The number of the revision that is the task now: what its page shows,
    # what is reviewed and what is downloaded. None for a task the checks did
    # not accept, which has no revision.
    # What search looks in, beside the title and the area: the requirement
    # and the test names of the current revision. Written only by
    # `dal/revisions.add_revision`, so they say what the task says now. Empty
    # for a task the checks rejected, which has no package.
    search_requirement: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=""
    )
    search_tests: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    current_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The latest review decision on the current revision, or `awaiting` if
    # there is none. Kept here as well as in `task_reviews` because the
    # library filters by it; the two are written in one transaction. None for
    # a task the checks did not accept: it is never reviewed.
    review_status: Mapped[ReviewStatus | None] = mapped_column(
        _text_enum(ReviewStatus, "review_status"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    run: Mapped[Run] = relationship(back_populates="tasks")
    revisions: Mapped[list[TaskRevision]] = relationship(
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="TaskRevision.number",
    )
    # The current revision, read only: it is chosen by `current_revision`.
    revision: Mapped[TaskRevision | None] = relationship(
        primaryjoin=lambda: and_(
            foreign(TaskRevision.task_id) == Task.id,
            TaskRevision.number == Task.current_revision,
        ),
        viewonly=True,
        uselist=False,
    )

    @property
    def package(self) -> dict | None:
        """The current revision's package: path -> content, exactly the files
        the engine would write to disk. None for a task with no revision.
        """
        return self.revision.package if self.revision is not None else None


class RevisionOrigin(enum.StrEnum):
    # Written by a run, when the checks accepted the task.
    GENERATED = "generated"
    # A member's edit that passed the checks again (slice P5b).
    EDIT = "edit"
    # A copy of an earlier revision, made current again (slice P5b).
    RESTORE = "restore"


class TaskRevision(Base):
    """One version of an accepted task: its package, as it was at that point.

    Never changed after it is written. A change to a task is a new revision,
    so what someone reviewed, and what was downloaded, can always be found
    again.
    """

    __tablename__ = "task_revisions"
    __table_args__ = (UniqueConstraint("task_id", "number"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # From 1, within the task.
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[RevisionOrigin] = mapped_column(
        _text_enum(RevisionOrigin, "revision_origin"), nullable=False
    )
    # The package, as path -> content: exactly the files the engine would
    # write to disk. A few kilobytes to a few hundred, so loaded only when
    # asked for.
    package: Mapped[dict] = mapped_column(JSONB, nullable=False, deferred=True)
    # None for a revision a run generated.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()

    task: Mapped[Task] = relationship(back_populates="revisions")
    author: Mapped[User | None] = relationship()


class ReviewDecision(enum.StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class TaskReview(Base):
    """One review decision on one revision of a task. Only ever added to: a
    changed mind is a new row, so who decided what, and when, is kept.
    """

    __tablename__ = "task_reviews"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The number of the revision that was read and decided on.
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[ReviewDecision] = mapped_column(
        _text_enum(ReviewDecision, "review_decision"), nullable=False
    )
    # Required when rejecting; optional when approving.
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User | None] = relationship()


class RunEvent(Base):
    """Something that happened in a run, in order.

    Numbered from 1 within the run, so a page can ask for "everything after
    the last one I have".
    """

    __tablename__ = "run_events"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EditStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    # Every hard check passed, and the edit became a revision.
    VALID = "valid"
    # A hard check failed. The task is as it was.
    INVALID = "invalid"
    # It could not be validated at all: the clone was refused, say.
    FAILED = "failed"


class TaskEdit(Base):
    """A member's change to a task, and what validating it found
    (docs/PLATFORM_SLICES.md, P5b).

    An edit is not a revision. It becomes one only if the same six checks
    that accept a generated task pass on it; otherwise it stays here, with
    the checks that failed, and the task is as it was. So every revision
    that exists has passed the checks.
    """

    __tablename__ = "task_edits"

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The number of the revision that was edited.
    based_on: Mapped[int] = mapped_column(Integer, nullable=False)
    # What was submitted: the requirement, the reference patch, and the test
    # files as repository path -> content.
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    patch: Mapped[str] = mapped_column(Text, nullable=False)
    tests: Mapped[dict] = mapped_column(JSONB, nullable=False)

    status: Mapped[EditStatus] = mapped_column(
        _text_enum(EditStatus, "edit_status"), nullable=False, index=True
    )
    # Each check that was run: name, passed, hard, detail.
    checks: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # The end of the test output, when a check failed.
    log_tail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Why it could not be validated, when it could not.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The number of the revision it became, if it passed.
    revision: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    worker: Mapped[str | None] = mapped_column(String(200), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    author: Mapped[User | None] = relationship()
