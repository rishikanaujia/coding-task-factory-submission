"""Tests for a workspace's saved models and for choosing them for a run.

The key used here is made up. Much of this is about where it does not appear,
and about where an endpoint may not point.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import (
    CheckStatus,
    Environment,
    ModelCredential,
    ModelTest,
    Role,
    Run,
    RunStatus,
)
from task_factory.server import admin
from task_factory.server.tests.conftest import (
    KEYRING,
    PASSWORD,
    add_member,
    sign_in_as,
)
from task_factory.utils.crypto import (
    DecryptionFailed,
    Keyring,
    credential_context,
    generate_key,
    model_context,
)

KEY = "sk-made-up-key-used-only-in-tests"
ENDPOINT = "https://api.example.com/v1"


def _ws(owner) -> str:
    return f"/api/v1/workspaces/{owner[1].id}"


def _save(client, owner, **changes):
    body = {"name": "Main model", "endpoint": ENDPOINT, "model": "model-a", "key": KEY}
    return client.post(f"{_ws(owner)}/models", json={**body, **changes})


def _id(client, owner, **changes) -> str:
    response = _save(client, owner, **changes)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _stored(db: DbSession, model_id: str) -> ModelCredential:
    db.expire_all()
    return db.get(ModelCredential, uuid.UUID(model_id))


def _read(model: ModelCredential, keyring: Keyring = KEYRING) -> str:
    """Decrypt as a worker would. Only tests and workers do this."""
    return keyring.decrypt(
        bytes(model.secret),
        model.key_version,
        model_context(model.workspace_id, model.id),
    )


def _ready_repository(client, owner, db: DbSession) -> str:
    added = client.post(
        f"{_ws(owner)}/repositories",
        json={"address": "https://github.com/pallets/itsdangerous"},
    ).json()
    check = db.scalars(select(Environment)).first()
    check.status = CheckStatus.READY
    db.flush()
    return added["id"]


def _start(client, owner, repository_id: str, **body):
    return client.post(
        f"{_ws(owner)}/runs", json={"repository_id": repository_id, **body}
    )


# --- saving ------------------------------------------------------------------------


def test_an_owner_saves_a_model_and_its_key_is_stored_encrypted(signed_in, owner, db):
    """201; the row holds no readable key; a worker's keys recover it."""
    response = _save(signed_in, owner, name="  Main model ", model=" model-a ")

    body = response.json()
    stored = _stored(db, body["id"])
    assert response.status_code == 201, response.text
    assert (body["name"], body["endpoint"], body["model"]) == (
        "Main model",
        ENDPOINT,
        "model-a",
    )
    assert (body["test_status"], body["tested_at"]) == ("untested", None)
    assert (body["default_for_author"], body["default_for_designer"]) == (False, False)
    assert KEY.encode() not in bytes(stored.secret)
    assert stored.created_by == owner[0].id
    assert _read(stored) == KEY


def test_no_response_ever_contains_the_key(signed_in, owner, db):
    """Saving, listing, changing, testing, choosing defaults, and a run that
    uses the model. The response has no field for it.
    """
    saved = _save(signed_in, owner)
    model_id = saved.json()["id"]
    base = _ws(owner)
    changed = signed_in.patch(f"{base}/models/{model_id}", json={"key": KEY + "-2"})
    tested = signed_in.post(f"{base}/models/{model_id}/test")
    defaults = signed_in.put(
        f"{base}/models/defaults",
        json={"author_model_id": model_id, "designer_model_id": model_id},
    )
    listed = signed_in.get(f"{base}/models")
    run = _start(signed_in, owner, _ready_repository(signed_in, owner, db))

    for response in (saved, changed, tested, defaults, listed, run):
        assert response.status_code < 300, response.text
        assert KEY not in response.text
    assert set(saved.json()) == {
        "id",
        "name",
        "model",
        "default_for_author",
        "default_for_designer",
        "priced",
        "price_input",
        "price_output",
        "endpoint",
        "key_changed_at",
        "test_status",
        "test_message",
        "test_seconds",
        "tested_at",
    }


def test_saving_does_not_write_the_key_to_the_log(signed_in, owner, caplog):
    """Nothing on the way from the request to the database logs the body,
    accepted or refused.
    """
    with caplog.at_level("DEBUG"):
        _save(signed_in, owner)
        _save(signed_in, owner, name="Other", endpoint="http://nope")

    assert KEY not in caplog.text


