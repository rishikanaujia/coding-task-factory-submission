"""Encryption of secrets that are stored in the database.

Access tokens for Git hosts (docs/PLATFORM_SLICES.md, P2b), and later model
keys, are encrypted before they are stored, with a key that comes from the
environment and never from the database (docs/TDD.md, 8.3). A copy of the
database alone therefore reveals none of them.

AES-256-GCM, which also authenticates: a ciphertext that was changed, or moved
to another record, does not decrypt. Keys are numbered so that the key can be
changed: the highest number encrypts and any listed key decrypts.

Fails closed. With no key configured nothing can be encrypted, and the caller
refuses to store the secret; there is no unencrypted fallback.
"""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# AES-256.
KEY_BYTES = 32
# The size GCM is specified for. A random nonce of this size is safe for far
# more encryptions under one key (about 2^32) than this product will make.
NONCE_BYTES = 12


class CryptoError(Exception):
    """A secret could not be encrypted or decrypted."""


class NoKeyConfigured(CryptoError):
    """`ENCRYPTION_KEYS` is not set, so nothing can be encrypted."""


class KeyringInvalid(CryptoError):
    """`ENCRYPTION_KEYS` is set but cannot be used. The message names what is
    wrong without repeating any key.
    """


class DecryptionFailed(CryptoError):
    """The ciphertext is damaged, belongs to another record, or was encrypted
    with a key that is no longer configured.
    """


def generate_key() -> str:
    """A new random key, in the form `ENCRYPTION_KEYS` takes."""
    return base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode("ascii")


@dataclass(frozen=True)
class Keyring:
    """The configured keys, by version number."""

    # Never shown: a keyring that ends up in a log line or an error message
    # must not take the keys with it.
    keys: Mapping[int, bytes] = field(default_factory=dict, repr=False)

    @classmethod
    def from_text(cls, text: str | None) -> Keyring:
        """Read `1:<key>,2:<key>`. Empty text gives an empty keyring.

        Raises `KeyringInvalid` for anything malformed: a server with a key it
        cannot use should stop at start-up, not when a secret is first saved.
        """
        keys: dict[int, bytes] = {}
        for number, part in enumerate((text or "").split(","), start=1):
            part = part.strip()
            if not part:
                continue
            version_text, _, encoded = part.partition(":")
            try:
                version = int(version_text)
            except ValueError:
                raise KeyringInvalid(
                    f"ENCRYPTION_KEYS entry {number} must look like "
                    "<number>:<key>, for example 1:..."
                ) from None
            if version < 1:
                raise KeyringInvalid(
                    f"ENCRYPTION_KEYS entry {number}: the version must be 1 or more"
                )
            if version in keys:
                raise KeyringInvalid(
                    f"ENCRYPTION_KEYS has version {version} more than once"
                )
            try:
                key = base64.urlsafe_b64decode(encoded.strip())
            except (binascii.Error, ValueError):
                raise KeyringInvalid(
                    f"ENCRYPTION_KEYS entry {number}: the key is not valid base64"
                ) from None
            if len(key) != KEY_BYTES:
                raise KeyringInvalid(
                    f"ENCRYPTION_KEYS entry {number}: the key must be {KEY_BYTES} "
                    "bytes. Make one with `task-factory-admin generate-key`"
                )
            keys[version] = key
        return cls(keys)

    @property
    def configured(self) -> bool:
        return bool(self.keys)

    @property
    def newest(self) -> int:
        """The version used to encrypt."""
        if not self.keys:
            raise NoKeyConfigured("ENCRYPTION_KEYS is not set")
        return max(self.keys)

    def encrypt(self, secret: str, context: str) -> tuple[bytes, int]:
        """Encrypt `secret` for the record `context` names.

        Returns (nonce and ciphertext, key version). The same `context` must
        be given to decrypt, which is what stops a ciphertext copied into
        another record from being read there.
        """
        version = self.newest
        nonce = os.urandom(NONCE_BYTES)
        sealed = AESGCM(self.keys[version]).encrypt(
            nonce, secret.encode("utf-8"), context.encode("utf-8")
        )
        return nonce + sealed, version

    def decrypt(self, blob: bytes, version: int, context: str) -> str:
        """The secret, or `DecryptionFailed`. Never a partial or guessed value."""
        key = self.keys.get(version)
        if key is None:
            raise DecryptionFailed(f"key version {version} is not configured")
        if len(blob) <= NONCE_BYTES:
            raise DecryptionFailed("the stored value is too short to be a secret")
        try:
            plain = AESGCM(key).decrypt(
                blob[:NONCE_BYTES], blob[NONCE_BYTES:], context.encode("utf-8")
            )
        except InvalidTag:
            raise DecryptionFailed(
                "the stored value was changed or belongs to another record"
            ) from None
        return plain.decode("utf-8")


def credential_context(workspace_id: object, credential_id: object) -> str:
    """What a source credential's ciphertext is tied to."""
    return f"source_credential:{workspace_id}:{credential_id}"


def model_context(workspace_id: object, model_id: object) -> str:
    """What a saved model's key is tied to. Different from a source
    credential's, so one kind of ciphertext cannot be read as the other.
    """
    return f"model_credential:{workspace_id}:{model_id}"


def email_context(email_id: object) -> str:
    """What the secret of a message waiting to be sent is tied to: the
    message itself, so it cannot be read as the secret of another.
    """
    return f"email:{email_id}"
