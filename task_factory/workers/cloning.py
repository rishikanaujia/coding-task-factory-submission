"""Cloning a repository for a job: the folder it goes in, and the credential
it is cloned with.

Shared by the environment check and the generation run, which clone the same
way and must hold a credential to the same rules (docs/PLATFORM_SLICES.md,
P2b): checked against the host before it is decrypted, decrypted only here,
and never used if it cannot be read.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import update
from sqlalchemy.orm import Session as DbSession
from sqlalchemy.orm import sessionmaker

from task_factory.dal.models import SourceCredential
from task_factory.utils.crypto import CryptoError, Keyring, credential_context
from task_factory.utils.git_address import CloneFailed, GitCredential

logger = logging.getLogger(__name__)

# Clone an address into a folder, with a credential or without.
Clone = Callable[[str, Path, GitCredential | None], None]


def folder_name(address: str) -> str:
    """A folder name from the address's last part. The engine names the
    container image after the folder it clones from.
    """
    last = address.rstrip("/").rsplit("/", 1)[-1]
    name = re.sub(r"\.git$", "", last)
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.") or "repository"


@dataclass(frozen=True)
class StoredCredential:
    """A credential as it is stored: still encrypted."""

    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    host: str
    username: str
    blob: bytes = field(repr=False)
    key_version: int = 0


def stored_credential(row: SourceCredential | None) -> StoredCredential | None:
    """A copy of the record that outlives the database session it came from."""
    if row is None:
        return None
    return StoredCredential(
        id=row.id,
        workspace_id=row.workspace_id,
        name=row.name,
        host=row.host,
        username=row.username,
        blob=bytes(row.secret),
        key_version=row.key_version,
    )


def open_credential(
    stored: StoredCredential | None, address: str, keyring: Keyring
) -> GitCredential | None:
    """Decrypt the credential for this one clone, or raise `CloneFailed`.

    Fails closed, in this order: a credential saved for another host is
    refused before it is decrypted, so a record that was tampered with cannot
    send a token somewhere it was not meant for; and one that cannot be
    decrypted stops the check, which never falls back to cloning without it.
    """
    if stored is None:
        return None
    host = (urlsplit(address).hostname or "").lower()
    if stored.host.lower() != host:
        raise CloneFailed(
            f"The credential {stored.name} is for {stored.host}, not {host}, so "
            f"it was not used. Choose a credential saved for {host}."
        )
    try:
        secret = keyring.decrypt(
            stored.blob,
            stored.key_version,
            credential_context(stored.workspace_id, stored.id),
        )
    except CryptoError as exc:
        # The reason names a key version or says the value was changed; it
        # holds nothing secret. The user is told what to do about it.
        logger.warning("credential %s could not be decrypted: %s", stored.id, exc)
        raise CloneFailed(
            f"The credential {stored.name} can no longer be read by this "
            "server. An owner must save its secret again in Settings."
        ) from None
    return GitCredential(
        name=stored.name, host=stored.host, username=stored.username, secret=secret
    )


def mark_used(factory: sessionmaker[DbSession], credential_id: uuid.UUID) -> None:
    with factory() as db:
        db.execute(
            update(SourceCredential)
            .where(SourceCredential.id == credential_id)
            .values(last_used_at=datetime.now(UTC))
        )
        db.commit()
