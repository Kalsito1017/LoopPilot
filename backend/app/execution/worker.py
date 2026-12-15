"""Background task worker: processes queued task IDs sequentially."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from sqlalchemy import select

from app.agents.orchestrator import Orchestrator
from app.browser.controller import BrowserManager
from app.config.logging import get_logger
from app.database.models import Task
from app.database.session import session_scope
from app.domain import TaskStatus
from app.execution.events import EventBus
from app.models.provider import LLMProvider
from app.models.openai_compatible import provider_from_settings

logger = get_logger(__name__)


class TaskWorker:
    def __init__(
        self,
        *,
        settings: Any,
        browser_manager: BrowserManager,
        event_bus: EventBus,
        provider: LLMProvider | None = None,
        provider_factory: Callable[[], LLMProvider] | None = None,
    ) -> None:
        self.settings = settings
        self.browser_manager = browser_manager
        self.event_bus = event_bus
        self._provider = provider or (provider_factory() if provider_factory else provider_from_settings(settings))
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self._loop_task: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def provider(self) -> LLMProvider:
        return self._provider

    def enqueue(self, task_id: str) -> None:
        self.queue.put_nowait(task_id)

    async def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stopping = False
        await self.requeue_pending_tasks()
        self._loop_task = asyncio.create_task(self._run_loop(), name="looppilot-worker")

    async def requeue_pending_tasks(self) -> None:
        try:
            async with session_scope() as session:
                result = await session.execute(
                    select(Task.id).where(Task.status == str(TaskStatus.CREATED))
                )
                for task_id in result.scalars().all():
                    self.enqueue(task_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("requeue_pending_failed", extra={"error": str(exc)[:200]})

    async def stop(self) -> None:
        self._stopping = True
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None
        try:
            await self._provider.aclose()
        except Exception:  # noqa: BLE001
            pass

    async def _run_loop(self) -> None:
        while not self._stopping:
            try:
                task_id = await self.queue.get()
            except asyncio.CancelledError:
                raise
            try:
                async with session_scope() as session:
                    orchestrator = Orchestrator(
                        settings=self.settings,
                        session=session,
                        provider=self._provider,
                        browser_manager=self.browser_manager,
                        event_bus=self.event_bus,
                    )
                    await orchestrator.run_task(task_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("worker_task_failed", extra={"task_id": task_id})
            finally:
                self.queue.task_done()
