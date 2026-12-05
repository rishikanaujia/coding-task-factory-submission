"""Tests for workspaces, health, the error format and the admin command."""

from __future__ import annotations

import uuid

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Membership, Role, User, Workspace
from task_factory.server import admin, identity
from task_factory.server.deps import require_role
from task_factory.server.errors import ApiError
from task_factory.server.routers.health import VERSION
from task_factory.server.settings import Settings, SettingsError, check_origin
from task_factory.server.tests.conftest import PASSWORD


def test_a_member_can_read_their_workspace(signed_in, owner):
    """The plain case, with the caller's role."""
    _, workspace = owner

    response = signed_in.get(f"/api/v1/workspaces/{workspace.id}")

    assert response.status_code == 200
    assert response.json() == {
        "id": str(workspace.id),
        "name": "Acme",
        "slug": "acme",
        "role": "owner",
    }


def test_a_workspace_needs_a_session(client, owner):
    """No session: 401, not the workspace."""
    assert client.get(f"/api/v1/workspaces/{owner[1].id}").status_code == 401


def test_another_workspace_looks_exactly_like_one_that_does_not_exist(
    signed_in, db: DbSession
):
    """ACC-08: a workspace the user is not a member of gives the same answer
    as a made-up id, so ids cannot be probed to learn what exists.
    """
    other = Workspace(name="Rival", slug="rival")
    db.add(other)
    db.flush()

    theirs = signed_in.get(f"/api/v1/workspaces/{other.id}")
    made_up = signed_in.get(f"/api/v1/workspaces/{uuid.uuid4()}")

    assert theirs.status_code == made_up.status_code == 404
    assert {**theirs.json()["error"], "reference": ""} == {
        **made_up.json()["error"],
        "reference": "",
    }


def test_roles_are_ordered(db: DbSession, owner):
    """Owner includes editor includes viewer; a viewer cannot do an editor's
    work.
    """
    user, workspace = owner
    access = identity.workspace_access(db, user, workspace.id)
    viewer = identity.WorkspaceAccess(
        workspace=workspace, role=Role.VIEWER, user_id=user.id
    )

    assert require_role(Role.EDITOR)(access) is access
    assert require_role(Role.VIEWER)(viewer) is viewer
    with pytest.raises(ApiError) as refused:
        require_role(Role.EDITOR)(viewer)
    assert refused.value.status == 403


def test_health_reports_which_dependency_is_down(client):
    """Healthy: 200. Redis unreachable: 503, naming it, so a monitor and a
    person can both tell what is wrong. It also says what is running, so an
    upgrade can be confirmed, and nothing more: it needs no sign-in.
    """
    client.app.state.session_factory = lambda: _FakeDb()
    running = {"version": VERSION, "migration": "0021", "deployment": "development"}
    assert VERSION and VERSION != "unknown"
    assert client.get("/api/v1/health").json() == {
        "status": "ok",
        "database": True,
        "redis": True,
        **running,
    }

    def ping():
        raise ConnectionError("refused")

    client.app.state.redis_ping = ping
    response = client.get("/api/v1/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "database": True,
        "redis": False,
        **running,
    }


def test_health_says_which_migration_the_real_database_is_at(client, session_factory):
    """Read from the database the migrations made: the newest one."""
    client.app.state.session_factory = session_factory
    migration = client.get("/api/v1/health").json()["migration"]

    assert (
        migration
        == ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    )


class _FakeDb:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement):
        return _Row()

    def begin_nested(self):
        return self


class _Row:
    def scalar(self):
        return "0021"


def test_every_error_has_the_same_shape_and_a_reference(client):
    """Code, message and a reference that also comes back as a header, for an
    unknown route as much as for a refused request.
    """
    response = client.get("/api/v1/nothing-here")

    body = response.json()["error"]
    assert response.status_code == 404
    assert body["code"] == "not_found"
    assert body["reference"].startswith("req_")
    assert response.headers["x-request-id"] == body["reference"]


def test_an_unexpected_failure_does_not_leak_what_went_wrong(client, signed_in):
    """Exception text can hold internals. The caller gets a fixed message and
    a reference to quote; the detail goes to the log.
    """

    def explode(*args, **kwargs):
        raise RuntimeError("password=hunter2 at /srv/app/secret.py")

    client.app.dependency_overrides.clear()
    client.app.state.session_factory = explode
    quiet = type(client)(
        client.app, raise_server_exceptions=False, base_url="https://testserver"
    )

    quiet.cookies.set("tf_session", "x" * 43)

    response = quiet.get("/api/v1/me")

    assert response.status_code == 500
    assert response.json()["error"]["message"] == "Something went wrong on our side."
    assert "hunter2" not in response.text


# --- the admin command ---------------------------------------------------------


def test_create_owner_makes_a_user_who_owns_a_new_workspace(db: DbSession):
    """The only way an account comes to exist before invitations."""
    user, workspace = admin.create_owner(
        db, " Grace@Example.com ", PASSWORD, "Hopper Labs", "Grace"
    )

    membership = db.scalar(select(Membership))
    assert user.email == "grace@example.com"
    assert workspace.slug == "hopper-labs"
    assert (membership.user_id, membership.workspace_id) == (user.id, workspace.id)
    assert membership.role is Role.OWNER
    assert identity.authenticate(db, "grace@example.com", PASSWORD) is user


def test_create_owner_refuses_a_short_password_and_a_taken_email(db: DbSession, owner):
    """A password under 12 characters, and a second account for one email."""
    with pytest.raises(identity.PasswordRejected, match="at least 12"):
        admin.create_owner(db, "new@example.com", "short", "New")
    with pytest.raises(admin.AdminError, match="already exists"):
        admin.create_owner(db, "ADA@example.com", PASSWORD, "Again")
    assert db.scalar(select(User).where(User.email == "new@example.com")) is None


def test_two_workspaces_with_one_name_get_different_slugs(db: DbSession, owner):
    """The slug is unique; the name need not be."""
    _, second = admin.create_owner(db, "b@example.com", PASSWORD, "Acme")

    assert second.slug == "acme-2"


# --- settings --------------------------------------------------------------------


def test_missing_settings_are_named_at_start_up():
    """Better one clear message when the API starts than a failure on the
    first request.
    """
    with pytest.raises(SettingsError, match="DATABASE_URL, REDIS_URL, APP_ORIGIN"):
        Settings.from_env({})


@pytest.mark.parametrize(
    ("origin", "accepted"),
    [
        ("https://app.example.com", "https://app.example.com"),
        ("https://app.example.com/", "https://app.example.com"),
        ("http://localhost:3000", "http://localhost:3000"),
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
    ],
)
def test_usable_origins_are_accepted(origin: str, accepted: str):
    """https anywhere; http only on this machine."""
    assert check_origin(origin) == accepted


@pytest.mark.parametrize(
    "origin",
    ["http://app.example.com", "app.example.com", "https://app.example.com/path", ""],
)
def test_an_origin_that_would_expose_the_session_cookie_is_refused(origin: str):
    """Plain http on a real host would send the session cookie unencrypted,
    so the API refuses to start with it.
    """
    with pytest.raises(SettingsError):
        check_origin(origin)
