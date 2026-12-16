"""Planner: objective -> executable plan + machine-checkable success criteria."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.agents.errors import AgentOutputError
from app.agents.prompts import PLANNER_SCHEMA, build_planner_messages
from app.domain import FailureCategory
from app.models.provider import LLMProvider, LLMResponse
from app.verification.criteria import CriteriaValidationError, validate_criteria

UsageCallback = Callable[[str, LLMResponse], Awaitable[None]]


class Planner:
    def __init__(self, provider: LLMProvider, settings: Any) -> None:
        self.provider = provider
        self.settings = settings

    async def create_plan(
        self,
        *,
        objective: str,
        start_url: str | None,
        observation: dict[str, Any],
        state: dict[str, Any],
        provided_criteria: list[dict[str, Any]] | None = None,
        failure_context: str | None = None,
        purpose: str = "plan",
        on_usage: UsageCallback | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        revision = int(state.get("plan_revisions", 0))
        existing_plan = state.get("plan") if revision > 0 else None
        messages = build_planner_messages(
            objective=objective,
            start_url=start_url,
            observation=observation,
            max_observation_chars=self.settings.max_observation_chars,
            provided_criteria=provided_criteria,
            existing_plan=existing_plan,
            failure_context=failure_context,
            state=state,
        )
        response = await self.provider.complete(
            messages,
            schema=PLANNER_SCHEMA,
            schema_name="submit_plan",
            purpose=purpose,
            model=model,
        )
        if on_usage is not None:
            await on_usage(purpose, response)
        raw = response.structured
        if not isinstance(raw, dict):
            raise AgentOutputError(
                "Planner did not return structured JSON", category=FailureCategory.MODEL_ERROR
            )
        steps = self._normalize_steps(raw.get("steps"))
        try:
            if provided_criteria:
                criteria = validate_criteria(provided_criteria)
            else:
                criteria = validate_criteria(raw.get("success_criteria"))
        except CriteriaValidationError as exc:
            raise AgentOutputError(
                f"Planner returned invalid success criteria: {exc}",
                category=FailureCategory.MODEL_ERROR,
            ) from exc
        return {
            "analysis": str(raw.get("analysis") or ""),
            "plan": {
                "steps": steps,
                "revision": revision,
            },
            "success_criteria": criteria,
        }

    @staticmethod
    def _normalize_steps(raw_steps: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_steps, list) or not raw_steps:
            raise AgentOutputError(
                "Planner returned no plan steps", category=FailureCategory.MODEL_ERROR
            )
        steps: list[dict[str, Any]] = []
        for item in raw_steps[:20]:
            if isinstance(item, str):
                description = item.strip()
            elif isinstance(item, dict):
                description = str(item.get("description") or item.get("step") or "").strip()
            else:
                continue
            if description:
                steps.append({"index": len(steps) + 1, "description": description})
        if not steps:
            raise AgentOutputError(
                "Planner plan steps were malformed", category=FailureCategory.MODEL_ERROR
            )
        return steps
