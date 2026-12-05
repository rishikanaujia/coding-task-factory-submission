"""A workspace's saved models, as the worker uses them
(docs/PLATFORM_SLICES.md, P6c).

Two things happen here and nowhere else: a saved model's key is decrypted,
and a model is contacted. A run does both when it starts; a test does both
once, to say whether the model answers.

A saved model is held to its rules again every time it is used: its endpoint
is checked as it was when it was saved, and a key that cannot be decrypted
stops the work. Nothing falls back to another model or to no key.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal.models import ModelCredential, ModelTest
from task_factory.engine.config import REASONING, ModelSettings
from task_factory.engine.llm.base import LLMClient
from task_factory.engine.llm.check import check_role
from task_factory.utils.crypto import CryptoError, Keyring, model_context
from task_factory.utils.git_address import Resolver, resolve_host
from task_factory.utils.model_endpoint import EndpointRefused, check_endpoint
from task_factory.utils.pricing import Price

logger = logging.getLogger(__name__)

# The most of a model's refusal kept and shown. One line is what explains it.
MESSAGE_CHARS = 600

REMOVED = "[removed]"


class ModelUnusable(Exception):
    """A saved model cannot be used. The message is safe to show."""


@dataclass(frozen=True)
class StoredModel:
    """A saved model as it is stored: its key still encrypted."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    endpoint: str
    model: str
    blob: bytes = field(repr=False)
    key_version: int = 0
    # What it costs, if its owner gave it a price.
    price: Price | None = None


def stored_model(row: ModelCredential | None) -> StoredModel | None:
    """A copy of the record that outlives the database session it came from."""
    if row is None:
        return None
    return StoredModel(
        id=row.id,
        workspace_id=row.workspace_id,
        name=row.name,
        endpoint=row.endpoint,
        model=row.model,
        blob=bytes(row.secret),
        key_version=row.key_version,
        price=price_of_saved(row),
    )


def price_of_saved(row: ModelCredential) -> Price | None:
    """A saved model's price, if it has both halves of one."""
    if row.price_input is None or row.price_output is None:
        return None
    return Price(row.price_input, row.price_output)


def open_model(
    stored: StoredModel,
    keyring: Keyring,
    role: str = REASONING,
    operator_allowed: Collection[str] = (),
    resolve: Resolver = resolve_host,
) -> ModelSettings:
    """Decrypt a saved model's key for one use, or raise `ModelUnusable`.

    Fails closed, in this order: the endpoint is checked first, as it was
    when the model was saved, so a key is never decrypted for an address it
    may not be sent to; and a key that cannot be decrypted stops the work.
    """
    try:
        endpoint = check_endpoint(stored.endpoint, resolve, operator_allowed)
    except EndpointRefused as exc:
        raise ModelUnusable(f"The model {stored.name} cannot be used: {exc}") from None
    try:
        key = keyring.decrypt(
            stored.blob,
            stored.key_version,
            model_context(stored.workspace_id, stored.id),
        )
    except CryptoError as exc:
        # The reason names a key version or says the value was changed; it
        # holds nothing secret. The user is told what to do about it.
        logger.warning("model %s could not be decrypted: %s", stored.id, exc)
        raise ModelUnusable(
            f"The key of the model {stored.name} can no longer be read by "
            "this server. An owner must save it again in Settings."
        ) from None
    return ModelSettings(role=role, endpoint=endpoint, model=stored.model, api_key=key)


def scrub_keys(text: str, keys: Collection[str]) -> str:
    """`text` with every model key taken out."""
    for key in keys:
        if key:
            text = text.replace(key, REMOVED)
    return text


@dataclass(frozen=True)
class TestDeps:
    """What testing a model needs from outside this module."""

    # The name starts with "Test", so pytest would otherwise try to collect it.
    __test__ = False

    make_client: Callable[[ModelSettings], LLMClient]
    keyring: Keyring = Keyring()
    operator_allowed: frozenset[str] = frozenset()
    resolve: Resolver = resolve_host


def run_test(
    factory: sessionmaker[DbSession], model_id: uuid.UUID, deps: TestDeps
) -> None:
    """Send one small request to a saved model and record whether it
    answered. Nothing of any repository is sent.

    Never raises for a model that does not answer: that is the result.
    """
    with factory() as db:
        row = db.get(ModelCredential, model_id)
        if row is None or row.test_status is not ModelTest.TESTING:
            logger.info("model %s is not waiting for a test", model_id)
            return
        stored = stored_model(row)
        requested = row.test_requested_at

    key = ""
    try:
        settings = open_model(
            stored, deps.keyring, REASONING, deps.operator_allowed, deps.resolve
        )
        key = settings.api_key
        client = deps.make_client(settings)
        check = check_role(REASONING, make_client=lambda role, env: client)
        ok, seconds, error = check.ok, check.seconds, check.error
    except ModelUnusable as exc:
        ok, seconds, error = False, None, str(exc)
    except Exception as exc:
        # A bug's text may hold internals: logged, with the key taken out,
        # and replaced.
        logger.error(
            "testing model %s failed unexpectedly: %s",
            model_id,
            scrub_keys(f"{type(exc).__name__}: {exc}", [key]),
        )
        ok, seconds, error = False, None, "The test failed unexpectedly."

    message = None
    if not ok:
        text = scrub_keys(error.strip() or "The model did not answer.", [key])
        # The engine names the role it was checking, which means nothing to
        # someone testing a saved model.
        text = text.replace(f" for {REASONING}", "")
        message = (text[:1].upper() + text[1:]).splitlines()[0][:MESSAGE_CHARS]

    with factory() as db:
        # Recorded only for the request this test belongs to: if the model
        # was tested again, or changed, since, this result is about
        # something else and is dropped.
        db.execute(
            update(ModelCredential)
            .where(
                ModelCredential.id == model_id,
                ModelCredential.test_status == ModelTest.TESTING,
                ModelCredential.test_requested_at == requested,
            )
            .values(
                test_status=ModelTest.OK if ok else ModelTest.FAILED,
                test_message=message,
                test_seconds=seconds,
                tested_at=datetime.now(UTC),
            )
        )
        db.commit()


def recover_stale_tests(
    db: DbSession, stale_after_s: int, now: datetime | None = None
) -> int:
    """End tests that never finished, so a page does not show "Testing…" for
    ever. A test is one small request: one still waiting after this long
    lost its worker or was never picked up. Returns how many were ended.
    """
    now = now or datetime.now(UTC)
    stale = db.scalars(
        select(ModelCredential)
        .where(
            ModelCredential.test_status == ModelTest.TESTING,
            ModelCredential.test_requested_at < now - timedelta(seconds=stale_after_s),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for model in stale:
        model.test_status = ModelTest.FAILED
        model.test_message = "The test did not finish. Try again."
        model.tested_at = now
    db.commit()
    return len(stale)
