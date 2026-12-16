"""Task, event/SSE, artifact and browser-state endpoints."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select

from app.api.schemas import TaskCreateRequest
from app.database.models import ApprovalRequest, HumanInputRequest, Task, TaskEvent
from app.database.session import session_scope
from app.execution.events import serialize_event
from app.execution.metrics import compute_task_metrics
from app.execution.task_manager import (
    TaskManager,
    serialize_approval,
    serialize_human_request,
    serialize_task,
    serialize_task_summary,
)
from app.verification.criteria import CriteriaValidationError

router = APIRouter(tags=["tasks"])


@router.post("/tasks", status_code=201)
async def create_task(request: Request, body: TaskCreateRequest) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            task = await manager.create_task(
                objective=body.objective,
                start_url=body.start_url,
                success_criteria=body.success_criteria,
                config=body.config or {},
                emit=True,
            )
        except CriteriaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        response_data = serialize_task(task)
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.enqueue(task.id)
    return response_data


@router.get("/tasks")
async def list_tasks(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    async with session_scope() as session:
        base = select(Task)
        count_stmt = select(func.count()).select_from(Task)
        if status:
            base = base.where(Task.status == status)
            count_stmt = count_stmt.where(Task.status == status)
        base = base.order_by(Task.created_at.desc()).limit(limit).offset(offset)
        result = await session.execute(base)
        tasks = list(result.scalars().all())
        total = int((await session.execute(count_stmt)).scalar_one())
        return {
            "items": [serialize_task_summary(t) for t in tasks],
            "total": total,
            "limit": limit,
            "offset": offset,
        }


async def _load_task_or_404(session: Any, task_id: str) -> Task:
    task = await session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/tasks/{task_id}")
async def get_task(request: Request, task_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        task = await _load_task_or_404(session, task_id)
        approvals = (
            await session.execute(
                select(ApprovalRequest)
                .where(ApprovalRequest.task_id == task_id)
                .order_by(ApprovalRequest.created_at.desc())
            )
        ).scalars().all()
        human_requests = (
            await session.execute(
                select(HumanInputRequest)
                .where(HumanInputRequest.task_id == task_id)
                .order_by(HumanInputRequest.created_at.desc())
            )
        ).scalars().all()
        settings = request.app.state.settings
        data = serialize_task(task)
        data["metrics"] = compute_task_metrics(task)
        data["approvals"] = [
            serialize_approval(a, encryption_key=settings.app_encryption_key) for a in approvals
        ]
        pending = [a for a in approvals if a.status == "PENDING"]
        data["pending_approval"] = (
            serialize_approval(pending[0], encryption_key=settings.app_encryption_key)
            if pending
            else None
        )
        data["human_requests"] = [serialize_human_request(r) for r in human_requests]
        pending_human = [r for r in human_requests if r.status == "PENDING"]
        data["pending_human_request"] = (
            serialize_human_request(pending_human[0]) if pending_human else None
        )
        return data


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(request: Request, task_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            task = await manager.cancel_task(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        data = serialize_task(task)
    worker = getattr(request.app.state, "worker", None)
    active = False
    if worker is not None and hasattr(worker, "cancel_task"):
        try:
            active = bool(worker.cancel_task(task_id))
        except Exception:  # noqa: BLE001
            active = False
    browser_manager = getattr(request.app.state, "browser_manager", None)
    # Paused/queued tasks have no active coroutine, so close their browser context here.
    if not active and browser_manager is not None:
        try:
            await browser_manager.close_task(task_id)
        except Exception:  # noqa: BLE001
            pass
    return data


@router.post("/tasks/{task_id}/pause")
async def pause_task(request: Request, task_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            task = await manager.request_pause(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return serialize_task(task)


@router.post("/tasks/{task_id}/resume")
async def resume_task(request: Request, task_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    event_bus = request.app.state.event_bus
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        try:
            task = await manager.resume_task(task_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        data = serialize_task(task)
    worker = getattr(request.app.state, "worker", None)
    if worker is not None:
        worker.enqueue(task_id)
    return data


@router.post("/tasks/{task_id}/step")
async def step_task(request: Request, task_id: str) -> dict[str, Any]:
    return await resume_task(request, task_id)


@router.get("/tasks/{task_id}/metrics")
async def task_metrics(task_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        task = await _load_task_or_404(session, task_id)
        return compute_task_metrics(task)


@router.get("/tasks/{task_id}/events")
async def task_events(
    task_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=1000, ge=1, le=5000),
) -> dict[str, Any]:
    async with session_scope() as session:
        await _load_task_or_404(session, task_id)
        events = (
            await session.execute(
                select(TaskEvent)
                .where(TaskEvent.task_id == task_id, TaskEvent.seq > after_seq)
                .order_by(TaskEvent.seq.asc())
                .limit(limit)
            )
        ).scalars().all()
        return {"items": [serialize_event(e) for e in events]}


def _sse_format(event: dict[str, Any]) -> str:
    return (
        f"id: {event.get('seq')}\n"
        f"event: {event.get('type', 'message')}\n"
        f"data: {json.dumps(event, default=str)}\n\n"
    )


@router.get("/tasks/{task_id}/events/stream")
async def stream_task_events(request: Request, task_id: str, after_seq: int = Query(default=0, ge=0)):
    async with session_scope() as session:
        await _load_task_or_404(session, task_id)
    event_bus = request.app.state.event_bus
    queue = event_bus.subscribe(task_id)

    async def event_generator():
        try:
            last_sent = after_seq
            # Subscribe before reading history so no event is missed.
            async with session_scope() as session:
                historical = (
                    await session.execute(
                        select(TaskEvent)
                        .where(TaskEvent.task_id == task_id, TaskEvent.seq > after_seq)
                        .order_by(TaskEvent.seq.asc())
                    )
                ).scalars().all()
                for ev in historical:
                    payload = serialize_event(ev)
                    if payload["seq"] <= last_sent:
                        continue
                    last_sent = payload["seq"]
                    yield _sse_format(payload)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if int(payload.get("seq", 0)) <= last_sent:
                    continue
                last_sent = int(payload.get("seq", last_sent))
                yield _sse_format(payload)
        finally:
            event_bus.unsubscribe(task_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/tasks/{task_id}/browser")
async def browser_state(task_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        await _load_task_or_404(session, task_id)
        events = (
            await session.execute(
                select(TaskEvent)
                .where(
                    TaskEvent.task_id == task_id,
                    TaskEvent.type.in_(["observation", "verification"]),
                )
                .order_by(TaskEvent.seq.desc())
                .limit(20)
            )
        ).scalars().all()
        for ev in events:
            data = ev.data or {}
            if ev.type == "observation":
                return {"observation": data, "iteration": ev.iteration, "created_at": ev.created_at.isoformat() if ev.created_at else None}
            post = data.get("post_observation")
            if post:
                return {
                    "observation": post,
                    "iteration": ev.iteration,
                    "created_at": ev.created_at.isoformat() if ev.created_at else None,
                }
    return {"observation": None}


@router.get("/tasks/{task_id}/artifacts/{file_path:path}")
async def task_artifact(request: Request, task_id: str, file_path: str):
    settings = request.app.state.settings
    base = (settings.artifacts_path / task_id).resolve()
    candidate = (base / file_path).resolve()
    if not candidate.is_relative_to(base) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    media_type = "image/png" if candidate.suffix.lower() == ".png" else None
    return FileResponse(candidate, media_type=media_type)


@router.get("/tasks/{task_id}/approvals")
async def task_approvals(request: Request, task_id: str) -> dict[str, Any]:
    settings = request.app.state.settings
    async with session_scope() as session:
        await _load_task_or_404(session, task_id)
        approvals = (
            await session.execute(
                select(ApprovalRequest)
                .where(ApprovalRequest.task_id == task_id)
                .order_by(ApprovalRequest.created_at.desc())
            )
        ).scalars().all()
        return {
            "items": [
                serialize_approval(a, encryption_key=settings.app_encryption_key)
                for a in approvals
            ]
        }
