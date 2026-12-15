"""Task lifecycle: creation, cancellation, approval resolution."""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.state import initial_state, normalize_state
from app.database.models import ApprovalRequest, Task, new_id, now_utc
from app.domain import ApprovalStatus, EventType, TaskStatus
from app.execution.events import EventBus, add_event, serialize_event
from app.verification.criteria import validate_criteria

TERMINAL = {
    str(TaskStatus.COMPLETED),
    str(TaskStatus.FAILED),
    str(TaskStatus.CANCELLED),
}


class TaskManager:
    def __init__(self, session: AsyncSession, settings: Any, event_bus: EventBus | None = None) -> None:
        self.session = session
        self.settings = settings
        self.event_bus = event_bus

    async def create_task(
        self,
        *,
        objective: str,
        start_url: str | None = None,
        success_criteria: list[dict[str, Any]] | None = None,
        config: dict[str, Any] | None = None,
        emit: bool = True,
    ) -> Task:
        objective = (objective or "").strip()
        if not objective:
            raise ValueError("objective must be non-empty")
        criteria = validate_criteria(success_criteria) if success_criteria else []
        task = Task(
            id=new_id("task"),
            objective=objective,
            status=str(TaskStatus.CREATED),
            start_url=start_url,
            config=copy.deepcopy(config or {}),
            success_criteria=copy.deepcopy(criteria),
            plan={"steps": [], "revision": 0},
            state=initial_state(start_url=start_url),
            model_provider="openai_compatible",
            model_name=self.settings.llm_model,
        )
        self.session.add(task)
        await self.session.flush()
        event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.TASK_CREATED),
            iteration=0,
            message="Task created",
            data={
                "objective": objective,
                "start_url": start_url,
                "success_criteria": criteria,
                "config": config or {},
            },
        )
        await self.session.commit()
        if emit and self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(event))
        return task

    async def cancel_task(self, task_id: str) -> Task | None:
        task = await self.session.get(Task, task_id)
        if task is None:
            return None
        if task.status in TERMINAL:
            raise ValueError(f"Task is already terminal ({task.status})")
        state = normalize_state(task.state, start_url=task.start_url)
        state["final_result"] = {"status": str(TaskStatus.CANCELLED)}
        state["pending_approval"] = None
        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CANCELLED)
        task.completed_at = now_utc()
        task.updated_at = now_utc()

        # Reject any pending approval requests for the cancelled task
        result = await self.session.execute(
            select(ApprovalRequest).where(
                ApprovalRequest.task_id == task_id,
                ApprovalRequest.status == str(ApprovalStatus.PENDING),
            )
        )
        for approval in result.scalars().all():
            approval.status = str(ApprovalStatus.REJECTED)
            approval.resolution_note = "Task cancelled"
            approval.resolved_at = now_utc()

        event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.STATUS),
            iteration=int(state.get("iterations", 0)),
            message="Task cancelled",
            data={"status": str(TaskStatus.CANCELLED)},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(event))
        return task

    async def resolve_approval(
        self, approval_id: str, *, decision: str, note: str | None = None
    ) -> tuple[ApprovalRequest, Task]:
        approval = await self.session.get(ApprovalRequest, approval_id)
        if approval is None:
            raise KeyError(approval_id)
        if approval.status != str(ApprovalStatus.PENDING):
            raise ValueError("Approval request has already been resolved")
        task = await self.session.get(Task, approval.task_id)
        if task is None:
            raise KeyError(approval.task_id)
        if task.status in TERMINAL:
            raise ValueError(f"Task is already terminal ({task.status})")
        state = normalize_state(task.state, start_url=task.start_url)
        pending = state.get("pending_approval")
        if task.status != str(TaskStatus.NEEDS_HUMAN) or not pending or pending.get("id") != approval.id:
            raise ValueError("Task is not awaiting this approval request")

        decision_norm = decision.strip().lower()
        if decision_norm in {"approve", "approved"}:
            new_status = str(ApprovalStatus.APPROVED)
            state["approved_action"] = copy.deepcopy(approval.action)
            state["rejection_context"] = None
        elif decision_norm in {"reject", "rejected"}:
            new_status = str(ApprovalStatus.REJECTED)
            state["approved_action"] = None
            state["needs_replan"] = True
            state["rejection_context"] = {
                "approval_id": approval.id,
                "action": pending.get("action"),
                "reason": approval.reason,
                "note": note,
                "decision": "REJECTED",
            }
        else:
            raise ValueError("decision must be 'approve' or 'reject'")

        resolved_at = now_utc()
        approval.status = new_status
        approval.resolution_note = note
        approval.resolved_at = resolved_at
        pending_action = pending.get("action")
        state["pending_approval"] = None
        history = list(state.get("approval_history") or [])
        history.append(
            {
                "approval_id": approval.id,
                "decision": new_status,
                "action": pending_action,
                "reason": approval.reason,
                "note": note,
                "resolved_at": resolved_at.isoformat(),
            }
        )
        state["approval_history"] = history

        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CREATED)  # queued for resumption
        task.error = None
        task.updated_at = resolved_at

        resolved_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.APPROVAL_RESOLVED),
            iteration=int(state.get("iterations", 0)),
            message=f"Human {new_status.lower()} action",
            data={
                "approval_id": approval.id,
                "decision": new_status,
                "note": note,
                "action": pending_action,
            },
        )
        status_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.STATUS),
            iteration=int(state.get("iterations", 0)),
            message="Task resumed after human decision",
            data={"status": str(TaskStatus.CREATED), "approval_id": approval.id},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(resolved_event))
            await self.event_bus.publish(task.id, serialize_event(status_event))
        return approval, task


