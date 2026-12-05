"""Tests for source credentials and for choosing one for a repository.

The secret used here is made up. What matters in most of these tests is where
it does not appear.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import Repository, Role, SourceCredential
from task_factory.server import admin
from task_factory.server.settings import Settings, SettingsError
from task_factory.server.tests.conftest import (
    KEYRING,
    PASSWORD,
    add_member,
    sign_in_as,
)
from task_factory.utils.crypto import Keyring, credential_context, generate_key

SECRET = "tkn-value-used-only-in-tests"
ADDRESS = "https://github.com/acme/private-shop"


def _base(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/source-credentials"


def _repositories(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}/repositories"


def _save(client, owner, **changes):
    body = {"name": "Acme read-only", "host": "github.com", "secret": SECRET}
    return client.post(_base(owner), json={**body, **changes})


def _stored(db: DbSession) -> SourceCredential:
    db.expire_all()
    return db.scalars(select(SourceCredential)).one()


def _read(credential: SourceCredential, keyring: Keyring = KEYRING) -> str:
    """Decrypt as a worker would. Only tests and workers do this."""
    return keyring.decrypt(
        bytes(credential.secret),
        credential.key_version,
        credential_context(credential.workspace_id, credential.id),
    )


# --- saving --------------------------------------------------------------------


def test_an_owner_saves_a_credential_and_it_is_stored_encrypted(
    signed_in, owner, db: DbSession
):
    """201; the row holds no readable secret; a worker's keys recover it."""
    response = _save(signed_in, owner, username=" ada ")

    body = response.json()
    stored = _stored(db)
    assert response.status_code == 201, response.text
    assert (body["name"], body["host"], body["username"]) == (
        "Acme read-only",
        "github.com",
        "ada",
    )
    assert body["repository_count"] == 0 and body["last_used_at"] is None
    assert SECRET.encode() not in bytes(stored.secret)
    assert stored.key_version == 1
    assert stored.created_by == owner[0].id
    assert _read(stored) == SECRET


def test_no_response_ever_contains_the_secret(signed_in, owner):
    """STG-11: saving, listing, changing, and a repository that uses it."""
    saved = _save(signed_in, owner)
    credential_id = saved.json()["id"]
    changed = signed_in.patch(
        f"{_base(owner)}/{credential_id}", json={"secret": SECRET + "-2"}
    )
    listed = signed_in.get(_base(owner))
    repository = signed_in.post(
        _repositories(owner), json={"address": ADDRESS, "credential_id": credential_id}
    )
    repositories = signed_in.get(_repositories(owner))

    for response in (saved, changed, listed, repository, repositories):
        assert response.status_code < 300, response.text
        assert SECRET not in response.text
    assert "secret" not in saved.json()
    assert set(saved.json()) == {
        "id",
        "name",
        "host",
        "username",
        "created_at",
        "secret_changed_at",
        "last_used_at",
        "repository_count",
    }


def test_saving_does_not_write_the_secret_to_the_log(signed_in, owner, caplog):
    """Nothing on the way from the request to the database logs the body."""
    with caplog.at_level("DEBUG"):
        _save(signed_in, owner)
        signed_in.post(_base(owner), json={"name": "", "host": "x", "secret": SECRET})

    assert SECRET not in caplog.text


def test_a_rejected_secret_is_not_repeated_in_the_error(signed_in, owner):
    """A validation error describes what was wrong without echoing a secret
    back, since error responses are the kind of thing that gets pasted.
    """
    response = _save(signed_in, owner, secret=SECRET + "\nsecond line")

    assert response.status_code == 422
    assert SECRET not in response.text


def test_without_an_encryption_key_nothing_is_saved(
    signed_in, owner, settings, db: DbSession
):
    """Fail closed: a server with no key refuses, and stores nothing. The list
    says so beforehand, so the screen can explain.
    """
    signed_in.app.state.settings = replace(settings, keyring=Keyring())

    response = _save(signed_in, owner)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "encryption_not_configured"
    assert db.scalars(select(SourceCredential)).all() == []
    assert signed_in.get(_base(owner)).json() == {"credentials": [], "can_save": False}


