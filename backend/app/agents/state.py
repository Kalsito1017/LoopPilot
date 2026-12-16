"""Structured execution state / memory helpers."""

from __future__ import annotations

import copy
from typing import Any

from app.config.redaction import redact_value
from app.domain import ActionType


def initial_state(*, start_url: str | None = None) -> dict[str, Any]:
    return {
        "plan": {"steps": [], "revision": 0},
        "completed_steps": [],
        "current_step": 0,
        "browser": {"url": "", "title": ""},
        "browser_initialized": False,
        "recent_actions": [],
        "verifications": [],
        "failures": [],
        "retry_counts": {},
        "plan_revisions": 0,
        "safe_resets": 0,
        "consecutive_failures": 0,
        "iterations": 0,
        "browser_actions": 0,
        "successful_actions": 0,
        "failed_actions": 0,
        "recovery_attempts": 0,
        "verification_checks": 0,
        "verification_passed": 0,
        "last_known_good_url": start_url,
        "saved_results": [],
        "downloads": [],
        "dialogs": [],
        "extracted": {},
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "llm_calls": 0,
        },
        "started_at": None,
        "needs_replan": False,
        "pending_approval": None,
        "approved_action": None,
        "approved_approval_id": None,
        "approval_history": [],
        "pending_human_request": None,
        "human_guidance": [],
        "rejection_context": None,
        "plan_approved_revision": None,
        "step_executed_since_resume": False,
        "step_pause": None,
        "manual_pause": False,
        "pause_requested": False,
        "final_result": None,
    }


def normalize_state(raw: dict[str, Any] | None, *, start_url: str | None = None) -> dict[str, Any]:
    state = initial_state(start_url=start_url)
    if isinstance(raw, dict):
        for key, value in raw.items():
            state[key] = copy.deepcopy(value)
    # Ensure nested structures exist and are well-formed
    if not isinstance(state.get("plan"), dict):
        state["plan"] = {"steps": [], "revision": 0}
    state["plan"].setdefault("steps", [])
    state["plan"].setdefault("revision", 0)
    if not isinstance(state.get("usage"), dict):
        state["usage"] = initial_state()["usage"]
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "llm_calls"):
        state["usage"].setdefault(key, 0)
    state["usage"].setdefault("cost_usd", 0.0)
    for key in (
        "recent_actions",
        "verifications",
        "failures",
        "saved_results",
        "downloads",
        "dialogs",
        "approval_history",
        "human_guidance",
        "completed_steps",
    ):
        if not isinstance(state.get(key), list):
            state[key] = []
    for key in ("retry_counts", "extracted", "browser"):
        if not isinstance(state.get(key), dict):
            state[key] = {}
    return state


def public_action(action: dict[str, Any], observation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sanitized copy of an action safe for storage/events."""
    safe = copy.deepcopy(action)
    if action.get("type") == ActionType.FILL:
        ref = action.get("ref")
        is_password = False
        if observation:
            for el in observation.get("elements") or []:
                if el.get("ref") == ref:
                    is_password = (el.get("input_type") or "").lower() == "password"
                    break
        if is_password:
            safe["value"] = "***REDACTED***"
    return redact_value(safe)


def action_summary(action: dict[str, Any]) -> str:
    kind = action.get("type", "unknown")
    if kind == ActionType.NAVIGATE:
        return f"navigate to {action.get('url')}"
    if kind in {ActionType.CLICK, ActionType.FILL, ActionType.SELECT, ActionType.PRESS}:
        extra = ""
        if kind == ActionType.FILL:
            extra = " (redacted sensitive value)" if action.get("value") == "***REDACTED***" else ""
        if kind == ActionType.SELECT:
            extra = f" -> {action.get('value')!r}"
        return f"{kind} {action.get('ref')}{extra}"
    if kind == ActionType.REMEMBER:
        return f"remember ({len(action.get('fields') or {})} fields)"
    if kind == ActionType.SAVE_RESULTS:
        return f"save_results ({len(action.get('items') or [])} items)"
    if kind == ActionType.FINISH:
        return "finish"
    if kind == ActionType.REQUEST_HUMAN:
        return f"request_human: {action.get('reason', '')}"
    return f"{kind}"
