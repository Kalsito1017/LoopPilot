"""PostgreSQL integration test (requires TEST_POSTGRES_URL)."""

from __future__ import annotations

import os

import pytest
from app.config.settings import Settings
from app.database.models import TaskEvent
from app.database.session import create_all, dispose_db, drop_all, init_db, session_scope
from app.execution.metrics import aggregate_metrics
from app.execution.task_manager import TaskManager
from sqlalchemy import select

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL", "")

pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="TEST_POSTGRES_URL not set")


@pytest.mark.asyncio
async def test_postgres_models_jsonb_and_metrics():
    init_db(POSTGRES_URL)
    try:
        await drop_all()
        await create_all()
        settings = Settings(
            database_url=POSTGRES_URL,
            worker_enabled=False,
            llm_api_key="test",
            allowed_domains="localhost",
        )
        async with session_scope() as session:
            manager = TaskManager(session, settings, None)
            task = await manager.create_task(
                objective="PostgreSQL integration task",
                start_url="http://localhost:8100/shop",
                success_criteria=[{"type": "text_present", "value": "Shop"}],
                config={"max_iterations": 3},
                emit=False,
            )
            assert task.id.startswith("task_")
            events = (
                await session.execute(
                    select(TaskEvent).where(TaskEvent.task_id == task.id).order_by(TaskEvent.seq)
                )
            ).scalars().all()
            assert events and events[0].type == "task_created"
            metrics = await aggregate_metrics(session)
            assert metrics["total_tasks"] == 1
            assert metrics["status_counts"]["CREATED"] == 1
            assert metrics["model_usage"] == []
            cancelled = await manager.cancel_task(task.id)
            assert cancelled.status == "CANCELLED"
        await drop_all()
    finally:
        await dispose_db()
