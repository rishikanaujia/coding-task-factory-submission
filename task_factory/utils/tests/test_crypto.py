"""Tests for the encryption of stored secrets."""

from __future__ import annotations

import pytest

from task_factory.utils.crypto import (
    DecryptionFailed,
    Keyring,
    KeyringInvalid,
    NoKeyConfigured,
    credential_context,
    generate_key,
)

SECRET = "token-value-for-tests"
CONTEXT = credential_context("workspace-1", "credential-1")


def _ring(*versions: int) -> Keyring:
    return Keyring.from_text(",".join(f"{v}:{generate_key()}" for v in versions))


def test_what_is_encrypted_decrypts_and_is_not_stored_readable():
    """The round trip, and the stored bytes do not contain the secret."""
    ring = _ring(1)

    blob, version = ring.encrypt(SECRET, CONTEXT)

    assert version == 1
    assert SECRET.encode() not in blob
    assert ring.decrypt(blob, version, CONTEXT) == SECRET


def test_the_same_secret_encrypts_differently_each_time():
    """A fresh nonce each time, so equal secrets cannot be spotted."""
    ring = _ring(1)

    assert ring.encrypt(SECRET, CONTEXT)[0] != ring.encrypt(SECRET, CONTEXT)[0]


def test_a_changed_ciphertext_is_refused():
    """Authenticated encryption: one flipped bit and nothing is returned."""
    ring = _ring(1)
    blob, version = ring.encrypt(SECRET, CONTEXT)
    damaged = blob[:-1] + bytes([blob[-1] ^ 1])

    with pytest.raises(DecryptionFailed):
        ring.decrypt(damaged, version, CONTEXT)


def test_a_ciphertext_moved_to_another_record_is_refused():
    """The ciphertext is tied to its record and workspace."""
    ring = _ring(1)
    blob, version = ring.encrypt(SECRET, CONTEXT)

    with pytest.raises(DecryptionFailed):
        ring.decrypt(blob, version, credential_context("workspace-2", "credential-1"))
    with pytest.raises(DecryptionFailed):
        ring.decrypt(blob, version, credential_context("workspace-1", "credential-2"))


def test_an_unknown_key_version_and_a_truncated_value_are_refused():
    """A key that was removed, and a value too short to hold anything."""
    ring = _ring(1)
    blob, _ = ring.encrypt(SECRET, CONTEXT)

    with pytest.raises(DecryptionFailed, match="version 2 is not configured"):
        ring.decrypt(blob, 2, CONTEXT)
    with pytest.raises(DecryptionFailed):
        ring.decrypt(blob[:8], 1, CONTEXT)


def test_the_wrong_key_under_the_right_version_is_refused():
    """Two servers configured with different keys cannot read each other."""
    blob, version = _ring(1).encrypt(SECRET, CONTEXT)

    with pytest.raises(DecryptionFailed):
        _ring(1).decrypt(blob, version, CONTEXT)


def test_the_newest_key_encrypts_and_older_keys_still_decrypt():
    """Changing the key: add a higher version; old records stay readable."""
    first, second = generate_key(), generate_key()
    old = Keyring.from_text(f"1:{first}")
    both = Keyring.from_text(f"1:{first}, 2:{second}")
    blob, _ = old.encrypt(SECRET, CONTEXT)

    assert both.newest == 2
    assert both.encrypt(SECRET, CONTEXT)[1] == 2
    assert both.decrypt(blob, 1, CONTEXT) == SECRET


def test_without_a_key_nothing_is_encrypted():
    """Fail closed: no key means an error, never an unencrypted value."""
    empty = Keyring.from_text("")

    assert empty.configured is False
    with pytest.raises(NoKeyConfigured):
        empty.encrypt(SECRET, CONTEXT)


@pytest.mark.parametrize(
    "text, problem",
    [
        ("abc", "must look like"),
        ("x:abc", "must look like"),
        ("0:" + "A" * 43 + "=", "1 or more"),
        ("1:not base64!", "not valid base64"),
        ("1:c2hvcnQ=", "must be 32 bytes"),
    ],
)
def test_a_malformed_setting_is_refused_without_repeating_it(text, problem):
    """Each malformed form is named, and the message never contains the key."""
    with pytest.raises(KeyringInvalid, match=problem) as caught:
        Keyring.from_text(text)

    assert text.split(":", 1)[-1] not in str(caught.value)


def test_a_version_given_twice_is_refused():
    """Which of the two keys is meant cannot be known."""
    with pytest.raises(KeyringInvalid, match="more than once"):
        Keyring.from_text(f"1:{generate_key()},1:{generate_key()}")


def test_a_keyring_does_not_show_its_keys():
    """A keyring that reaches a log line must not take the keys with it."""
    key = generate_key()

    assert key not in repr(Keyring.from_text(f"1:{key}"))
