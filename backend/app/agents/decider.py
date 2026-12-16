"""Decision maker: chooses the next validated action from observation + state."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from app.agents.errors import AgentOutputError
from app.agents.prompts import DECISION_SCHEMA, build_decision_messages
from app.domain import ActionType, FailureCategory
from app.models.provider import LLMProvider, LLMResponse
from app.verification.criteria import CriteriaValidationError, validate_expected_outcome

UsageCallback = Callable[[str, LLMResponse], Awaitable[None]]

_VALID_ACTION_TYPES = {t.value for t in ActionType}


def validate_action(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AgentOutputError("Action must be a JSON object")
    kind = raw.get("type")
    if kind not in _VALID_ACTION_TYPES:
        raise AgentOutputError(f"Unknown action type: {kind!r}")

    if kind == ActionType.NAVIGATE:
        url = raw.get("url")
        if not isinstance(url, str) or not url.strip():
            raise AgentOutputError("navigate requires a non-empty 'url'")
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise AgentOutputError(f"navigate requires an absolute http/https URL, got {url!r}")
        return {"type": kind, "url": url.strip()}

    if kind in {ActionType.CLICK, ActionType.PRESS}:
        ref = raw.get("ref")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentOutputError(f"{kind} requires a non-empty 'ref'")
        action: dict[str, Any] = {"type": kind, "ref": ref.strip()}
        if kind == ActionType.PRESS:
            key = raw.get("key") or "Enter"
            if not isinstance(key, str):
                raise AgentOutputError("press 'key' must be a string")
            action["key"] = key
        dialog_action = raw.get("dialog_action")
        if dialog_action is not None:
            if dialog_action not in {"accept", "dismiss"}:
                raise AgentOutputError("dialog_action must be 'accept' or 'dismiss'")
            action["dialog_action"] = dialog_action
            prompt_text = raw.get("dialog_prompt_text")
            if prompt_text is not None:
                action["dialog_prompt_text"] = str(prompt_text)
        return action

    if kind == ActionType.UPLOAD:
        ref = raw.get("ref")
        filename = raw.get("filename")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentOutputError("upload requires a non-empty 'ref'")
        if not isinstance(filename, str) or not filename.strip():
            raise AgentOutputError("upload requires a non-empty 'filename'")
        return {"type": kind, "ref": ref.strip(), "filename": filename.strip()}

    if kind == ActionType.SWITCH_TAB:
        index = raw.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise AgentOutputError("switch_tab requires a non-negative integer 'index'")
        return {"type": kind, "index": index}

    if kind == ActionType.CLOSE_TAB:
        return {"type": kind}

    if kind == ActionType.REMEMBER:
        fields = raw.get("fields")
        if not isinstance(fields, dict) or not fields:
            raise AgentOutputError("remember requires a non-empty 'fields' object")
        return {"type": kind, "fields": fields}

    if kind in {ActionType.FILL, ActionType.SELECT}:
        ref = raw.get("ref")
        if not isinstance(ref, str) or not ref.strip():
            raise AgentOutputError(f"{kind} requires a non-empty 'ref'")
        if "value" not in raw:
            raise AgentOutputError(f"{kind} requires a 'value' field")
        value = raw.get("value")
        if value is None:
            value = ""
        if not isinstance(value, (str, int, float, bool)):
            raise AgentOutputError(f"{kind} 'value' must be a scalar")
        return {"type": kind, "ref": ref.strip(), "value": str(value)}

    if kind == ActionType.SCROLL:
        direction = raw.get("direction") or "down"
        if direction not in {"up", "down"}:
            raise AgentOutputError("scroll direction must be 'up' or 'down'")
        amount = raw.get("amount", 600)
        try:
            amount_int = max(50, min(int(amount), 5000))
        except (TypeError, ValueError):
            amount_int = 600
        return {"type": kind, "direction": direction, "amount": amount_int}

    if kind == ActionType.WAIT:
        try:
            ms = int(raw.get("milliseconds", 500))
        except (TypeError, ValueError):
            ms = 500
        ms = max(0, min(ms, 10_000))
        return {"type": kind, "milliseconds": ms}

    if kind == ActionType.BACK:
        return {"type": kind}

    if kind == ActionType.SAVE_RESULTS:
        items = raw.get("items")
        if not isinstance(items, list) or not items:
            raise AgentOutputError("save_results requires a non-empty 'items' list")
        cleaned_items: list[dict[str, Any]] = []
        for item in items[:200]:
            if not isinstance(item, dict):
                raise AgentOutputError("save_results items must be JSON objects")
            cleaned_items.append(item)
        if not cleaned_items:
            raise AgentOutputError("save_results requires at least one object item")
        return {"type": kind, "items": cleaned_items}

    if kind == ActionType.FINISH:
        result = raw.get("result")
        if not isinstance(result, str) or not result.strip():
            raise AgentOutputError("finish requires a non-empty 'result' summary string")
        extracted = raw.get("extracted")
        if extracted is None:
            extracted = {}
        if not isinstance(extracted, dict):
            raise AgentOutputError("finish 'extracted' must be a JSON object")
        return {"type": kind, "result": result.strip(), "extracted": extracted}

    if kind == ActionType.REQUEST_HUMAN:
        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise AgentOutputError("request_human requires a non-empty 'reason'")
        return {"type": kind, "reason": reason.strip()}

    raise AgentOutputError(f"Unhandled action type: {kind!r}")


def validate_decision(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AgentOutputError("Decision must be a JSON object")
    reasoning = str(raw.get("reasoning") or "").strip()
    action = validate_action(raw.get("action"))
    try:
        expected_outcome = validate_expected_outcome(raw.get("expected_outcome"))
    except CriteriaValidationError as exc:
        raise AgentOutputError(f"Invalid expected_outcome assertions: {exc}") from exc
    raw_completed = raw.get("completed_step_indices") or []
    completed: list[int] = []
    if isinstance(raw_completed, list):
        for item in raw_completed:
            try:
                completed.append(int(item))
            except (TypeError, ValueError):
                continue
    return {
        "reasoning": reasoning,
        "action": action,
        "expected_outcome": expected_outcome,
        "completed_step_indices": completed,
    }


class DecisionMaker:
    def __init__(self, provider: LLMProvider, settings: Any) -> None:
        self.provider = provider
        self.settings = settings

    async def decide(
        self,
        *,
        objective: str,
        start_url: str | None,
        observation: dict[str, Any],
        state: dict[str, Any],
        criteria: list[dict[str, Any]],
        previous_observation: dict[str, Any] | None = None,
        on_usage: UsageCallback | None = None,
        purpose: str = "decide",
        model: str | None = None,
    ) -> dict[str, Any]:
        messages = build_decision_messages(
            objective=objective,
            start_url=start_url,
            observation=observation,
            state=state,
            criteria=criteria,
            max_observation_chars=self.settings.max_observation_chars,
            max_history_items=self.settings.max_history_items,
            max_saved_results=self.settings.max_saved_results_in_prompt,
            previous_observation=previous_observation,
        )
        response = await self.provider.complete(
            messages,
            schema=DECISION_SCHEMA,
            schema_name="submit_decision",
            purpose=purpose,
            model=model,
        )
        if on_usage is not None:
            await on_usage(purpose, response)
        raw = response.structured
        if not isinstance(raw, dict):
            raise AgentOutputError(
                "Decision maker did not return structured JSON",
                category=FailureCategory.MODEL_ERROR,
            )
        return validate_decision(raw)
