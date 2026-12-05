"""Models a workspace has saved (docs/PLATFORM_SLICES.md, P6c).

A model is saved by an owner and chosen for a run by an editor. This module
encrypts a key and stores it. It never decrypts one, never contacts a model,
and has no response field that could carry a key: a worker decrypts when a
run or a test starts, and a test is a job handed to a worker. A test holds
this module to that, with the rest of the API.

The endpoint a member types is untrusted input: it decides where the worker
sends requests. It goes through `utils/model_endpoint.py` here and again in
the worker every time the model is used.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DbSession

from task_factory.dal.models import ModelCredential, ModelTest, Role, Run, RunStatus
from task_factory.server.auditing import log
from task_factory.server.deps import (
    AppSettings,
    Db,
    EditorAccess,
    HostResolver,
    Jobs,
    OwnerAccess,
)
from task_factory.server.errors import ApiError, not_found
from task_factory.server.schemas import (
    ErrorOut,
    ModelCreate,
    ModelDefaults,
    ModelList,
    ModelOut,
    ModelUpdate,
)
from task_factory.server.settings import Settings
from task_factory.utils.crypto import Keyring, model_context
from task_factory.utils.model_endpoint import EndpointRefused, check_endpoint
from task_factory.utils.pricing import PriceInvalid, price_of

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["models"])

_ERRORS = {code: {"model": ErrorOut} for code in (401, 403, 404, 409, 422, 503)}

# A run in one of these states may still need its models: a run whose worker
# died is started again and builds them again.
_IN_PROGRESS = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.STOPPING)


def _out(model: ModelCredential, owner: bool) -> ModelOut:
    return ModelOut(
        id=model.id,
        name=model.name,
        model=model.model,
        default_for_author=model.default_for_author,
        default_for_designer=model.default_for_designer,
        priced=None not in (model.price_input, model.price_output),
        # The rest is for whoever manages the models.
        price_input=model.price_input if owner else None,
        price_output=model.price_output if owner else None,
        endpoint=model.endpoint if owner else None,
        key_changed_at=model.secret_changed_at if owner else None,
        test_status=model.test_status.value if owner else None,
        test_message=model.test_message if owner else None,
        test_seconds=model.test_seconds if owner else None,
        tested_at=model.tested_at if owner else None,
    )


def _model(db: DbSession, workspace_id: uuid.UUID, model_id: uuid.UUID):
    """The model, if it is in this workspace; otherwise the 404."""
    model = db.scalar(
        select(ModelCredential).where(
            ModelCredential.id == model_id,
            ModelCredential.workspace_id == workspace_id,
        )
    )
    if model is None:
        raise not_found()
    return model


def _need_key(keyring: Keyring) -> None:
    """Fail closed: without a key a secret is refused, never stored as it is."""
    if not keyring.configured:
        raise ApiError(
            503,
            "encryption_not_configured",
            "Models cannot be saved because this server has no encryption key. "
            "Set ENCRYPTION_KEYS and restart it.",
        )


def _endpoint(text: str, resolve, settings: Settings) -> str:
    try:
        return check_endpoint(text, resolve, settings.model_endpoint_allowed_hosts)
    except EndpointRefused as exc:
        raise ApiError(422, "invalid_endpoint", str(exc)) from exc


def _set_price(model: ModelCredential, input_price, output_price) -> None:
    """Give the model a price, or none. Half a price is refused."""
    try:
        price = price_of(input_price, output_price)
    except PriceInvalid as exc:
        raise ApiError(422, "invalid_price", str(exc)) from None
    model.price_input = price.input if price else None
    model.price_output = price.output if price else None


def _name_taken(exc: IntegrityError) -> ApiError:
    error = ApiError(
        409, "name_taken", "This workspace already has a model with that name."
    )
    error.__cause__ = exc
    return error


def _untested(model: ModelCredential) -> None:
    """Forget the last test: what it tested is no longer what is saved."""
    model.test_status = ModelTest.UNTESTED
    model.test_message = None
    model.test_seconds = None
    model.tested_at = None
    model.test_requested_at = None


@router.get("/models", response_model=ModelList, responses=_ERRORS)
def list_models(access: EditorAccess, db: Db, settings: AppSettings) -> ModelList:
    """The saved models, for choosing one. Editors and owners; an owner also
    sees each model's endpoint and its last test.
    """
    models = db.scalars(
        select(ModelCredential)
        .where(ModelCredential.workspace_id == access.workspace.id)
        .order_by(ModelCredential.name)
    )
    owner = access.role is Role.OWNER
    return ModelList(
        models=[_out(model, owner) for model in models],
        server_author_model=settings.server_author_model,
        server_designer_model=settings.server_designer_model,
        server_author_priced=settings.server_priced[0],
        server_designer_priced=settings.server_priced[1],
        currency=settings.currency,
        can_save=settings.keyring.configured,
    )


@router.post("/models", response_model=ModelOut, status_code=201, responses=_ERRORS)
def add_model(
    body: ModelCreate,
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    resolve: HostResolver,
) -> ModelOut:
    _need_key(settings.keyring)
    endpoint = _endpoint(body.endpoint, resolve, settings)
    # The id is chosen here, before the row exists, because the ciphertext
    # is tied to it.
    model_id = uuid.uuid4()
    blob, version = settings.keyring.encrypt(
        body.key, model_context(access.workspace.id, model_id)
    )
    model = ModelCredential(
        id=model_id,
        workspace_id=access.workspace.id,
        name=body.name.strip(),
        endpoint=endpoint,
        model=body.model.strip(),
        secret=blob,
        key_version=version,
        created_by=access.user_id,
    )
    _set_price(model, body.price_input, body.price_output)
    db.add(model)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    db.refresh(model)
    # Its name and whether it has a price. Never its key or its endpoint.
    log(
        db,
        access,
        "model.saved",
        ("model", model.id, model.name),
        priced=None not in (model.price_input, model.price_output),
    )
    return _out(model, owner=True)


@router.patch("/models/{model_id}", response_model=ModelOut, responses=_ERRORS)
def update_model(
    model_id: uuid.UUID,
    body: ModelUpdate,
    access: OwnerAccess,
    db: Db,
    settings: AppSettings,
    resolve: HostResolver,
) -> ModelOut:
    """Rename, change where or what the model is, or replace its key."""
    model = _model(db, access.workspace.id, model_id)
    before = (
        model.name,
        model.endpoint,
        model.model,
        (model.price_input, model.price_output),
    )
    if body.name is not None:
        model.name = body.name.strip()
    changed = False
    if body.endpoint is not None:
        endpoint = _endpoint(body.endpoint, resolve, settings)
        changed = changed or endpoint != model.endpoint
        # A key is sent to the endpoint it was saved with. Moving the model
        # to another address without giving the key again would send the
        # stored key somewhere its owner may never have meant it to go.
        if endpoint != model.endpoint and body.key is None:
            raise ApiError(
                422,
                "key_required",
                "Enter the key again to change the endpoint: a saved key is "
                "only ever sent to the endpoint it was saved with.",
            )
        model.endpoint = endpoint
    if body.model is not None:
        changed = changed or body.model.strip() != model.model
        model.model = body.model.strip()
    if body.key is not None:
        _need_key(settings.keyring)
        model.secret, model.key_version = settings.keyring.encrypt(
            body.key, model_context(access.workspace.id, model.id)
        )
        model.secret_changed_at = datetime.now(UTC)
        changed = True
    if body.model_fields_set & {"price_input", "price_output"}:
        # From now on: what earlier work cost was recorded when it was done.
        _set_price(model, body.price_input, body.price_output)
    if changed:
        _untested(model)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise _name_taken(exc) from exc
    after = (
        model.name,
        model.endpoint,
        model.model,
        (model.price_input, model.price_output),
    )
    # Which things changed, by name. Never the endpoint itself or the key.
    what_changed = [
        what
        for what, was, now in zip(
            ("name", "endpoint", "model name", "price"), before, after, strict=True
        )
        if was != now
    ]
    if what_changed:
        log(
            db,
            access,
            "model.changed",
            ("model", model.id, model.name),
            changed=what_changed,
        )
    if body.key is not None:
        log(db, access, "model.key_replaced", ("model", model.id, model.name))
    return _out(model, owner=True)


def _runs_using(db: DbSession, model: ModelCredential) -> int:
    model_id = str(model.id)
    return len(
        db.scalars(
            select(Run.id).where(
                Run.workspace_id == model.workspace_id,
                Run.status.in_(_IN_PROGRESS),
                or_(
                    Run.settings["author_model_id"].astext == model_id,
                    Run.settings["designer_model_id"].astext == model_id,
                ),
            )
        ).all()
    )


@router.delete("/models/{model_id}", status_code=204, responses=_ERRORS)
def delete_model(model_id: uuid.UUID, access: OwnerAccess, db: Db) -> Response:
    """Remove a model, and its key with it. Refused while a run in progress
    uses it: a run whose worker died is started again and needs it again.
    """
    model = _model(db, access.workspace.id, model_id)
    if _runs_using(db, model):
        raise ApiError(
            409,
            "model_in_use",
            "A run in progress uses this model. Wait for it to end, or stop it.",
        )
    log(db, access, "model.removed", ("model", model.id, model.name))
    db.delete(model)
    return Response(status_code=204)


@router.post("/models/{model_id}/test", response_model=ModelOut, responses=_ERRORS)
def test_model(
    model_id: uuid.UUID, access: OwnerAccess, db: Db, jobs: Jobs
) -> ModelOut:
    """Queue a check that the model answers one small request. A worker does
    it: only a worker may hold a key or reach a model.
    """
    model = _model(db, access.workspace.id, model_id)
    model.test_status = ModelTest.TESTING
    model.test_message = None
    model.test_seconds = None
    # The result is recorded only against this request, so a slow earlier
    # test cannot overwrite the result of a later one.
    model.test_requested_at = datetime.now(UTC)
    db.flush()
    out = _out(model, owner=True)
    # Committed before the job is sent: a worker must find it as "testing".
    db.commit()
    jobs.test_model(model_id)
    return out


@router.put("/models/defaults", response_model=ModelList, responses=_ERRORS)
def set_defaults(
    body: ModelDefaults, access: OwnerAccess, db: Db, settings: AppSettings
) -> ModelList:
    """Choose the workspace's default model for writing tasks and for
    designing them. None clears a default.
    """
    workspace_id = access.workspace.id
    for chosen in (body.author_model_id, body.designer_model_id):
        if chosen is not None:
            # Another workspace's model answers like one that is not there.
            found = db.scalar(
                select(ModelCredential.id).where(
                    ModelCredential.id == chosen,
                    ModelCredential.workspace_id == workspace_id,
                )
            )
            if found is None:
                raise ApiError(422, "invalid_model", "That model does not exist.")
    db.execute(
        update(ModelCredential)
        .where(ModelCredential.workspace_id == workspace_id)
        .values(
            default_for_author=ModelCredential.id == body.author_model_id,
            default_for_designer=ModelCredential.id == body.designer_model_id,
        )
    )
    db.flush()
    db.expire_all()

    def name_of(model_id: uuid.UUID | None) -> str:
        if model_id is None:
            return "the server's model"
        return db.scalar(
            select(ModelCredential.name).where(ModelCredential.id == model_id)
        )

    log(
        db,
        access,
        "model.defaults_changed",
        author=name_of(body.author_model_id),
        designer=name_of(body.designer_model_id),
    )
    return list_models(access, db, settings)