def test_a_rejected_key_is_not_repeated_in_the_error(signed_in, owner):
    """An error is the kind of thing that gets pasted somewhere."""
    response = _save(signed_in, owner, key=KEY + "\nsecond line")

    assert response.status_code == 422
    assert KEY not in response.text


def test_without_an_encryption_key_nothing_is_saved(signed_in, owner, settings, db):
    """Fail closed: a server with no key refuses and stores nothing. The
    list says so beforehand.
    """
    signed_in.app.state.settings = replace(settings, keyring=Keyring())

    response = _save(signed_in, owner)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "encryption_not_configured"
    assert db.scalars(select(ModelCredential)).all() == []
    assert signed_in.get(f"{_ws(owner)}/models").json()["can_save"] is False


def test_a_model_key_and_a_repository_token_cannot_be_read_as_each_other(
    signed_in, owner, db
):
    """Each kind of secret is tied to its own kind of record."""
    stored = _stored(db, _id(signed_in, owner))

    with pytest.raises(DecryptionFailed):
        KEYRING.decrypt(
            bytes(stored.secret),
            stored.key_version,
            credential_context(stored.workspace_id, stored.id),
        )


def test_two_models_cannot_share_a_name(signed_in, owner):
    """They are chosen by name."""
    _save(signed_in, owner)

    again = _save(signed_in, owner, model="model-b")

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "name_taken"


# --- the endpoint is untrusted input -----------------------------------------------


@pytest.mark.parametrize(
    "endpoint, reason",
    [
        ("http://api.example.com/v1", "Only https"),
        ("https://internal.example.com/v1", "not on the public internet"),
        ("https://mixed.example.com/v1", "not on the public internet"),
        ("https://metadata.example.com/latest", "not on the public internet"),
        ("https://nowhere.example.com/v1", "could not be found"),
        ("https://user:pass@api.example.com/v1", "user name or password"),
        ("https://api.example.com:8443/v1", "standard https port"),
        ("https://api.example.com/v1?key=x", "`?` or `#`"),
        ("file:///etc/passwd", "must be an address"),
    ],
)
def test_an_endpoint_that_could_reach_inside_the_network_is_refused(
    signed_in, owner, db, endpoint, reason
):
    """The worker sends requests to whatever host this names. Refused when
    saving and when changing, with the reason, and nothing is stored.
    """
    model_id = _id(signed_in, owner)

    saving = _save(signed_in, owner, name="Second", endpoint=endpoint)
    changing = signed_in.patch(
        f"{_ws(owner)}/models/{model_id}", json={"endpoint": endpoint, "key": KEY}
    )

    for response in (saving, changing):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_endpoint"
        assert reason in response.json()["error"]["message"]
    assert _stored(db, model_id).endpoint == ENDPOINT
    assert len(db.scalars(select(ModelCredential)).all()) == 1


def test_an_operator_can_allow_a_host_inside_their_network_and_a_member_cannot(
    signed_in, owner, settings
):
    """STG-02's private endpoint. Allowed only by the server's own setting;
    nothing in a request can add to it.
    """
    refused = _save(signed_in, owner, endpoint="http://ollama:11434/v1")
    sneaky = signed_in.post(
        f"{_ws(owner)}/models",
        json={
            "name": "x",
            "endpoint": "http://ollama:11434/v1",
            "model": "m",
            "key": KEY,
            "allowed_hosts": ["ollama"],
        },
    )
    signed_in.app.state.settings = replace(
        settings, model_endpoint_allowed_hosts=frozenset({"ollama"})
    )
    allowed = _save(signed_in, owner, endpoint="http://ollama:11434/v1")

    assert (refused.status_code, sneaky.status_code) == (422, 422)
    assert allowed.status_code == 201


def test_moving_a_model_to_another_endpoint_needs_its_key_again(signed_in, owner, db):
    """A saved key is only ever sent to the endpoint it was saved with.
    Changing the address alone would send it somewhere its owner may never
    have meant: so the address cannot be changed without the key.
    """
    model_id = _id(signed_in, owner)
    url = f"{_ws(owner)}/models/{model_id}"

    alone = signed_in.patch(url, json={"endpoint": "https://models.example.com/v1"})
    same = signed_in.patch(url, json={"endpoint": ENDPOINT})
    with_key = signed_in.patch(
        url, json={"endpoint": "https://models.example.com/v1", "key": "another-key"}
    )

    assert alone.status_code == 422
    assert alone.json()["error"]["code"] == "key_required"
    assert same.status_code == 200
    assert with_key.status_code == 200
    stored = _stored(db, model_id)
    assert stored.endpoint == "https://models.example.com/v1"
    assert _read(stored) == "another-key"


