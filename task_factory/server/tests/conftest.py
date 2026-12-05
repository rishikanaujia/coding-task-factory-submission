"""Fixtures for the API's tests: an application built on the test database.

The database fixtures themselves are in `task_factory.dal.testing`. Each test
runs inside a transaction that is rolled back.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Membership, Role, User, Workspace
from task_factory.dal.testing import db, engine, session_factory  # noqa: F401
from task_factory.server import admin, identity
from task_factory.server.app import create_app
from task_factory.server.deps import get_db
from task_factory.server.jobs import MemoryQueue
from task_factory.server.ratelimit import MemoryLimiter
from task_factory.server.settings import Settings
from task_factory.utils.crypto import Keyring, generate_key

ORIGIN = "http://localhost:3000"
PASSWORD = "correct horse battery"


# A key made for this test run. It encrypts nothing but the made-up secrets
# the tests save.
KEYRING = Keyring.from_text(f"1:{generate_key()}")


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="unused-in-tests",
        redis_url="unused-in-tests",
        app_origin=ORIGIN,
        keyring=KEYRING,
        # The server has models of its own, as one set up from `.env` does.
        server_author_model="server-author-model",
        server_designer_model="server-designer-model",
    )


@pytest.fixture
def limiter(settings: Settings) -> MemoryLimiter:
    return MemoryLimiter(
        settings.sign_in_max_failures, int(settings.sign_in_window.total_seconds())
    )


# Host names the tests use, and what they "resolve" to. No test touches DNS.
HOSTS = {
    "github.com": ["140.82.112.3"],
    "api.example.com": ["93.184.215.20"],
    "models.example.com": ["93.184.215.21"],
    "gitlab.com": ["172.65.251.78"],
    "git.example.com": ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"],
    "internal.example.com": ["10.0.0.5"],
    "mixed.example.com": ["93.184.215.14", "127.0.0.1"],
    "metadata.example.com": ["169.254.169.254"],
}


def fake_resolver(host: str) -> list[str]:
    return HOSTS.get(host, [])


@pytest.fixture
def jobs() -> MemoryQueue:
    """Records the jobs the API queues, instead of sending them anywhere."""
    return MemoryQueue()


@pytest.fixture
def client(
    db: DbSession, settings: Settings, limiter: MemoryLimiter, jobs: MemoryQueue
) -> Iterator[TestClient]:
    """An API client that sends the application's own origin, as a browser
    on the application's pages would.
    """
    app = create_app(
        settings,
        None,  # type: ignore[arg-type]
        limiter,
        lambda: True,
        jobs,
        resolve_host=fake_resolver,
    )

    def _db() -> Iterator[DbSession]:
        yield db
        db.commit()

    app.dependency_overrides[get_db] = _db
    with TestClient(
        app, base_url="https://testserver", headers={"Origin": ORIGIN}
    ) as test_client:
        yield test_client


@pytest.fixture
def owner(db: DbSession) -> tuple[User, Workspace]:
    """A user who owns one workspace."""
    return admin.create_owner(db, "ada@example.com", PASSWORD, "Acme", "Ada")


@pytest.fixture
def signed_in(client: TestClient, owner: tuple[User, Workspace]) -> TestClient:
    response = client.post(
        "/api/v1/auth/sign-in",
        json={"email": "ada@example.com", "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return client


def add_member(db: DbSession, workspace: Workspace, email: str, role: Role) -> User:
    """Another user in the same workspace, with the given role."""
    user = User(email=email, name="", password_hash=identity.hash_password(PASSWORD))
    db.add(user)
    db.flush()
    db.add(Membership(user_id=user.id, workspace_id=workspace.id, role=role))
    db.flush()
    return user


def sign_in_as(client: TestClient, email: str) -> TestClient:
    response = client.post(
        "/api/v1/auth/sign-in", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return client