def serialize_approval(approval: ApprovalRequest, *, redact_action: bool = True) -> dict[str, Any]:
    from app.config.redaction import redact_value

    action_payload = approval.action or {}
    # Never expose raw sensitive values in API responses; mask any fill value.
    safe_payload = copy.deepcopy(action_payload)
    try:
        inner_action = safe_payload.get("action")
        if isinstance(inner_action, dict) and inner_action.get("type") == "fill":
            inner_action["value"] = "***REDACTED***"
    except Exception:  # noqa: BLE001
        pass
    if redact_action:
        safe_payload = redact_value(safe_payload)
    return {
        "id": approval.id,
        "task_id": approval.task_id,
        "action": safe_payload,
        "reason": approval.reason,
        "status": approval.status,
        "resolution_note": approval.resolution_note,
        "created_at": approval.created_at.isoformat() if isinstance(approval.created_at, datetime) else approval.created_at,
        "resolved_at": approval.resolved_at.isoformat() if isinstance(approval.resolved_at, datetime) else approval.resolved_at,
    }


def serialize_task(task: Task, *, include_events: bool = False) -> dict[str, Any]:
    state = copy.deepcopy(task.state or {})
    # Never expose a queued approved action payload (may contain a sensitive fill value).
    state.pop("approved_action", None)
    usage = state.get("usage") or {}
    data: dict[str, Any] = {
        "id": task.id,
        "objective": task.objective,
        "status": task.status,
        "start_url": task.start_url,
        "config": task.config or {},
        "success_criteria": task.success_criteria or [],
        "plan": task.plan or {},
        "state": state,
        "result": task.result,
        "error": task.error,
        "failure_category": task.failure_category,
        "model_provider": task.model_provider,
        "model_name": task.model_name,
        "created_at": task.created_at.isoformat() if isinstance(task.created_at, datetime) else task.created_at,
        "updated_at": task.updated_at.isoformat() if isinstance(task.updated_at, datetime) else task.updated_at,
        "started_at": task.started_at.isoformat() if isinstance(task.started_at, datetime) else task.started_at,
        "completed_at": task.completed_at.isoformat() if isinstance(task.completed_at, datetime) else task.completed_at,
        "usage": usage,
        "iterations": int(state.get("iterations", 0)),
        "saved_results_count": len(state.get("saved_results") or []),
    }
    if include_events:
        data["events"] = []
    return data


def serialize_task_summary(task: Task) -> dict[str, Any]:
    state = task.state or {}
    usage = state.get("usage") or {}
    return {
        "id": task.id,
        "objective": task.objective,
        "status": task.status,
        "start_url": task.start_url,
        "error": task.error,
        "failure_category": task.failure_category,
        "iterations": int(state.get("iterations", 0)),
        "browser_actions": int(state.get("browser_actions", 0)),
        "recovery_attempts": int(state.get("recovery_attempts", 0)),
        "cost_usd": float(usage.get("cost_usd", 0.0)),
        "total_tokens": int(usage.get("total_tokens", 0)),
        "model_name": task.model_name,
        "created_at": task.created_at.isoformat() if isinstance(task.created_at, datetime) else task.created_at,
        "updated_at": task.updated_at.isoformat() if isinstance(task.updated_at, datetime) else task.updated_at,
        "completed_at": task.completed_at.isoformat() if isinstance(task.completed_at, datetime) else task.completed_at,
    }