# --- changing, testing and deleting ------------------------------------------------


def test_a_model_can_be_renamed_without_touching_its_key_or_its_test(
    signed_in, owner, db
):
    """A new name changes nothing about what was tested."""
    model_id = _id(signed_in, owner)
    stored = _stored(db, model_id)
    stored.test_status, stored.tested_at = ModelTest.OK, datetime.now(UTC)
    db.flush()
    before = bytes(stored.secret)

    response = signed_in.patch(
        f"{_ws(owner)}/models/{model_id}", json={"name": " Renamed "}
    )

    assert response.json()["name"] == "Renamed"
    assert response.json()["test_status"] == "ok"
    assert bytes(_stored(db, model_id).secret) == before


@pytest.mark.parametrize("change", [{"key": "another-key"}, {"model": "model-b"}])
def test_changing_what_was_tested_forgets_the_test(signed_in, owner, db, change):
    """A passed test is about a key and a model name. Change either and it
    no longer says anything.
    """
    model_id = _id(signed_in, owner)
    stored = _stored(db, model_id)
    stored.test_status, stored.tested_at = ModelTest.OK, datetime.now(UTC)
    db.flush()

    response = signed_in.patch(f"{_ws(owner)}/models/{model_id}", json=change)

    assert response.status_code == 200
    assert (response.json()["test_status"], response.json()["tested_at"]) == (
        "untested",
        None,
    )


def test_testing_a_model_queues_a_job_and_shows_it_as_testing(
    signed_in, owner, jobs, db
):
    """The API contacts no model and decrypts nothing: it hands the test to a
    worker.
    """
    model_id = _id(signed_in, owner)

    response = signed_in.post(f"{_ws(owner)}/models/{model_id}/test")

    stored = _stored(db, model_id)
    assert response.status_code == 200
    assert response.json()["test_status"] == "testing"
    assert jobs.model_tests == [uuid.UUID(model_id)]
    assert stored.test_requested_at is not None


def test_the_test_job_is_sent_only_after_the_request_is_committed(
    signed_in, owner, jobs, db, monkeypatch
):
    """A worker that received the job sooner would not find it as testing."""
    model_id = _id(signed_in, owner)
    order: list[str] = []
    commit = db.commit
    monkeypatch.setattr(db, "commit", lambda: (order.append("commit"), commit())[1])
    monkeypatch.setattr(jobs, "test_model", lambda model_id: order.append("send"))

    signed_in.post(f"{_ws(owner)}/models/{model_id}/test")

    assert order.index("commit") < order.index("send")


def test_a_model_is_deleted_with_its_key(signed_in, owner, db):
    """And is gone from the list."""
    model_id = _id(signed_in, owner)

    response = signed_in.delete(f"{_ws(owner)}/models/{model_id}")

    assert response.status_code == 204
    assert db.scalars(select(ModelCredential)).all() == []
    assert signed_in.get(f"{_ws(owner)}/models").json()["models"] == []
    assert signed_in.delete(f"{_ws(owner)}/models/{model_id}").status_code == 404


@pytest.mark.parametrize(
    "status", [RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.STOPPING]
)
def test_a_model_a_run_in_progress_uses_cannot_be_deleted(signed_in, owner, db, status):
    """A run whose worker died is started again and builds its models again.
    Once the run has ended the model can go.
    """
    model_id = _id(signed_in, owner)
    run_id = _start(
        signed_in,
        owner,
        _ready_repository(signed_in, owner, db),
        designer_model_id=model_id,
    ).json()["id"]
    run = db.get(Run, uuid.UUID(run_id))
    run.status = status
    db.flush()
    url = f"{_ws(owner)}/models/{model_id}"

    refused = signed_in.delete(url)
    run.status = RunStatus.COMPLETED
    db.flush()
    allowed = signed_in.delete(url)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "model_in_use"
    assert allowed.status_code == 204


# --- defaults ----------------------------------------------------------------------


