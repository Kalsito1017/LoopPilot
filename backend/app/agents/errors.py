"""Agent-layer errors."""

from __future__ import annotations

from app.domain import FailureCategory


class AgentOutputError(Exception):
    def __init__(self, message: str, *, category: FailureCategory = FailureCategory.INVALID_ACTION) -> None:
        super().__init__(message)
        self.message = message
        self.category = category
