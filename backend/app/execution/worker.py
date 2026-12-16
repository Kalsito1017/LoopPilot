"""Background task worker: concurrent consumer loops with DB leases, heartbeats and crash recovery."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select, update

from app.agents.memory import append_failure
from app.agents.orchestrator import Orchestrator
from app.agents.state import normalize_state
from app.browser.controller import BrowserManager
from app.config.logging import get_logger
from app.database.models import Task, now_utc
from app.database.session import session_scope
from app.domain import EventType, FailureCategory, TaskStatus, VerificationOutcome
from app.execution.events import EventBus, add_event, serialize_event
from app.models.openai_compatible import provider_from_settings
from app.models.provider import LLMProvider

logger = get_logger(__name__)

ACTIVE_STATUSES = {
    str(TaskStatus.PLANNING),
    str(TaskStatus.RUNNING),
    str(TaskStatus.VERIFYING),
}


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class TaskWorker:
    def __init__(
        self,
        *,
        settings: Any,
        browser_manager: BrowserManager,
        event_bus: EventBus,
        provider: LLMProvider | None = None,
        provider_factory: Callable[[], LLMProvider] | None = None,
        concurrency: int | None = None,
    ) -> None:
        self.settings = settings
        self.browser_manager = browser_manager
        self.event_bus = event_bus
        self._provider = provider or (provider_factory() if provider_factory else provider_from_settings(settings))
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.concurrency = max(
            1,
            int(
                concurrency
                if concurrency is not None
                else getattr(settings, "effective_worker_concurrency", 1)
            ),
        )
        self.lease_seconds = max(
            1.0, float(getattr(settings, "worker_lease_seconds", 60.0) or 60.0)
        )
        self.poll_interval = max(
            0.05, float(getattr(settings, "worker_poll_interval_seconds", 1.0) or 1.0)
        )
        self.worker_id = f"worker-{uuid.uuid4().hex[:10]}"
        self._loop_tasks: list[asyncio.Task[None]] = []
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._heartbeats: dict[str, asyncio.Task[None]] = {}
        self._stopping = False
        self._last_recovery_check = 0.0

    @property
    def provider(self) -> LLMProvider:
        return self._provider

    def enqueue(self, task_id: str) -> None:
        self.queue.put_nowait(task_id)

    def cancel_task(self, task_id: str) -> bool:
        """Request immediate cancellation of an actively running task coroutine."""
        child = self._active_tasks.get(task_id)
        if child is not None and not child.done():
            child.cancel()
            logger.info("worker_task_cancel_requested", extra={"task_id": task_id})
            return True
        return False

    # --- lifecycle ----------------------------------------------------------
    async def start(self) -> None:
        if any(not t.done() for t in self._loop_tasks):
            return
        self._stopping = False
        await self.recover_interrupted_tasks()
        await self.requeue_pending_tasks()
        self._loop_tasks = [
            asyncio.create_task(self._consumer_loop(index), name=f"looppilot-worker-{index}")
            for index in range(self.concurrency)
        ]

    async def stop(self) -> None:
        self._stopping = True
        active_ids = list(self._active_tasks.keys())
        for child in list(self._active_tasks.values()):
            if not child.done():
                child.cancel()
        if self._active_tasks:
            await asyncio.gather(*list(self._active_tasks.values()), return_exceptions=True)
        for loop_task in self._loop_tasks:
            if not loop_task.done():
                loop_task.cancel()
        if self._loop_tasks:
            await asyncio.gather(*self._loop_tasks, return_exceptions=True)
        self._loop_tasks = []
        for heartbeat in list(self._heartbeats.values()):
            if not heartbeat.done():
                heartbeat.cancel()
        if self._heartbeats:
            await asyncio.gather(*list(self._heartbeats.values()), return_exceptions=True)
        self._heartbeats.clear()
        for task_id in active_ids:
            await self._mark_interrupted_safe(task_id, "Worker shutdown interrupted task")
        self._active_tasks.clear()
        try:
            await self._provider.aclose()
        except Exception:  # noqa: BLE001
            pass

    async def requeue_pending_tasks(self) -> None:
        try:
            async with session_scope() as session:
                result = await session.execute(
                    select(Task.id).where(
                        Task.status == str(TaskStatus.CREATED), Task.claimed_by.is_(None)
                    )
                )
                for task_id in result.scalars().all():
                    self.enqueue(task_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("requeue_pending_failed", extra={"error": str(exc)[:200]})

    async def recover_interrupted_tasks(self) -> None:
        """Recover tasks with expired/missing leases without touching live workers' tasks."""
        self._last_recovery_check = time.monotonic()
        now = now_utc()
        stale_ids: list[str] = []
        try:
            async with session_scope() as session:
                active_tasks = (
                    await session.execute(select(Task).where(Task.status.in_(ACTIVE_STATUSES)))
                ).scalars().all()
                for task in active_tasks:
                    lease = _as_utc(task.lease_expires_at)
                    if lease is None or lease <= now:
                        stale_ids.append(task.id)
                claimed_created = (
                    await session.execute(
                        select(Task).where(
                            Task.status == str(TaskStatus.CREATED), Task.claimed_by.is_not(None)
                        )
                    )
                ).scalars().all()
                for task in claimed_created:
                    lease = _as_utc(task.lease_expires_at)
                    if lease is None or lease <= now:
                        task.claimed_by = None
                        task.heartbeat_at = None
                        task.lease_expires_at = None
                        task.updated_at = now
                await session.commit()
            for task_id in stale_ids:
                await self._mark_interrupted_safe(
                    task_id, "Task interrupted by server restart before completion"
                )
            if stale_ids:
                logger.warning(
                    "recovered_interrupted_tasks",
                    extra={"count": len(stale_ids), "task_ids": stale_ids},
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("recover_interrupted_failed", extra={"error": str(exc)[:200]})

    async def _maybe_recover(self) -> None:
        if time.monotonic() - self._last_recovery_check >= max(5.0, self.lease_seconds):
            await self.recover_interrupted_tasks()

    # --- leases -------------------------------------------------------------
    async def _claim_specific(self, task_id: str) -> bool:
        now = now_utc()
        lease_until = now + timedelta(seconds=self.lease_seconds)
        try:
            async with session_scope() as session:
                result = await session.execute(
                    update(Task)
                    .where(
                        Task.id == task_id,
                        Task.status == str(TaskStatus.CREATED),
                        Task.claimed_by.is_(None),
                    )
                    .values(
                        claimed_by=self.worker_id,
                        heartbeat_at=now,
                        lease_expires_at=lease_until,
                    )
                )
                await session.commit()
                return int(getattr(result, "rowcount", 0) or 0) == 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "claim_task_failed", extra={"task_id": task_id, "error": str(exc)[:200]}
            )
            return False

    async def _claim_next_unclaimed(self) -> str | None:
        try:
            async with session_scope() as session:
                ids = (
                    await session.execute(
                        select(Task.id)
                        .where(
                            Task.status == str(TaskStatus.CREATED),
                            Task.claimed_by.is_(None),
                        )
                        .order_by(Task.created_at.asc())
                        .limit(20)
                    )
                ).scalars().all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("claim_poll_failed", extra={"error": str(exc)[:200]})
            return None
        for candidate in ids:
            if await self._claim_specific(candidate):
                logger.info("worker_claimed_task", extra={"task_id": candidate, "worker_id": self.worker_id})
                return candidate
        return None

    async def _release_claim(self, task_id: str) -> None:
        try:
            async with session_scope() as session:
                await session.execute(
                    update(Task)
                    .where(Task.id == task_id, Task.claimed_by == self.worker_id)
                    .values(claimed_by=None, heartbeat_at=None, lease_expires_at=None)
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "release_claim_failed", extra={"task_id": task_id, "error": str(exc)[:200]}
            )

    async def _heartbeat_loop(self, task_id: str, child: asyncio.Task[None]) -> None:
        interval = max(0.2, min(self.lease_seconds / 3.0, 10.0))
        while not child.done():
            try:
                await asyncio.sleep(interval)
                if child.done():
                    break
                now = now_utc()
                async with session_scope() as session:
                    await session.execute(
                        update(Task)
                        .where(Task.id == task_id, Task.claimed_by == self.worker_id)
                        .values(
                            heartbeat_at=now,
                            lease_expires_at=now + timedelta(seconds=self.lease_seconds),
                        )
                    )
                    await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "heartbeat_failed", extra={"task_id": task_id, "error": str(exc)[:200]}
                )

    # --- consumer loops -----------------------------------------------------
    async def _consumer_loop(self, index: int) -> None:
        while not self._stopping:
            task_id: str | None = None
            from_queue = False
            try:
                task_id = await asyncio.wait_for(self.queue.get(), timeout=self.poll_interval)
                from_queue = True
            except asyncio.TimeoutError:
                task_id = None
            except asyncio.CancelledError:
                raise
            claimed = False
            if task_id is not None:
                claimed = await self._claim_specific(task_id)
                if not claimed:
                    self.queue.task_done()
                    task_id = None
            if not claimed:
                task_id = await self._claim_next_unclaimed()
                if task_id is None:
                    await self._maybe_recover()
                    await asyncio.sleep(min(0.2, self.poll_interval))
                    continue
            assert task_id is not None
            try:
                await self._execute_claimed(task_id)
            finally:
                if from_queue and claimed:
                    self.queue.task_done()

    async def _execute_claimed(self, task_id: str) -> None:
        child = asyncio.create_task(self._execute_task(task_id), name=f"task-{task_id}")
        self._active_tasks[task_id] = child
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(task_id, child), name=f"heartbeat-{task_id}"
        )
        self._heartbeats[task_id] = heartbeat
        try:
            await child
        except asyncio.CancelledError:
            logger.info(
                "worker_task_cancelled",
                extra={"task_id": task_id, "stopping": self._stopping},
            )
        except Exception:  # noqa: BLE001
            logger.exception("worker_task_failed", extra={"task_id": task_id})
        finally:
            if not heartbeat.done():
                heartbeat.cancel()
            try:
                await heartbeat
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._heartbeats.pop(task_id, None)
            self._active_tasks.pop(task_id, None)
            await self._release_claim(task_id)

    async def _execute_task(self, task_id: str) -> None:
        async with session_scope() as session:
            orchestrator = Orchestrator(
                settings=self.settings,
                session=session,
                provider=self._provider,
                browser_manager=self.browser_manager,
                event_bus=self.event_bus,
            )
            await orchestrator.run_task(task_id)

    async def _mark_interrupted_safe(self, task_id: str, reason: str) -> None:
        try:
            async with session_scope() as session:
                task = await session.get(Task, task_id)
                if task is None or task.status not in ACTIVE_STATUSES:
                    return
                state = normalize_state(task.state, start_url=task.start_url)
                now = now_utc()
                task.status = str(TaskStatus.FAILED)
                task.failure_category = str(FailureCategory.INTERNAL_ERROR)
                task.error = reason
                task.claimed_by = None
                task.heartbeat_at = None
                task.lease_expires_at = None
                task.completed_at = now
                task.updated_at = now
                state["final_result"] = {
                    "status": str(TaskStatus.FAILED),
                    "failure_category": str(FailureCategory.INTERNAL_ERROR),
                    "error": reason,
                }
                append_failure(
                    state,
                    {
                        "iteration": int(state.get("iterations", 0)),
                        "category": str(FailureCategory.INTERNAL_ERROR),
                        "outcome": str(VerificationOutcome.PERMANENT_FAILURE),
                        "message": reason,
                    },
                )
                task.state = state
                failure_event = await add_event(
                    session,
                    task_id=task.id,
                    event_type=str(EventType.FAILURE),
                    iteration=int(state.get("iterations", 0)),
                    message=reason,
                    data={
                        "category": str(FailureCategory.INTERNAL_ERROR),
                        "outcome": str(VerificationOutcome.PERMANENT_FAILURE),
                        "message": reason,
                    },
                )
                final_event = await add_event(
                    session,
                    task_id=task.id,
                    event_type=str(EventType.FINAL),
                    iteration=int(state.get("iterations", 0)),
                    message=reason,
                    data=state["final_result"],
                )
                await session.commit()
                await self.event_bus.publish(task.id, serialize_event(failure_event))
                await self.event_bus.publish(task.id, serialize_event(final_event))
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "mark_interrupted_failed",
                extra={"task_id": task_id, "error": str(exc)[:200]},
            )
