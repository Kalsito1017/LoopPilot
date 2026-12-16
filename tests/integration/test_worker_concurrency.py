"""Tests for concurrent workers, DB leases, heartbeats, and stale-lease recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from app.agents.state import initial_state
from app.database.models import Task, new_id
from app.database.session import session_scope
from app.execution.task_manager import TaskManager
from app.execution.worker import TaskWorker
from app.models.provider import LLMProvider, LLMResponse, LLMUsage

from tests.helpers import decision_response, plan_response


class ConcurrentProvider(LLMProvider):
    name = "concurrent"
    model = "concurrent-model"

    def __init__(self, gate: asyncio.Event) -> None:
        self.gate = gate
        self.active = 0
        self.max_active = 0
        self.plan_calls = 0
        self.decide_calls = 0

    async def complete(self, messages, *, purpose="generic", **kwargs) -> LLMResponse:  # type: ignore[override]
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if purpose in {"plan", "replan"}:
                self.plan_calls += 1
                await self.gate.wait()
                data = plan_response()
            else:
                self.decide_calls += 1
                data = decision_response(
                    {"type": "finish", "result": "Task completed.", "extracted": {}}
                )
            return LLMResponse(
                structured=data,
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, cost_usd=0.0001),
                model=kwargs.get("model") or self.model,
                provider=self.name,
            )
        finally:
            self.active -= 1


async def create_shop_task(settings, event_bus, objective: str) -> str:
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        task = await manager.create_task(
            objective=objective,
            start_url=settings.fixture_base_url + "/shop",
            success_criteria=[{"type": "text_present", "value": "Shop"}],
            emit=False,
        )
        return task.id


async def wait_status(task_id: str, statuses: set[str], timeout: float = 15.0) -> Task:
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        async with session_scope() as session:
            task = await session.get(Task, task_id)
            if task is not None and task.status in statuses:
                return task
        await asyncio.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not reach {statuses} within {timeout}s")


@pytest.mark.asyncio
async def test_two_worker_loops_execute_tasks_concurrently(settings, browser_manager, event_bus):
    settings.worker_concurrency = 2
    settings.worker_poll_interval_seconds = 0.1
    gate = asyncio.Event()
    provider = ConcurrentProvider(gate)
    task_ids = [
        await create_shop_task(settings, event_bus, "Concurrent task one"),
        await create_shop_task(settings, event_bus, "Concurrent task two"),
    ]
    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
        concurrency=2,
    )
    await worker.start()
    try:
        for _ in range(200):
            if provider.plan_calls >= 2:
                break
            await asyncio.sleep(0.05)
        assert provider.plan_calls == 2, "both tasks should be planning concurrently"
        assert provider.max_active >= 2
        gate.set()
        for task_id in task_ids:
            task = await wait_status(task_id, {"COMPLETED", "FAILED"})
            assert task.status == "COMPLETED"
            assert task.claimed_by is None
            assert task.lease_expires_at is None
        assert provider.plan_calls == 2
        assert provider.decide_calls == 2
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_atomic_claim_prevents_duplicate_execution(settings, browser_manager, event_bus):
    settings.worker_poll_interval_seconds = 0.1
    gate = asyncio.Event()
    provider = ConcurrentProvider(gate)
    worker_a = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
        concurrency=1,
    )
    worker_b = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
        concurrency=1,
    )
    await worker_a.start()
    await worker_b.start()
    try:
        task_id = await create_shop_task(settings, event_bus, "Single execution task")
        worker_a.enqueue(task_id)
        worker_b.enqueue(task_id)
        for _ in range(200):
            if provider.plan_calls >= 1:
                break
            await asyncio.sleep(0.05)
        assert provider.plan_calls == 1
        gate.set()
        task = await wait_status(task_id, {"COMPLETED", "FAILED"})
        assert task.status == "COMPLETED"
        await asyncio.sleep(0.3)
        assert provider.plan_calls == 1, "task must only be executed once"
        assert provider.decide_calls == 1
    finally:
        await worker_a.stop()
        await worker_b.stop()


@pytest.mark.asyncio
async def test_lease_aware_recovery_only_marks_expired_tasks(settings, browser_manager, event_bus):
    now = datetime.now(timezone.utc)
    async with session_scope() as session:
        dead_active = Task(
            id=new_id("task"),
            objective="dead lease task",
            status="RUNNING",
            start_url=None,
            config={},
            success_criteria=[],
            plan={"steps": [], "revision": 0},
            state=initial_state(),
            claimed_by="dead-worker",
            lease_expires_at=now - timedelta(seconds=30),
        )
        live_active = Task(
            id=new_id("task"),
            objective="live lease task",
            status="RUNNING",
            start_url=None,
            config={},
            success_criteria=[],
            plan={"steps": [], "revision": 0},
            state=initial_state(),
            claimed_by="live-worker",
            lease_expires_at=now + timedelta(seconds=60),
        )
        expired_created_claim = Task(
            id=new_id("task"),
            objective="expired created claim",
            status="CREATED",
            start_url=None,
            config={},
            success_criteria=[],
            plan={"steps": [], "revision": 0},
            state=initial_state(),
            claimed_by="dead-worker",
            lease_expires_at=now - timedelta(seconds=30),
        )
        session.add_all([dead_active, live_active, expired_created_claim])
        await session.commit()
        dead_id, live_id, created_id = dead_active.id, live_active.id, expired_created_claim.id

    provider = ConcurrentProvider(asyncio.Event())
    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
        concurrency=1,
    )
    # Do not start loops (they might claim CREATED task); test recovery directly.
    await worker.recover_interrupted_tasks()
    try:
        async with session_scope() as session:
            dead = await session.get(Task, dead_id)
            assert dead.status == "FAILED"
            assert dead.failure_category == "INTERNAL_ERROR"
            assert dead.claimed_by is None
            live = await session.get(Task, live_id)
            assert live.status == "RUNNING"
            assert live.claimed_by == "live-worker"
            created = await session.get(Task, created_id)
            assert created.status == "CREATED"
            assert created.claimed_by is None
            # Cleanup live task so nothing remains running after the test
            live.status = "CANCELLED"
            live.claimed_by = None
            live.lease_expires_at = None
            await session.commit()
    finally:
        await provider.aclose()
