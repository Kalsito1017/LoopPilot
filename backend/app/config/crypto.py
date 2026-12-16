"""Optional at-rest encryption for sensitive approval action payloads."""

from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

ENCRYPTED_MARKER = "__encrypted__"


class PayloadEncryptionError(ValueError):
    pass


def encrypt_payload(payload: Any, key: str) -> Any:
    """Encrypt a JSON payload into an envelope when a Fernet key is configured."""
    if not key or not str(key).strip():
        return payload
    try:
        f = Fernet(str(key).strip().encode())
    except Exception as exc:  # noqa: BLE001
        raise PayloadEncryptionError(f"Invalid APP_ENCRYPTION_KEY: {exc}") from exc
    raw = json.dumps(payload, default=str).encode("utf-8")
    token = f.encrypt(raw).decode("ascii")
    return {ENCRYPTED_MARKER: token}


def decrypt_payload(stored: Any, key: str) -> Any:
    """Decrypt an encrypted envelope, or return plaintext payloads unchanged."""
    if not isinstance(stored, dict) or ENCRYPTED_MARKER not in stored:
        return stored
    if not key or not str(key).strip():
        raise PayloadEncryptionError(
            "Approval payload is encrypted; set APP_ENCRYPTION_KEY to decrypt it."
        )
    try:
        f = Fernet(str(key).strip().encode())
        raw = f.decrypt(str(stored[ENCRYPTED_MARKER]).encode("ascii"))
    except InvalidToken as exc:
        raise PayloadEncryptionError(
            "Could not decrypt approval payload with the configured APP_ENCRYPTION_KEY."
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise PayloadEncryptionError(f"Approval payload decryption failed: {exc}") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise PayloadEncryptionError("Decrypted approval payload is not valid JSON.") from exc


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")
