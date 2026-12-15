"""Task event persistence + in-process pub/sub for SSE live traces."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import TaskEvent


def serialize_event(event: TaskEvent) -> dict[str, Any]:
    created = event.created_at
    return {
        "id": event.id,
        "task_id": event.task_id,
        "seq": event.seq,
        "type": event.type,
        "iteration": event.iteration,
        "message": event.message,
        "data": event.data or {},
        "created_at": created.isoformat() if isinstance(created, datetime) else created,
    }


async def add_event(
    session: AsyncSession,
    *,
    task_id: str,
    event_type: str,
    iteration: int | None = None,
    message: str | None = None,
    data: dict[str, Any] | None = None,
) -> TaskEvent:
    result = await session.execute(
        select(func.coalesce(func.max(TaskEvent.seq), 0)).where(TaskEvent.task_id == task_id)
    )
    next_seq = int(result.scalar_one() or 0) + 1
    event = TaskEvent(
        task_id=task_id,
        seq=next_seq,
        type=event_type,
        iteration=iteration,
        message=message,
        data=data or {},
    )
    session.add(event)
    await session.flush()
    return event


class EventBus:
    """Fan-out task events to connected SSE clients."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def subscribe(self, task_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._subscribers.setdefault(task_id, set()).add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subscribers = self._subscribers.get(task_id)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(task_id, None)

    async def publish(self, task_id: str, event: dict[str, Any]) -> None:
        subscribers = list(self._subscribers.get(task_id, set()))
        for queue in subscribers:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    pass
