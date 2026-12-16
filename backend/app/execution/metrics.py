"""Execution metrics and KPI aggregation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import LLMCall, Task
from app.domain import TaskStatus


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def compute_task_metrics(task: Task) -> dict[str, Any]:
    state = task.state or {}
    usage = state.get("usage") or {}
    started = _as_utc(task.started_at)
    completed = _as_utc(task.completed_at)
    now = datetime.now(timezone.utc)
    if started is not None:
        end = completed or now
        duration_ms = max(0, int((end - started).total_seconds() * 1000))
    else:
        duration_ms = 0
    recovery_attempts = int(state.get("recovery_attempts", 0))
    failed_actions = int(state.get("failed_actions", 0))
    status = task.status
    completed_ok = status == str(TaskStatus.COMPLETED)
    return {
        "task_id": task.id,
        "status": status,
        "iterations": int(state.get("iterations", 0)),
        "browser_actions": int(state.get("browser_actions", 0)),
        "successful_actions": int(state.get("successful_actions", 0)),
        "failed_actions": failed_actions,
        "recovery_attempts": recovery_attempts,
        "verification_checks": int(state.get("verification_checks", 0)),
        "verification_passed": int(state.get("verification_passed", 0)),
        "prompt_tokens": int(usage.get("prompt_tokens", 0)),
        "completion_tokens": int(usage.get("completion_tokens", 0)),
        "total_tokens": int(usage.get("total_tokens", 0)),
        "llm_calls": int(usage.get("llm_calls", 0)),
        "cost_usd": float(usage.get("cost_usd", 0.0)),
        "duration_ms": duration_ms,
        "first_attempt_success": completed_ok and recovery_attempts == 0 and failed_actions == 0,
    }


def _safe_rate(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


async def aggregate_metrics(session: AsyncSession) -> dict[str, Any]:
    result = await session.execute(select(Task))
    tasks = list(result.scalars().all())
    counts: dict[str, int] = {status.value: 0 for status in TaskStatus}
    task_metrics = [compute_task_metrics(t) for t in tasks]
    for task in tasks:
        counts[task.status] = counts.get(task.status, 0) + 1

    completed = counts.get(str(TaskStatus.COMPLETED), 0)
    failed = counts.get(str(TaskStatus.FAILED), 0)
    needs_human = counts.get(str(TaskStatus.NEEDS_HUMAN), 0)
    cancelled = counts.get(str(TaskStatus.CANCELLED), 0)
    total = len(tasks)
    finished = completed + failed
    completed_metrics = [m for m in task_metrics if m["status"] == str(TaskStatus.COMPLETED)]
    recovered_tasks = [m for m in task_metrics if m["recovery_attempts"] > 0]
    recovered_success = [m for m in recovered_tasks if m["status"] == str(TaskStatus.COMPLETED)]
    with_approvals = sum(1 for t in tasks if (t.state or {}).get("approval_history") or t.status == str(TaskStatus.NEEDS_HUMAN))
    verification_checks = sum(m["verification_checks"] for m in task_metrics)
    verification_passed = sum(m["verification_passed"] for m in task_metrics)
    first_attempts = sum(1 for m in task_metrics if m["first_attempt_success"])
    durations = [m["duration_ms"] for m in completed_metrics]

    llm_rows = (await session.execute(select(LLMCall))).scalars().all()
    model_usage_map: dict[tuple[str, str], dict[str, Any]] = {}
    for call in llm_rows:
        key = (call.provider or "", call.model or "")
        entry = model_usage_map.setdefault(
            key,
            {
                "provider": call.provider or "",
                "model": call.model or "",
                "calls": 0,
                "error_calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
            },
        )
        entry["calls"] += 1
        if call.status != "success":
            entry["error_calls"] += 1
        entry["prompt_tokens"] += int(call.prompt_tokens or 0)
        entry["completion_tokens"] += int(call.completion_tokens or 0)
        entry["total_tokens"] += int(call.total_tokens or 0)
        entry["cost_usd"] += float(call.cost_usd or 0.0)
    model_usage = sorted(
        model_usage_map.values(), key=lambda item: (item["cost_usd"], item["total_tokens"]), reverse=True
    )
    for entry in model_usage:
        entry["cost_usd"] = round(entry["cost_usd"], 8)

    return {
        "total_tasks": total,
        "status_counts": counts,
        "completed": completed,
        "failed": failed,
        "needs_human": needs_human,
        "cancelled": cancelled,
        "success_rate": _safe_rate(completed, finished),
        "first_attempt_success_rate": _safe_rate(first_attempts, finished),
        "recovery_rate": _safe_rate(len(recovered_success), len(recovered_tasks)),
        "recovery_attempts_total": sum(m["recovery_attempts"] for m in task_metrics),
        "recovered_tasks": len(recovered_success),
        "human_intervention_rate": _safe_rate(with_approvals, total),
        "verification_accuracy": _safe_rate(verification_passed, verification_checks),
        "verification_checks": verification_checks,
        "verification_passed": verification_passed,
        "avg_iterations": _safe_rate(
            sum(m["iterations"] for m in task_metrics if m["iterations"] > 0),
            sum(1 for m in task_metrics if m["iterations"] > 0),
        ),
        "avg_cost_usd": round(
            sum(m["cost_usd"] for m in task_metrics) / total, 6
        ) if total else 0.0,
        "cost_per_successful_task_usd": round(
            sum(m["cost_usd"] for m in task_metrics) / completed, 6
        ) if completed else 0.0,
        "avg_completion_time_ms": round(sum(durations) / len(durations), 1) if durations else 0.0,
        "total_cost_usd": round(sum(m["cost_usd"] for m in task_metrics), 6),
        "total_tokens": sum(m["total_tokens"] for m in task_metrics),
        "total_prompt_tokens": sum(m["prompt_tokens"] for m in task_metrics),
        "total_completion_tokens": sum(m["completion_tokens"] for m in task_metrics),
        "total_browser_actions": sum(m["browser_actions"] for m in task_metrics),
        "total_llm_calls": sum(m["llm_calls"] for m in task_metrics),
        "model_usage": model_usage,
    }