@pytest.mark.parametrize(
    "host, reason",
    [
        ("https://github.com", "host name only"),
        ("github.com/acme", "host name only"),
        ("ada@github.com", "host name only"),
        ("internal.example.com", "not on the public internet"),
        ("nowhere.example.com", "could not be found"),
    ],
)
def test_the_host_must_be_a_bare_public_host_name(signed_in, owner, host, reason):
    """Held to the same rules as a repository's address."""
    response = _save(signed_in, owner, host=host)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_host"
    assert reason in response.json()["error"]["message"]


def test_the_host_is_stored_lower_case(signed_in, owner):
    """So that it can be compared with an address's host exactly."""
    assert _save(signed_in, owner, host=" GitHub.com ").json()["host"] == "github.com"


def test_two_credentials_cannot_share_a_name(signed_in, owner):
    """They are chosen by name."""
    _save(signed_in, owner)

    again = _save(signed_in, owner, host="gitlab.com")

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "name_taken"


# --- who may do what -----------------------------------------------------------


def test_credentials_need_a_session(client, owner):
    """Every route answers 401 without one."""
    some_id = uuid.uuid4()

    assert client.get(_base(owner)).status_code == 401
    assert _save(client, owner).status_code == 401
    assert client.patch(f"{_base(owner)}/{some_id}", json={}).status_code == 401
    assert client.delete(f"{_base(owner)}/{some_id}").status_code == 401


def test_an_editor_can_see_credentials_but_only_an_owner_can_change_them(
    signed_in, owner, client, db: DbSession
):
    """Credentials are settings, and settings are the owner's. An editor sees
    names and hosts in order to choose one.
    """
    credential_id = _save(signed_in, owner).json()["id"]
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")

    listed = client.get(_base(owner))
    assert listed.status_code == 200
    assert [c["name"] for c in listed.json()["credentials"]] == ["Acme read-only"]
    assert _save(client, owner, name="Mine").status_code == 403
    assert (
        client.patch(f"{_base(owner)}/{credential_id}", json={"name": "x"}).status_code
        == 403
    )
    assert client.delete(f"{_base(owner)}/{credential_id}").status_code == 403
    assert _stored(db).name == "Acme read-only"


def test_a_viewer_cannot_list_credentials(signed_in, owner, client, db: DbSession):
    """A viewer chooses nothing, so has no need of the list."""
    _save(signed_in, owner)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert client.get(_base(owner)).status_code == 403


def test_another_workspaces_credentials_do_not_exist(
    signed_in, owner, client, db: DbSession
):
    """The same 404 as a workspace or a credential that is not there, and the
    credential is untouched.
    """
    credential_id = _save(signed_in, owner).json()["id"]
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    assert client.get(_base(owner)).status_code == 404
    assert _save(client, owner).status_code == 404
    # Bob's own workspace, Ada's credential.
    mine = f"/api/v1/workspaces/{other[1].id}/source-credentials/{credential_id}"
    assert client.patch(mine, json={"name": "taken"}).status_code == 404
    assert client.delete(mine).status_code == 404
    assert _stored(db).name == "Acme read-only"


# --- changing and deleting -----------------------------------------------------


def test_a_credential_can_be_renamed_and_its_user_name_cleared(
    signed_in, owner, db: DbSession
):
    """Neither touches the stored secret."""
    credential_id = _save(signed_in, owner, username="ada").json()["id"]
    before = bytes(_stored(db).secret)

    response = signed_in.patch(
        f"{_base(owner)}/{credential_id}", json={"name": " Renamed ", "username": ""}
    )

    assert response.status_code == 200
    assert (response.json()["name"], response.json()["username"]) == ("Renamed", "")
    assert bytes(_stored(db).secret) == before


def test_replacing_the_secret_stores_the_new_one_and_records_when(
    signed_in, owner, db: DbSession
):
    """The only thing that can be done with a saved secret, apart from
    removing it.
    """
    credential_id = _save(signed_in, owner).json()["id"]
    first = _stored(db)
    changed_at, blob = first.secret_changed_at, bytes(first.secret)

    response = signed_in.patch(
        f"{_base(owner)}/{credential_id}", json={"secret": "another-made-up-value"}
    )

    stored = _stored(db)
    assert response.status_code == 200
    assert bytes(stored.secret) != blob
    assert _read(stored) == "another-made-up-value"
    assert stored.secret_changed_at > changed_at


