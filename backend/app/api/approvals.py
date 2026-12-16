"""Approval endpoints for human authorization checkpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select

from app.api.schemas import ApprovalResolveRequest
from app.database.models import ApprovalRequest
from app.database.session import session_scope
from app.domain import ApprovalStatus, TaskStatus
from app.execution.task_manager import TaskManager, serialize_approval, serialize_task
from app.verification.criteria import CriteriaValidationError

router = APIRouter(tags=["approvals"])


@router.get("/approvals")
async def list_approvals(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    settings = request.app.state.settings
    async with session_scope() as session:
        stmt = select(ApprovalRequest).order_by(ApprovalRequest.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(ApprovalRequest.status == status)
        approvals = (await session.execute(stmt)).scalars().all()
        return {
            "items": [
                serialize_approval(a, encryption_key=settings.app_encryption_key)
                for a in approvals
            ]
        }


@router.post("/approvals/{approval_id}/resolve")
async def resolve_approval(request: Request, approval_id: str, body: ApprovalResolveRequest) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            approval, task = await manager.resolve_approval(
                approval_id,
                decision=body.decision,
                note=body.note,
                edited_plan=body.edited_plan,
                edited_criteria=body.edited_criteria,
                edited_action=body.edited_action,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Approval request or task not found") from exc
        except CriteriaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        data = {
            "approval": serialize_approval(approval, encryption_key=settings.app_encryption_key),
            "task": serialize_task(task),
        }
        task_id = task.id
        should_enqueue = task.status == str(TaskStatus.CREATED)
    worker = getattr(request.app.state, "worker", None)
    if worker is not None and should_enqueue:
        worker.enqueue(task_id)
    if task.status in {str(TaskStatus.FAILED), str(TaskStatus.CANCELLED), str(TaskStatus.COMPLETED)}:
        browser_manager = getattr(request.app.state, "browser_manager", None)
        if browser_manager is not None:
            try:
                await browser_manager.close_task(task_id)
            except Exception:  # noqa: BLE001
                pass
    return data


@router.get("/approval-status")
async def approval_status_counts() -> dict[str, int]:
    async with session_scope() as session:
        rows = (await session.execute(select(ApprovalRequest))).scalars().all()
        counts = {s.value: 0 for s in ApprovalStatus}
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        return counts
