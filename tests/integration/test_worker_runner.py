"""Integration tests for the background worker and inline benchmark runner."""

from __future__ import annotations

import asyncio
import copy

import pytest
from sqlalchemy import select

from app.database.models import BenchmarkResult, BenchmarkRun, Task
from app.database.session import session_scope
from app.evaluation.definitions import BENCHMARKS, get_benchmark
from app.evaluation.runner import BenchmarkRunner
from app.execution.task_manager import TaskManager
from app.execution.worker import TaskWorker
from tests.helpers import ScriptedProvider, decision_response, dynamic, find_ref, plan_response


@pytest.mark.asyncio
async def test_worker_processes_queued_task(settings, browser_manager, event_bus):
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Accounts")},
                    expected_outcome={
                        "description": "page 2",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}],
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Security")},
                    expected_outcome={
                        "description": "page 3",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/3"}],
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "security@looppilot-fixture.test",
                    "extracted": {"security_email": "security@looppilot-fixture.test"},
                }
            ),
        ]
    )
    worker = TaskWorker(
        settings=settings,
        browser_manager=browser_manager,
        event_bus=event_bus,
        provider=provider,
    )
    await worker.start()
    try:
        async with session_scope() as session:
            manager = TaskManager(session, settings, event_bus)
            task = await manager.create_task(
                objective="Find the security contact email on the final documentation page.",
                start_url=settings.fixture_base_url + "/docs/page/1",
                success_criteria=[
                    {"type": "url_contains", "value": "/docs/page/3"},
                    {"type": "text_present", "value": "security@looppilot-fixture.test"},
                    {"type": "field_equals", "path": "security_email", "value": "security@looppilot-fixture.test"},
                ],
            )
            task_id = task.id
        worker.enqueue(task_id)
        for _ in range(120):
            await asyncio.sleep(0.1)
            async with session_scope() as session:
                loaded = await session.get(Task, task_id)
                if loaded and loaded.status in {"COMPLETED", "FAILED", "NEEDS_HUMAN"}:
                    break
        async with session_scope() as session:
            final = await session.get(Task, task_id)
            assert final.status == "COMPLETED"
            assert final.result["extracted"]["security_email"] == "security@looppilot-fixture.test"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_benchmark_runner_inline_with_scripted_provider(settings, browser_manager, event_bus):
    # Run only two simple benchmarks inline (COMPLETED + BUDGET_EXCEEDED)
    b1 = get_benchmark("B01_product_search")
    b8 = get_benchmark("B08_budget_exceeded")
    provider = ScriptedProvider(
        [
            # B01: plan, fill, click, finish
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "searchbox", name="Search products"),
                        "value": "Mechanical Keyboard",
                    }
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "button", name="Search")},
                    expected_outcome={
                        "assertions": [{"type": "text_present", "value": "Search results"}]
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "Found Mechanical Keyboard at $89.99.",
                    "extracted": {},
                }
            ),
            # B08: plan, one click, then budget exceeded
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Accounts")},
                    expected_outcome={
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}]
                    },
                )
            ),
        ]
    )
    runner = BenchmarkRunner(
        settings=settings,
        event_bus=event_bus,
        provider=provider,
        worker=None,
        browser_manager=browser_manager,
    )
    async with session_scope() as session:
        run = BenchmarkRun(
            name="inline test",
            status="PENDING",
            config={"benchmark_ids": [b1["id"], b8["id"]], "trials": 1},
        )
        session.add(run)
        await session.commit()
        run_id = run.id
    await runner.run(run_id)
    async with session_scope() as session:
        run = await session.get(BenchmarkRun, run_id)
        results = (
            await session.execute(
                select(BenchmarkResult).where(BenchmarkResult.run_id == run_id).order_by(BenchmarkResult.id)
            )
        ).scalars().all()
        assert run.status == "COMPLETED"
        assert len(results) == 2
        assert all(r.success for r in results), [(r.benchmark_id, r.status, r.failure_category, r.details) for r in results]
        assert run.summary["total_trials"] == 2
        assert run.summary["passed"] == 2
        assert run.summary["success_rate"] == 1.0
        assert run.summary["per_benchmark"][b1["id"]]["passed"] == 1
        assert run.summary["per_benchmark"][b8["id"]]["passed"] == 1
        by_id = {r.benchmark_id: r for r in results}
        assert by_id[b8["id"]].failure_category == "BUDGET_EXCEEDED"
        assert run.summary["total_tokens"] > 0
        assert run.summary["cost_per_successful_task_usd"] >= 0