def test_a_credential_in_use_cannot_be_deleted_until_it_is_let_go(
    signed_in, owner, db: DbSession
):
    """The refusal names the repository. Once nothing uses it, it goes."""
    credential_id = _save(signed_in, owner).json()["id"]
    repository = signed_in.post(
        _repositories(owner), json={"address": ADDRESS, "credential_id": credential_id}
    ).json()

    refused = signed_in.delete(f"{_base(owner)}/{credential_id}")
    listed = signed_in.get(_base(owner)).json()["credentials"]
    signed_in.patch(
        f"{_repositories(owner)}/{repository['id']}", json={"credential_id": None}
    )
    deleted = signed_in.delete(f"{_base(owner)}/{credential_id}")

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "credential_in_use"
    assert "private-shop" in refused.json()["error"]["message"]
    assert listed[0]["repository_count"] == 1
    assert deleted.status_code == 204
    assert db.scalars(select(SourceCredential)).all() == []


# --- choosing one for a repository ---------------------------------------------


def test_a_repository_is_added_with_a_credential_and_shows_its_name(
    signed_in, owner, db: DbSession
):
    """The repository records which credential; the response and the list name
    it and nothing more.
    """
    credential_id = _save(signed_in, owner).json()["id"]

    response = signed_in.post(
        _repositories(owner), json={"address": ADDRESS, "credential_id": credential_id}
    )

    expected = {"id": credential_id, "name": "Acme read-only"}
    assert response.status_code == 201, response.text
    assert response.json()["credential"] == expected
    listed = signed_in.get(_repositories(owner)).json()["repositories"]
    assert listed[0]["credential"] == expected
    assert str(db.scalars(select(Repository)).one().credential_id) == credential_id


def test_a_repository_without_a_credential_says_so(signed_in, owner):
    """A public repository: the field is there and empty."""
    response = signed_in.post(_repositories(owner), json={"address": ADDRESS})

    assert response.json()["credential"] is None


def test_a_credential_for_another_host_cannot_be_chosen(
    signed_in, owner, db: DbSession
):
    """A token is only ever sent to the host it was saved for. Refused when
    adding and when changing, and nothing is stored.
    """
    gitlab = _save(signed_in, owner, host="gitlab.com").json()["id"]
    plain = signed_in.post(_repositories(owner), json={"address": ADDRESS}).json()

    adding = signed_in.post(
        _repositories(owner),
        json={"address": ADDRESS, "name": "second", "credential_id": gitlab},
    )
    changing = signed_in.patch(
        f"{_repositories(owner)}/{plain['id']}", json={"credential_id": gitlab}
    )

    for response in (adding, changing):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "credential_host_mismatch"
        assert "is for gitlab.com" in response.json()["error"]["message"]
    db.expire_all()
    assert [r.credential_id for r in db.scalars(select(Repository))] == [None]


def test_another_workspaces_credential_cannot_be_chosen(
    signed_in, owner, client, db: DbSession
):
    """It answers like a credential that does not exist."""
    credential_id = _save(signed_in, owner).json()["id"]
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")

    response = client.post(
        f"/api/v1/workspaces/{other[1].id}/repositories",
        json={"address": ADDRESS, "credential_id": credential_id},
    )
    unknown = client.post(
        f"/api/v1/workspaces/{other[1].id}/repositories",
        json={"address": ADDRESS, "credential_id": str(uuid.uuid4())},
    )

    assert response.status_code == unknown.status_code == 422
    assert response.json()["error"] | {"reference": ""} == unknown.json()["error"] | {
        "reference": ""
    }
    assert db.scalars(select(Repository)).all() == []


