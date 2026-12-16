"""LLM provider abstraction."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from app.domain import FailureCategory


class LLMUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


class LLMResponse(BaseModel):
    content: str | None = None
    structured: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage: LLMUsage = Field(default_factory=LLMUsage)
    model: str = ""
    provider: str = ""
    latency_ms: int = 0
    finish_reason: str | None = None


class LLMError(Exception):
    """Provider error with a LoopPilot failure category."""

    def __init__(
        self,
        message: str,
        *,
        category: FailureCategory = FailureCategory.MODEL_ERROR,
        retryable: bool = False,
        status_code: int | None = None,
        latency_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.category = category
        self.retryable = retryable
        self.status_code = status_code
        self.latency_ms = latency_ms


class LLMProvider(ABC):
    name: str = "base"
    model: str = ""

    @abstractmethod
    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        purpose: str = "generic",
        model: str | None = None,
    ) -> LLMResponse:
        ...

    async def aclose(self) -> None:  # pragma: no cover - optional hook
        return None
