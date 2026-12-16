"""Worker lifecycle tests: crash recovery, mid-step cancellation, graceful shutdown."""

from __future__ import annotations

import asyncio

import pytest
from app.agents.state import initial_state
from app.database.models import Task, TaskEvent, new_id
from app.database.session import session_scope
from app.execution.task_manager import TaskManager
from app.execution.worker import TaskWorker
from app.models.provider import LLMProvider, LLMResponse, LLMUsage
from sqlalchemy import select


class BlockingProvider(LLMProvider):
    name = "blocking"
    model = "blocking-model"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.calls = 0

    async def complete(self, messages, **kwargs) -> LLMResponse:  # type: ignore[override]
        self.calls += 1
        self.started.set()
        await asyncio.sleep(60)
        return LLMResponse(structured={}, usage=LLMUsage(), model=self.model, provider=self.name)


async def create_simple_task(settings, event_bus, start_path: str = "/shop") -> str:
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        task = await manager.create_task(
            objective="Test blocking task",
            start_url=settings.fixture_base_url + start_path,
            success_criteria=[{"type": "text_present", "value": "Shop"}],
        )
        return task.id


@pytest.mark.asyncio
async def test_worker_recovers_stale_active_tasks_on_startup(settings, browser_manager, event_bus):
    statuses = ["RUNNING", "PLANNING", "VERIFYING", "NEEDS_HUMAN"]
    ids: dict[str, str] = {}
    async with session_scope() as session:
        for status in statuses:
            task_id = new_id("task")
            session.add(
                Task(
                    id=task_id,
                    objective=f"stale {status}",
                    status=status,
                    start_url=None,
                    config={},
                    success_criteria=[],
                    plan={"steps": [], "revision": 0},
                    state=initial_state(),
                    model_provider="scripted",
                    model_name="scripted-test",
                )
            )
            ids[status] = task_id
        await session.commit()

    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=BlockingProvider(),
    )
    await worker.start()
    try:
        async with session_scope() as session:
            for status in ["RUNNING", "PLANNING", "VERIFYING"]:
                task = await session.get(Task, ids[status])
                assert task.status == "FAILED"
                assert task.failure_category == "INTERNAL_ERROR"
                assert "restart" in (task.error or "").lower()
                assert task.completed_at is not None
                events = (
                    await session.execute(
                        select(TaskEvent).where(TaskEvent.task_id == task.id).order_by(TaskEvent.seq)
                    )
                ).scalars().all()
                assert any(e.type == "final" for e in events)
            untouched = await session.get(Task, ids["NEEDS_HUMAN"])
            assert untouched.status == "NEEDS_HUMAN"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_cancel_running_task_interrupts_llm_call_and_closes_browser(
    settings, browser_manager, event_bus
):
    provider = BlockingProvider()
    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
    )
    await worker.start()
    try:
        task_id = await create_simple_task(settings, event_bus)
        worker.enqueue(task_id)
        await asyncio.wait_for(provider.started.wait(), timeout=10)
        async with session_scope() as session:
            task = await session.get(Task, task_id)
            assert task.status in {"PLANNING", "RUNNING"}

        # API cancel sequence: mark DB CANCELLED, then cancel the running coroutine.
        async with session_scope() as session:
            manager = TaskManager(session, settings, event_bus)
            await manager.cancel_task(task_id)
        assert worker.cancel_task(task_id) is True

        for _ in range(60):
            await asyncio.sleep(0.05)
            if not await browser_manager.has_controller(task_id):
                break
        assert not await browser_manager.has_controller(task_id)
        async with session_scope() as session:
            task = await session.get(Task, task_id)
            assert task.status == "CANCELLED"
            events = (
                await session.execute(
                    select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.seq)
                )
            ).scalars().all()
            assert not any(e.type == "final" for e in events)
        assert provider.calls == 1
        # Worker remains healthy and can be cancelled safely on stop
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_worker_shutdown_marks_inflight_task_interrupted(settings, browser_manager, event_bus):
    provider = BlockingProvider()
    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
    )
    await worker.start()
    task_id = await create_simple_task(settings, event_bus)
    worker.enqueue(task_id)
    await asyncio.wait_for(provider.started.wait(), timeout=10)
    await worker.stop()
    async with session_scope() as session:
        task = await session.get(Task, task_id)
        assert task.status == "FAILED"
        assert task.failure_category == "INTERNAL_ERROR"
        assert "shutdown" in (task.error or "").lower()
        events = (
            await session.execute(
                select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.seq)
            )
        ).scalars().all()
        assert any(e.type == "final" for e in events)
    assert not await browser_manager.has_controller(task_id)