def test_an_editor_chooses_and_removes_a_repositorys_credential(
    signed_in, owner, client, db: DbSession
):
    """Editors use credentials; they do not manage them. Changing it does not
    start a check.
    """
    credential_id = _save(signed_in, owner).json()["id"]
    repository = signed_in.post(_repositories(owner), json={"address": ADDRESS}).json()
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")
    url = f"{_repositories(owner)}/{repository['id']}"

    chosen = client.patch(url, json={"credential_id": credential_id})
    renamed = client.patch(url, json={"name": "shop"})
    removed = client.patch(url, json={"credential_id": None})

    assert chosen.json()["credential"]["name"] == "Acme read-only"
    # A change that does not mention the credential leaves it alone.
    assert renamed.json()["credential"]["name"] == "Acme read-only"
    assert removed.json()["credential"] is None


def test_a_viewer_sees_which_credential_a_repository_uses(
    signed_in, owner, client, db: DbSession
):
    """By name, on the repository; without access to the credentials list."""
    credential_id = _save(signed_in, owner).json()["id"]
    repository = signed_in.post(
        _repositories(owner), json={"address": ADDRESS, "credential_id": credential_id}
    ).json()
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    seen = client.get(f"{_repositories(owner)}/{repository['id']}")

    assert seen.json()["credential"] == {"id": credential_id, "name": "Acme read-only"}


# --- the API encrypts and never decrypts ---------------------------------------


def test_nothing_in_the_api_decrypts_a_secret():
    """Decryption happens in a worker at the moment of cloning, and at the
    administrator's command line when keys are changed. No module that serves
    requests may call it, so no route can ever be made to return a secret.
    """
    server = Path(admin.__file__).parent
    offenders = [
        str(path.relative_to(server))
        for path in sorted(server.rglob("*.py"))
        if "tests" not in path.parts
        and path.name != "admin.py"
        and "decrypt(" in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


# --- changing the key ----------------------------------------------------------


def test_reencrypting_moves_every_credential_to_the_newest_key(
    signed_in, owner, db: DbSession
):
    """After it, the old key is no longer needed to read anything."""
    _save(signed_in, owner)
    new_key = generate_key()
    both = Keyring({**KEYRING.keys, **Keyring.from_text(f"2:{new_key}").keys})

    moved, current = admin.reencrypt_credentials(db, both)
    again = admin.reencrypt_credentials(db, both)

    stored = _stored(db)
    assert (moved, current) == (1, 0)
    assert again == (0, 1)
    assert stored.key_version == 2
    assert _read(stored, Keyring.from_text(f"2:{new_key}")) == SECRET


def test_reencrypting_changes_nothing_if_any_credential_cannot_be_read(
    signed_in, owner, db: DbSession
):
    """Mirrors running it with the old key already removed. Stopping half way
    would leave some credentials readable only by a key about to be retired.
    """
    _save(signed_in, owner)
    before = bytes(_stored(db).secret)
    only_new = Keyring.from_text(f"2:{generate_key()}")

    with pytest.raises(admin.AdminError, match="nothing was changed"):
        admin.reencrypt_credentials(db, only_new)

    stored = _stored(db)
    assert (bytes(stored.secret), stored.key_version) == (before, 1)


def test_generate_key_prints_a_key_the_server_accepts(capsys, monkeypatch, tmp_path):
    """The line can be put in ENCRYPTION_KEYS as it is."""
    monkeypatch.chdir(tmp_path)

    code = admin.main(["generate-key", "--version", "3"])

    line = capsys.readouterr().out.strip()
    assert code == 0
    assert line.startswith("3:")
    assert Keyring.from_text(line).newest == 3


def test_the_api_reads_its_keys_at_start_up_and_refuses_a_malformed_one():
    """A key the server cannot use stops it then, not at the first save."""
    base = {"DATABASE_URL": "x", "REDIS_URL": "y", "APP_ORIGIN": "http://localhost"}

    assert Settings.from_env(base).keyring.configured is False
    assert Settings.from_env(
        {**base, "ENCRYPTION_KEYS": f"1:{generate_key()}"}
    ).keyring.configured
    with pytest.raises(SettingsError, match="ENCRYPTION_KEYS"):
        Settings.from_env({**base, "ENCRYPTION_KEYS": "1:tooshort"})
