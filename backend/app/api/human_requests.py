"""Endpoints for human input requests raised by request_human actions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select

from app.api.schemas import HumanRequestResolveRequest
from app.database.models import HumanInputRequest, Task
from app.database.session import session_scope
from app.execution.task_manager import (
    TaskManager,
    serialize_human_request,
    serialize_task,
)

router = APIRouter(tags=["human-requests"])


@router.get("/human-requests")
async def list_human_requests(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    async with session_scope() as session:
        stmt = select(HumanInputRequest).order_by(HumanInputRequest.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(HumanInputRequest.status == status)
        requests = (await session.execute(stmt)).scalars().all()
        return {"items": [serialize_human_request(r) for r in requests]}


@router.get("/tasks/{task_id}/human-requests")
async def task_human_requests(task_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        task = await session.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        requests = (
            await session.execute(
                select(HumanInputRequest)
                .where(HumanInputRequest.task_id == task_id)
                .order_by(HumanInputRequest.created_at.desc())
            )
        ).scalars().all()
        return {"items": [serialize_human_request(r) for r in requests]}


@router.post("/human-requests/{request_id}/resolve")
async def resolve_human_request(
    request: Request, request_id: str, body: HumanRequestResolveRequest
) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            human_request, task = await manager.resolve_human_request(
                request_id, guidance=body.guidance
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Human input request or task not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        data = {
            "request": serialize_human_request(human_request),
            "task": serialize_task(task),
        }
        task_id = task.id
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.enqueue(task_id)
    return data
