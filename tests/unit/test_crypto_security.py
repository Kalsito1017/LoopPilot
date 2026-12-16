"""Tests for optional approval payload encryption helpers."""

from __future__ import annotations

import pytest
from app.config.crypto import (
    ENCRYPTED_MARKER,
    PayloadEncryptionError,
    decrypt_payload,
    encrypt_payload,
    generate_key,
)


def test_encrypt_decrypt_roundtrip_and_formats():
    key = generate_key()
    payload = {
        "reasoning": "confirm purchase",
        "action": {"type": "click", "ref": "e9"},
        "expected_outcome": None,
    }
    encrypted = encrypt_payload(payload, key)
    assert isinstance(encrypted, dict)
    assert set(encrypted.keys()) == {ENCRYPTED_MARKER}
    assert "confirm purchase" not in encrypted[ENCRYPTED_MARKER]
    assert decrypt_payload(encrypted, key) == payload


def test_encryption_disabled_passthrough_and_errors():
    payload = {"a": 1}
    assert encrypt_payload(payload, "") == payload
    assert decrypt_payload(payload, "") == payload

    key = generate_key()
    other_key = generate_key()
    encrypted = encrypt_payload(payload, key)
    with pytest.raises(PayloadEncryptionError):
        decrypt_payload(encrypted, "")
    with pytest.raises(PayloadEncryptionError):
        decrypt_payload(encrypted, other_key)
    with pytest.raises(PayloadEncryptionError):
        encrypt_payload(payload, "not-a-fernet-key")
