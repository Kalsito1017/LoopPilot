"""Secret redaction utilities for logs, traces, and stored execution state."""

from __future__ import annotations

import re
from typing import Any

_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|authorization|access[_-]?token|refresh[_-]?token|password|secret)"
               r"([\"']?\s*[:=]\s*[\"']?)([^\s\"',}]+)"),
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
]

_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "passwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "cvv",
    "card_number",
}

_SECRET_VALUES: set[str] = set()


def register_secret(value: str | None) -> None:
    if value and len(value) >= 4:
        _SECRET_VALUES.add(value)


def clear_registered_secrets() -> None:
    _SECRET_VALUES.clear()


def redact_text(text: str, extra_secrets: list[str] | None = None) -> str:
    if not text:
        return text
    result = text
    for secret in list(_SECRET_VALUES) + (extra_secrets or []):
        if secret and len(secret) >= 4:
            result = result.replace(secret, "***REDACTED***")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups == 3:
            result = pattern.sub(r"\1\2***REDACTED***", result)
        else:
            result = pattern.sub("***REDACTED***", result)
    return result


def redact_value(value: Any, *, key: str | None = None) -> Any:
    """Recursively redact secrets from JSON-like data."""
    if key and key.lower() in _SENSITIVE_KEYS:
        return "***REDACTED***"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v) for v in value]
    return value
