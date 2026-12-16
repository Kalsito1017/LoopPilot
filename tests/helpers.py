"""Test helpers: scripted LLM provider and prompt parsing."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable

from app.domain import FailureCategory
from app.models.provider import LLMError, LLMProvider, LLMResponse, LLMUsage

_ELEMENT_RE = re.compile(r'^\s*\[((?:f\d+_)?e\d+)\]\s+(\S+)\s+"([^"]*)"', re.MULTILINE)


class ScriptedProvider(LLMProvider):
    name = "scripted"
    model = "scripted-test"

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls: list[list[dict[str, Any]]] = []
        self.purposes: list[str] = []
        self.models: list[str] = []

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
        self.calls.append(messages)
        self.purposes.append(purpose)
        active_model = model or self.model
        self.models.append(active_model)
        if not self.script:
            raise LLMError(
                f"ScriptedProvider exhausted at call {len(self.calls)} ({purpose})",
                category=FailureCategory.MODEL_ERROR,
                retryable=False,
            )
        item = self.script.pop(0)
        if callable(item):
            data = item(messages, purpose)
        else:
            data = copy.deepcopy(item)
        if isinstance(data, Exception):
            raise data
        usage = LLMUsage(
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            cost_usd=0.000245,
        )
        return LLMResponse(
            content=json.dumps(data),
            structured=data,
            usage=usage,
            model=active_model,
            provider=self.name,
            latency_ms=5,
        )


def plan_response(steps: tuple[str, ...] = ("Open the page", "Complete the task")) -> dict[str, Any]:
    return {
        "analysis": "test plan",
        "steps": [{"description": step} for step in steps],
        "success_criteria": [],
    }


def decision_response(
    action: dict[str, Any],
    expected_outcome: dict[str, Any] | None = None,
    completed_step_indices: list[int] | None = None,
    reasoning: str = "next step",
) -> dict[str, Any]:
    data: dict[str, Any] = {"reasoning": reasoning, "action": action}
    if expected_outcome is not None:
        data["expected_outcome"] = expected_outcome
    if completed_step_indices is not None:
        data["completed_step_indices"] = completed_step_indices
    return data


def find_ref(
    messages: list[dict[str, Any]],
    role: str,
    name: str | None = None,
    name_contains: str | None = None,
) -> str:
    content = messages[-1]["content"]
    for match in _ELEMENT_RE.finditer(content):
        ref, found_role, found_name = match.groups()
        if found_role != role:
            continue
        if name is not None and found_name != name:
            continue
        if name_contains is not None and name_contains.lower() not in found_name.lower():
            continue
        return ref
    raise AssertionError(
        f"Could not find element role={role!r} name={name!r} contains={name_contains!r} in observation"
    )


def dynamic(action_builder: Callable[[list[dict[str, Any]]], dict[str, Any]]):
    """Wrap a callable producing an action decision from the current prompt."""
    def _item(messages: list[dict[str, Any]], purpose: str) -> dict[str, Any]:
        return action_builder(messages)
    return _item


__all__ = [
    "ScriptedProvider",
    "plan_response",
    "decision_response",
    "find_ref",
    "dynamic",
]
