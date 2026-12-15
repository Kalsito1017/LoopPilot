"""Memory/context maintenance helpers used by the orchestrator."""

from __future__ import annotations

import copy
from typing import Any


def append_recent_action(state: dict[str, Any], entry: dict[str, Any], max_items: int = 12) -> None:
    items = list(state.get("recent_actions") or [])
    items.append(entry)
    state["recent_actions"] = items[-max_items:]


def append_failure(state: dict[str, Any], entry: dict[str, Any], max_items: int = 20) -> None:
    items = list(state.get("failures") or [])
    items.append(entry)
    state["failures"] = items[-max_items:]


def record_verification(state: dict[str, Any], report: dict[str, Any], *, label: str = "") -> None:
    results = report.get("results") or []
    checks = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    state["verification_checks"] = int(state.get("verification_checks", 0)) + checks
    state["verification_passed"] = int(state.get("verification_passed", 0)) + passed
    entry = {
        "label": label,
        "passed": report.get("passed"),
        "outcome": report.get("outcome"),
        "summary": report.get("summary"),
        "checks": checks,
        "passed_checks": passed,
        "results": results,
    }
    items = list(state.get("verifications") or [])
    items.append(entry)
    state["verifications"] = items[-10:]


def update_usage(state: dict[str, Any], usage: dict[str, Any]) -> None:
    current = dict(state.get("usage") or {})
    current["prompt_tokens"] = int(current.get("prompt_tokens", 0)) + int(usage.get("prompt_tokens", 0))
    current["completion_tokens"] = int(current.get("completion_tokens", 0)) + int(
        usage.get("completion_tokens", 0)
    )
    current["total_tokens"] = int(current.get("total_tokens", 0)) + int(usage.get("total_tokens", 0))
    current["cost_usd"] = round(float(current.get("cost_usd", 0.0)) + float(usage.get("cost_usd", 0.0)), 8)
    current["llm_calls"] = int(current.get("llm_calls", 0)) + 1
    state["usage"] = current


def plan_progress_summary(state: dict[str, Any]) -> str:
    plan = state.get("plan") or {}
    steps = plan.get("steps") or []
    completed = set(state.get("completed_steps") or [])
    lines: list[str] = []
    for step in steps:
        index = step.get("index")
        marker = "x" if index in completed else " "
        lines.append(f"  [{marker}] {index}. {step.get('description', '')}")
    return "\n".join(lines) if lines else "  (no plan yet)"


def merge_step_indices(state: dict[str, Any], indices: list[int]) -> None:
    completed = set(state.get("completed_steps") or [])
    steps = (state.get("plan") or {}).get("steps") or []
    valid = {s.get("index") for s in steps if isinstance(s, dict)}
    for index in indices or []:
        if isinstance(index, int) and index in valid:
            completed.add(index)
    state["completed_steps"] = sorted(completed)
    state["current_step"] = max(completed) if completed else 0


def deepcopy_state(state: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(state)
