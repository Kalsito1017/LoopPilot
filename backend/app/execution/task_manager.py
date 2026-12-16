"""Task lifecycle: creation, cancellation, approval resolution."""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.decider import validate_action
from app.agents.errors import AgentOutputError
from app.agents.state import initial_state, normalize_state
from app.browser.policy import PolicyEngine
from app.config.crypto import decrypt_payload, encrypt_payload
from app.database.models import ApprovalRequest, HumanInputRequest, Task, new_id, now_utc
from app.domain import ApprovalStatus, EventType, HumanRequestStatus, TaskStatus
from app.execution.events import EventBus, add_event, serialize_event
from app.verification.criteria import CriteriaValidationError, validate_criteria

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
        state["pending_human_request"] = None
        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CANCELLED)
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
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

        human_result = await self.session.execute(
            select(HumanInputRequest).where(
                HumanInputRequest.task_id == task_id,
                HumanInputRequest.status == str(HumanRequestStatus.PENDING),
            )
        )
        for human_request in human_result.scalars().all():
            human_request.status = str(HumanRequestStatus.CANCELLED)
            human_request.resolved_at = now_utc()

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

    @staticmethod
    def _normalize_edited_plan(raw_steps: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_steps, list) or not raw_steps:
            raise CriteriaValidationError("edited_plan must be a non-empty list of steps")
        steps: list[dict[str, Any]] = []
        for item in raw_steps[:20]:
            if isinstance(item, str):
                description = item.strip()
            elif isinstance(item, dict):
                description = str(item.get("description") or "").strip()
            else:
                continue
            if description:
                steps.append({"index": len(steps) + 1, "description": description})
        if not steps:
            raise CriteriaValidationError("edited_plan contained no valid step descriptions")
        return steps

    async def resolve_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        note: str | None = None,
        edited_plan: list[Any] | None = None,
        edited_criteria: list[dict[str, Any]] | None = None,
        edited_action: dict[str, Any] | None = None,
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
        if decision_norm not in {"approve", "approved", "reject", "rejected"}:
            raise ValueError("decision must be 'approve' or 'reject'")
        approve = decision_norm in {"approve", "approved"}
        new_status = str(ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED)
        kind = str(getattr(approval, "kind", "action") or "action")
        resolved_at = now_utc()
        iteration = int(state.get("iterations", 0))

        if kind == "plan":
            return await self._resolve_plan_approval(
                approval=approval,
                task=task,
                state=state,
                pending=pending,
                approve=approve,
                new_status=new_status,
                note=note,
                edited_plan=edited_plan,
                edited_criteria=edited_criteria,
                resolved_at=resolved_at,
                iteration=iteration,
            )

        edited_payload = None
        pending_action = pending.get("action")
        if approve and edited_action is not None:
            try:
                payload = decrypt_payload(approval.action or {}, self.settings.app_encryption_key)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Could not decrypt approval payload: {exc}") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("action"), dict):
                raise ValueError("Approval payload is missing the action to edit")
            original = payload["action"]
            edited_raw = {k: v for k, v in edited_action.items() if v is not None}
            if "type" not in edited_raw and original.get("type"):
                edited_raw["type"] = original.get("type")
            try:
                cleaned = validate_action(edited_raw)
            except AgentOutputError as exc:
                raise ValueError(f"Invalid edited action: {exc.message}") from exc
            if cleaned["type"] != original.get("type"):
                raise ValueError("Edited action must keep the same action type")
            if cleaned["type"] == "fill":
                if cleaned.get("ref") != original.get("ref"):
                    raise ValueError("Edited fill action must keep the same element reference")
            elif cleaned["type"] == "navigate":
                policy = PolicyEngine(
                    allowed_domains=self.settings.allowed_domain_list,
                    sensitive_patterns=self.settings.sensitive_pattern_list,
                    approval_required_enabled=self.settings.approval_required_enabled,
                )
                if not policy.is_url_allowed(cleaned.get("url", "")):
                    raise ValueError("Edited navigate URL is not permitted by the domain allowlist")
            else:
                raise ValueError("Only fill value or navigate URL may be edited for action approvals")
            payload["action"] = cleaned
            approval.action = encrypt_payload(payload, self.settings.app_encryption_key)
            edited_payload = {
                "type": cleaned["type"],
                "value_edited": True,
            }

        if approve:
            state["approved_approval_id"] = approval.id
            state["approved_action"] = None
            state["rejection_context"] = None
            state["step_executed_since_resume"] = False
        else:
            state["approved_approval_id"] = None
            state["approved_action"] = None
            state["needs_replan"] = True
            state["step_executed_since_resume"] = False
            state["rejection_context"] = {
                "approval_id": approval.id,
                "action": pending_action,
                "reason": approval.reason,
                "note": note,
                "decision": "REJECTED",
            }

        approval.status = new_status
        approval.resolution_note = note
        approval.resolved_at = resolved_at
        state["pending_approval"] = None
        history = list(state.get("approval_history") or [])
        history.append(
            {
                "approval_id": approval.id,
                "kind": "action",
                "decision": new_status,
                "action": pending_action,
                "edited_action": edited_payload,
                "reason": approval.reason,
                "note": note,
                "resolved_at": resolved_at.isoformat(),
            }
        )
        state["approval_history"] = history

        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CREATED)  # queued for resumption
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
        task.error = None
        task.updated_at = resolved_at

        resolved_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.APPROVAL_RESOLVED),
            iteration=iteration,
            message=f"Human {new_status.lower()} action",
            data={
                "approval_id": approval.id,
                "kind": "action",
                "decision": new_status,
                "note": note,
                "action": pending_action,
                "edited_action": edited_payload,
            },
        )
        status_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.STATUS),
            iteration=iteration,
            message="Task resumed after human decision",
            data={"status": str(TaskStatus.CREATED), "approval_id": approval.id},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(resolved_event))
            await self.event_bus.publish(task.id, serialize_event(status_event))
        return approval, task

    async def _resolve_plan_approval(
        self,
        *,
        approval: ApprovalRequest,
        task: Task,
        state: dict[str, Any],
        pending: dict[str, Any],
        approve: bool,
        new_status: str,
        note: str | None,
        edited_plan: list[Any] | None,
        edited_criteria: list[dict[str, Any]] | None,
        resolved_at: Any,
        iteration: int,
    ) -> tuple[ApprovalRequest, Task]:
        approval.status = new_status
        approval.resolution_note = note
        approval.resolved_at = resolved_at
        state["pending_approval"] = None
        state["step_executed_since_resume"] = False
        history = list(state.get("approval_history") or [])

        if approve:
            try:
                payload = decrypt_payload(approval.action or {}, self.settings.app_encryption_key)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Could not decrypt plan approval payload: {exc}") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("plan"), dict):
                raise ValueError("Plan approval payload is malformed")
            base_plan = copy.deepcopy(payload["plan"])
            base_criteria = payload.get("criteria") or task.success_criteria or []
            steps = self._normalize_edited_plan(edited_plan) if edited_plan is not None else list(base_plan.get("steps") or [])
            if not steps:
                raise CriteriaValidationError("Plan must contain at least one step")
            criteria = validate_criteria(edited_criteria) if edited_criteria is not None else validate_criteria(base_criteria)
            revision = int(base_plan.get("revision", (state.get("plan") or {}).get("revision", 0)) or 0)
            plan = {"steps": steps, "revision": revision}
            task.plan = copy.deepcopy(plan)
            task.success_criteria = copy.deepcopy(criteria)
            state["plan"] = plan
            state["success_criteria"] = criteria
            state["plan_approved_revision"] = revision
            state["needs_replan"] = False
            state["rejection_context"] = None
            history.append(
                {
                    "approval_id": approval.id,
                    "kind": "plan",
                    "decision": new_status,
                    "plan_steps": len(steps),
                    "criteria_count": len(criteria),
                    "edited_plan": edited_plan is not None,
                    "edited_criteria": edited_criteria is not None,
                    "reason": approval.reason,
                    "note": note,
                    "resolved_at": resolved_at.isoformat(),
                }
            )
            state["approval_history"] = history
            task.state = copy.deepcopy(state)
            task.status = str(TaskStatus.CREATED)
            task.claimed_by = None
            task.heartbeat_at = None
            task.lease_expires_at = None
            task.error = None
            task.updated_at = resolved_at
            resolved_event = await add_event(
                self.session,
                task_id=task.id,
                event_type=str(EventType.APPROVAL_RESOLVED),
                iteration=iteration,
                message="Human approved plan",
                data={
                    "approval_id": approval.id,
                    "kind": "plan",
                    "decision": new_status,
                    "note": note,
                    "plan": plan,
                    "criteria": criteria,
                    "edited_plan": edited_plan is not None,
                    "edited_criteria": edited_criteria is not None,
                },
            )
            status_event = await add_event(
                self.session,
                task_id=task.id,
                event_type=str(EventType.STATUS),
                iteration=iteration,
                message="Task resumed after plan approval",
                data={"status": str(TaskStatus.CREATED), "approval_id": approval.id},
            )
            await self.session.commit()
            if self.event_bus is not None:
                await self.event_bus.publish(task.id, serialize_event(resolved_event))
                await self.event_bus.publish(task.id, serialize_event(status_event))
            return approval, task

        # Reject plan approval: stop the task without executing any actions.
        error = f"Plan rejected by human: {note}" if note else "Plan rejected by human"
        history.append(
            {
                "approval_id": approval.id,
                "kind": "plan",
                "decision": new_status,
                "reason": approval.reason,
                "note": note,
                "resolved_at": resolved_at.isoformat(),
            }
        )
        state["approval_history"] = history
        state["final_result"] = {
            "status": str(TaskStatus.FAILED),
            "reason": "plan_rejected",
            "error": error,
        }
        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.FAILED)
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
        task.error = error
        task.failure_category = None
        task.completed_at = resolved_at
        task.updated_at = resolved_at
        resolved_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.APPROVAL_RESOLVED),
            iteration=iteration,
            message="Human rejected plan",
            data={
                "approval_id": approval.id,
                "kind": "plan",
                "decision": new_status,
                "note": note,
            },
        )
        final_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.FINAL),
            iteration=iteration,
            message=error,
            data=state["final_result"],
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(resolved_event))
            await self.event_bus.publish(task.id, serialize_event(final_event))
        return approval, task

    async def resolve_human_request(
        self, request_id: str, *, guidance: str
    ) -> tuple[HumanInputRequest, Task]:
        guidance = (guidance or "").strip()
        if not guidance:
            raise ValueError("guidance must be non-empty")
        request = await self.session.get(HumanInputRequest, request_id)
        if request is None:
            raise KeyError(request_id)
        if request.status != str(HumanRequestStatus.PENDING):
            raise ValueError("Human input request has already been resolved")
        task = await self.session.get(Task, request.task_id)
        if task is None:
            raise KeyError(request.task_id)
        if task.status in TERMINAL:
            raise ValueError(f"Task is already terminal ({task.status})")
        state = normalize_state(task.state, start_url=task.start_url)
        pending = state.get("pending_human_request")
        if task.status != str(TaskStatus.NEEDS_HUMAN) or not pending or pending.get("id") != request.id:
            raise ValueError("Task is not awaiting this human input request")

        resolved_at = now_utc()
        request.status = str(HumanRequestStatus.RESOLVED)
        request.guidance = guidance
        request.resolved_at = resolved_at
        state["pending_human_request"] = None
        guidance_list = list(state.get("human_guidance") or [])
        guidance_list.append(
            {
                "request_id": request.id,
                "reason": request.reason,
                "guidance": guidance,
                "resolved_at": resolved_at.isoformat(),
            }
        )
        state["human_guidance"] = guidance_list
        state["needs_replan"] = True
        state["step_executed_since_resume"] = False

        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CREATED)  # queued for resumption
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
        task.error = None
        task.failure_category = None
        task.updated_at = resolved_at

        resolved_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.HUMAN_INPUT_RESOLVED),
            iteration=int(state.get("iterations", 0)),
            message="Human guidance received; resuming task",
            data={
                "request_id": request.id,
                "guidance": guidance,
                "reason": request.reason,
            },
        )
        status_event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.STATUS),
            iteration=int(state.get("iterations", 0)),
            message="Task resumed after human guidance",
            data={"status": str(TaskStatus.CREATED), "request_id": request.id},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(resolved_event))
            await self.event_bus.publish(task.id, serialize_event(status_event))
        return request, task

    async def request_pause(self, task_id: str) -> Task | None:
        task = await self.session.get(Task, task_id)
        if task is None:
            return None
        if task.status in TERMINAL:
            raise ValueError(f"Task is already terminal ({task.status})")
        if task.status == str(TaskStatus.NEEDS_HUMAN):
            raise ValueError("Task is already paused or waiting for human input")
        state = normalize_state(task.state, start_url=task.start_url)
        now = now_utc()
        if task.status == str(TaskStatus.CREATED):
            state["manual_pause"] = True
            state["pause_requested"] = False
            state["paused_at"] = now.isoformat()
            task.state = copy.deepcopy(state)
            task.status = str(TaskStatus.NEEDS_HUMAN)
            task.claimed_by = None
            task.heartbeat_at = None
            task.lease_expires_at = None
            task.error = "Paused by operator"
            task.updated_at = now
            event = await add_event(
                self.session,
                task_id=task.id,
                event_type=str(EventType.CHECKPOINT),
                iteration=int(state.get("iterations", 0)),
                message="Task paused by operator",
                data={
                    "status": str(TaskStatus.NEEDS_HUMAN),
                    "reason": "manual_pause",
                    "iteration": int(state.get("iterations", 0)),
                },
            )
            await self.session.commit()
            if self.event_bus is not None:
                await self.event_bus.publish(task.id, serialize_event(event))
            return task
        # Active task: cooperative pause at the next iteration boundary.
        state["pause_requested"] = True
        task.state = copy.deepcopy(state)
        task.updated_at = now
        event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.CHECKPOINT),
            iteration=int(state.get("iterations", 0)),
            message="Pause requested; will pause after the current iteration",
            data={"reason": "pause_requested", "iteration": int(state.get("iterations", 0))},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(event))
        return task

    async def resume_task(self, task_id: str) -> Task | None:
        task = await self.session.get(Task, task_id)
        if task is None:
            return None
        if task.status != str(TaskStatus.NEEDS_HUMAN):
            raise ValueError("Task is not paused in a resumable state")
        state = normalize_state(task.state, start_url=task.start_url)
        if state.get("pending_approval") or state.get("pending_human_request"):
            raise ValueError(
                "Task is waiting for an approval or human input request; resolve that request instead"
            )
        if not (state.get("manual_pause") or state.get("step_pause")):
            raise ValueError("Task is not paused for manual or step resume")
        now = now_utc()
        state["manual_pause"] = False
        state["step_pause"] = None
        state["pause_requested"] = False
        state["step_executed_since_resume"] = False
        task.state = copy.deepcopy(state)
        task.status = str(TaskStatus.CREATED)
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
        task.error = None
        task.failure_category = None
        task.updated_at = now
        event = await add_event(
            self.session,
            task_id=task.id,
            event_type=str(EventType.STATUS),
            iteration=int(state.get("iterations", 0)),
            message="Task resumed by operator",
            data={"status": str(TaskStatus.CREATED), "reason": "resume"},
        )
        await self.session.commit()
        if self.event_bus is not None:
            await self.event_bus.publish(task.id, serialize_event(event))
        return task



def serialize_human_request(request: HumanInputRequest) -> dict[str, Any]:
    from app.config.redaction import redact_value

    return {
        "id": request.id,
        "task_id": request.task_id,
        "reason": request.reason,
        "context": redact_value(request.context or {}),
        "status": request.status,
        "guidance": request.guidance,
        "created_at": request.created_at.isoformat() if isinstance(request.created_at, datetime) else request.created_at,
        "resolved_at": request.resolved_at.isoformat() if isinstance(request.resolved_at, datetime) else request.resolved_at,
    }


def serialize_approval(
    approval: ApprovalRequest, *, redact_action: bool = True, encryption_key: str = ""
) -> dict[str, Any]:
    from app.config.crypto import PayloadEncryptionError, decrypt_payload
    from app.config.redaction import redact_value

    try:
        action_payload = decrypt_payload(approval.action or {}, encryption_key)
        if not isinstance(action_payload, dict):
            action_payload = {"value": action_payload}
    except PayloadEncryptionError as exc:
        action_payload = {"error": str(exc)}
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
        "kind": getattr(approval, "kind", "action") or "action",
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
