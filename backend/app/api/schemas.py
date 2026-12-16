"""API request schemas."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

_BUDGET_KEYS = {
    "max_iterations",
    "max_retries_per_action",
    "max_duration_seconds",
    "max_tokens",
    "max_cost_usd",
    "max_consecutive_failures",
}
_CONFIG_FLAG_KEYS = {"require_plan_approval", "step_mode"}


class TaskCreateRequest(BaseModel):
    objective: str = Field(min_length=1, max_length=8000)
    start_url: str | None = None
    success_criteria: list[dict[str, Any]] | None = None
    config: dict[str, Any] | None = None

    @field_validator("objective")
    @classmethod
    def _strip_objective(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("objective must not be empty")
        return value

    @field_validator("start_url")
    @classmethod
    def _validate_start_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        from urllib.parse import urlparse

        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("start_url must be an absolute http/https URL")
        return value

    @field_validator("config")
    @classmethod
    def _validate_config(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        cleaned: dict[str, Any] = {}
        for key, raw in value.items():
            if key in _CONFIG_FLAG_KEYS:
                if not isinstance(raw, bool):
                    raise ValueError(f"Task config {key} must be a boolean")
                cleaned[key] = raw
            elif key in _BUDGET_KEYS:
                if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
                    raise ValueError(f"Task config {key} must be a positive number")
                cleaned[key] = raw
            else:
                raise ValueError(f"Unsupported task config key: {key}")
        return cleaned


class ApprovalResolveRequest(BaseModel):
    decision: Literal["approve", "reject", "approved", "rejected"]
    note: str | None = Field(default=None, max_length=2000)
    edited_plan: list[Any] | None = None
    edited_criteria: list[dict[str, Any]] | None = None
    edited_action: dict[str, Any] | None = None


class HumanRequestResolveRequest(BaseModel):
    guidance: str = Field(min_length=1, max_length=4000)

    @field_validator("guidance")
    @classmethod
    def _strip_guidance(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("guidance must not be empty")
        return value


class BenchmarkRunRequest(BaseModel):
    benchmark_ids: list[str] | None = None
    trials: int | None = Field(default=None, ge=1, le=20)
    budget_overrides: dict[str, float | int] | None = None

    @field_validator("budget_overrides")
    @classmethod
    def _validate_budget_overrides(cls, value: dict[str, float | int] | None) -> dict[str, float | int] | None:
        if value is None:
            return None
        cleaned: dict[str, float | int] = {}
        for key, raw in value.items():
            if key not in _BUDGET_KEYS:
                raise ValueError(f"Unsupported benchmark budget override: {key}")
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
                raise ValueError(f"Benchmark budget override {key} must be a positive number")
            cleaned[key] = raw
        return cleaned