def test_a_workspace_has_one_default_for_writing_and_one_for_designing(
    signed_in, owner
):
    """Choosing another moves the default; none clears it. One model may be
    both.
    """
    first = _id(signed_in, owner, name="First")
    second = _id(signed_in, owner, name="Second")
    url = f"{_ws(owner)}/models/defaults"

    def defaults(response) -> dict[str, tuple[bool, bool]]:
        return {
            m["name"]: (m["default_for_author"], m["default_for_designer"])
            for m in response.json()["models"]
        }

    both = signed_in.put(
        url, json={"author_model_id": first, "designer_model_id": first}
    )
    split = signed_in.put(
        url, json={"author_model_id": second, "designer_model_id": first}
    )
    cleared = signed_in.put(
        url, json={"author_model_id": None, "designer_model_id": None}
    )

    assert defaults(both) == {"First": (True, True), "Second": (False, False)}
    assert defaults(split) == {"First": (False, True), "Second": (True, False)}
    assert defaults(cleared) == {"First": (False, False), "Second": (False, False)}


def test_a_default_must_be_one_of_the_workspaces_own_models(signed_in, owner, db):
    """Another workspace's model answers like one that does not exist, and
    nothing changes.
    """
    mine = _id(signed_in, owner)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = ModelCredential(
        workspace_id=other[1].id,
        name="Theirs",
        endpoint=ENDPOINT,
        model="m",
        secret=b"x",
        key_version=1,
    )
    db.add(theirs)
    db.flush()
    url = f"{_ws(owner)}/models/defaults"
    signed_in.put(url, json={"author_model_id": mine, "designer_model_id": None})

    for bad in (str(theirs.id), str(uuid.uuid4())):
        response = signed_in.put(
            url, json={"author_model_id": bad, "designer_model_id": None}
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_model"
    assert _stored(db, mine).default_for_author is True
    assert theirs.default_for_author is False


# --- a run and its models ----------------------------------------------------------


def test_a_run_uses_the_models_chosen_for_it(signed_in, owner, db):
    """RUN-01. What was chosen is what the run records."""
    writes = _id(signed_in, owner, name="Writes")
    designs = _id(signed_in, owner, name="Designs")
    repository_id = _ready_repository(signed_in, owner, db)

    response = _start(
        signed_in,
        owner,
        repository_id,
        author_model_id=writes,
        designer_model_id=designs,
    )

    settings = response.json()["settings"]
    assert response.status_code == 202, response.text
    assert (settings["author_model_id"], settings["designer_model_id"]) == (
        writes,
        designs,
    )


def test_a_run_falls_back_to_the_workspaces_default_then_to_the_servers(
    signed_in, owner, db
):
    """Nothing chosen: the default, if there is one; otherwise the server's
    own model, recorded as none.
    """
    default = _id(signed_in, owner)
    signed_in.put(
        f"{_ws(owner)}/models/defaults",
        json={"author_model_id": default, "designer_model_id": None},
    )

    settings = _start(signed_in, owner, _ready_repository(signed_in, owner, db)).json()[
        "settings"
    ]

    assert (settings["author_model_id"], settings["designer_model_id"]) == (
        default,
        None,
    )


def test_a_run_with_no_model_at_all_is_refused_before_it_is_stored(
    signed_in, owner, settings, jobs, db
):
    """The workspace has no default and the server has no model of its own:
    the run could not do anything, so it is not started.
    """
    signed_in.app.state.settings = replace(
        settings, server_author_model=None, server_designer_model=None
    )
    repository_id = _ready_repository(signed_in, owner, db)

    response = _start(signed_in, owner, repository_id)
    chosen = _id(signed_in, owner)
    half = _start(signed_in, owner, repository_id, author_model_id=chosen)
    whole = _start(
        signed_in,
        owner,
        repository_id,
        author_model_id=chosen,
        designer_model_id=chosen,
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "model_required"
    assert "writes the tasks" in response.json()["error"]["message"]
    assert "designs the tasks" in half.json()["error"]["message"]
    assert whole.status_code == 202
    assert len(jobs.runs) == 1


def test_a_run_cannot_use_another_workspaces_model(signed_in, owner, jobs, db):
    """It answers like one that does not exist, and no run is started."""
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    theirs = ModelCredential(
        workspace_id=other[1].id,
        name="Theirs",
        endpoint=ENDPOINT,
        model="m",
        secret=b"x",
        key_version=1,
    )
    db.add(theirs)
    db.flush()
    repository_id = _ready_repository(signed_in, owner, db)

    stolen = _start(signed_in, owner, repository_id, author_model_id=str(theirs.id))
    unknown = _start(
        signed_in, owner, repository_id, designer_model_id=str(uuid.uuid4())
    )

    for response in (stolen, unknown):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_model"
    assert jobs.runs == []


# --- who may do what -----------------------------------------------------------------


def test_models_need_a_session(client, owner):
    """Every route answers 401 without one."""
    base, some_id = _ws(owner), uuid.uuid4()

    assert client.get(f"{base}/models").status_code == 401
    assert _save(client, owner).status_code == 401
    assert client.patch(f"{base}/models/{some_id}", json={}).status_code == 401
    assert client.delete(f"{base}/models/{some_id}").status_code == 401
    assert client.post(f"{base}/models/{some_id}/test").status_code == 401
    assert (
        client.put(
            f"{base}/models/defaults",
            json={"author_model_id": None, "designer_model_id": None},
        ).status_code
        == 401
    )


def test_an_editor_sees_enough_to_choose_a_model_and_changes_nothing(
    signed_in, owner, client, jobs, db
):
    """Names and model names, to pick one for a run. Not where the model is,
    nor how its test went; and no way to add, change, test or delete.
    """
    model_id = _id(signed_in, owner)
    add_member(db, owner[1], "edith@example.com", Role.EDITOR)
    sign_in_as(client, "edith@example.com")
    base = _ws(owner)

    listed = client.get(f"{base}/models")

    (seen,) = listed.json()["models"]
    assert listed.status_code == 200
    assert (seen["name"], seen["model"]) == ("Main model", "model-a")
    assert seen["endpoint"] is None and seen["test_status"] is None
    assert "api.example.com" not in listed.text
    assert _save(client, owner, name="Mine").status_code == 403
    assert (
        client.patch(f"{base}/models/{model_id}", json={"name": "x"}).status_code == 403
    )
    assert client.delete(f"{base}/models/{model_id}").status_code == 403
    assert client.post(f"{base}/models/{model_id}/test").status_code == 403
    assert (
        client.put(
            f"{base}/models/defaults",
            json={"author_model_id": model_id, "designer_model_id": None},
        ).status_code
        == 403
    )
    assert jobs.model_tests == []
    assert _stored(db, model_id).name == "Main model"


def test_a_viewer_cannot_list_models(signed_in, owner, client, db):
    """A viewer starts no run, so has no model to choose."""
    _save(signed_in, owner)
    add_member(db, owner[1], "vera@example.com", Role.VIEWER)
    sign_in_as(client, "vera@example.com")

    assert client.get(f"{_ws(owner)}/models").status_code == 403


def test_another_workspaces_models_do_not_exist(signed_in, owner, client, jobs, db):
    """The same 404 as a model that is not there, and the model is untouched."""
    model_id = _id(signed_in, owner)
    other = admin.create_owner(db, "bob@example.com", PASSWORD, "Other")
    sign_in_as(client, "bob@example.com")
    mine = _ws(other)

    assert client.get(f"{_ws(owner)}/models").status_code == 404
    # Bob's own workspace, Ada's model.
    assert (
        client.patch(f"{mine}/models/{model_id}", json={"name": "x"}).status_code == 404
    )
    assert client.delete(f"{mine}/models/{model_id}").status_code == 404
    assert client.post(f"{mine}/models/{model_id}/test").status_code == 404
    assert client.get(f"{mine}/models").json()["models"] == []
    assert jobs.model_tests == []
    assert _stored(db, model_id).name == "Main model"


# --- the list, and changing the encryption key --------------------------------------


def test_the_list_says_what_the_server_offers_by_name_only(signed_in, owner, settings):
    """The names of the server's own models, so the form can offer them. The
    API is never given their endpoints or keys.
    """
    body = signed_in.get(f"{_ws(owner)}/models").json()

    assert body["server_author_model"] == "server-author-model"
    assert body["server_designer_model"] == "server-designer-model"
    assert body["can_save"] is True
    assert not hasattr(settings, "server_author_endpoint")


def test_reencrypting_moves_model_keys_as_well_as_repository_tokens(
    signed_in, owner, db
):
    """After it, the old key is not needed for either kind of secret."""
    model_id = _id(signed_in, owner)
    signed_in.post(
        f"{_ws(owner)}/source-credentials",
        json={"name": "Token", "host": "github.com", "secret": "a-made-up-token"},
    )
    new_key = generate_key()
    both = Keyring({**KEYRING.keys, **Keyring.from_text(f"2:{new_key}").keys})

    moved, current = admin.reencrypt_credentials(db, both)

    stored = _stored(db, model_id)
    assert (moved, current) == (2, 0)
    assert stored.key_version == 2
    assert _read(stored, Keyring.from_text(f"2:{new_key}")) == KEY
