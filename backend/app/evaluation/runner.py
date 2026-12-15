"""Benchmark execution harness with persistent runs/results and summary metrics."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from app.agents.orchestrator import Orchestrator
from app.browser.controller import BrowserManager
from app.config.logging import get_logger
from app.database.models import BenchmarkResult, BenchmarkRun, Task
from app.database.session import session_scope
from app.domain import EventType, TaskStatus
from app.evaluation.definitions import (
    BENCHMARKS,
    judge_benchmark_result,
    list_benchmarks,
    resolve_start_url,
)
from app.execution.events import EventBus, add_event, serialize_event
from app.execution.metrics import compute_task_metrics
from app.execution.task_manager import TaskManager
from app.models.provider import LLMProvider

logger = get_logger(__name__)

DONE_STATUSES = {
    str(TaskStatus.COMPLETED),
    str(TaskStatus.FAILED),
    str(TaskStatus.CANCELLED),
    str(TaskStatus.NEEDS_HUMAN),
}


class BenchmarkRunner:
    def __init__(
        self,
        *,
        settings: Any,
        event_bus: EventBus,
        provider: LLMProvider,
        worker: Any | None = None,
        browser_manager: BrowserManager | None = None,
    ) -> None:
        self.settings = settings
        self.event_bus = event_bus
        self.provider = provider
        self.worker = worker
        self.browser_manager = browser_manager
        self._background: set[asyncio.Task[Any]] = set()

    def start_run(self, run_id: str) -> None:
        task = asyncio.create_task(self._run_safe(run_id), name=f"benchmark-{run_id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def shutdown(self) -> None:
        for task in list(self._background):
            task.cancel()
        for task in list(self._background):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._background.clear()

    async def _run_safe(self, run_id: str) -> None:
        try:
            await self.run(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("benchmark_run_failed", extra={"run_id": run_id})
            async with session_scope() as session:
                run = await session.get(BenchmarkRun, run_id)
                if run is not None:
                    run.status = "FAILED"
                    run.finished_at = datetime.now(timezone.utc)
                    run.summary = {"error": str(exc)[:1000]}
                    await session.commit()

    async def run(self, run_id: str) -> None:
        async with session_scope() as session:
            run = await session.get(BenchmarkRun, run_id)
            if run is None:
                return
            config = copy.deepcopy(run.config or {})
            benchmark_ids = config.get("benchmark_ids") or [b["id"] for b in BENCHMARKS]
            trials = max(1, min(int(config.get("trials") or self.settings.benchmark_trials), 20))
            run.status = "RUNNING"
            run.started_at = datetime.now(timezone.utc)
            await session.commit()

        definitions = [b for b in list_benchmarks() if b["id"] in set(benchmark_ids)]
        for definition in definitions:
            for trial in range(1, trials + 1):
                try:
                    await self._run_single(run_id, definition, trial)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.exception(
                        "benchmark_trial_failed",
                        extra={"run_id": run_id, "benchmark_id": definition["id"], "trial": trial},
                    )
                    async with session_scope() as session:
                        session.add(
                            BenchmarkResult(
                                run_id=run_id,
                                benchmark_id=definition["id"],
                                trial=trial,
                                success=False,
                                details={"error": str(exc)[:500]},
                                error=str(exc)[:1000],
                            )
                        )
                        await session.commit()

        async with session_scope() as session:
            results = (
                await session.execute(
                    select(BenchmarkResult).where(BenchmarkResult.run_id == run_id)
                )
            ).scalars().all()
            run = await session.get(BenchmarkRun, run_id)
            if run is None:
                return
            total = len(results)
            passed = sum(1 for r in results if r.success)
            completed_results = [r for r in results if r.success]
            per_benchmark: dict[str, dict[str, Any]] = {}
            for r in results:
                entry = per_benchmark.setdefault(
                    r.benchmark_id, {"trials": 0, "passed": 0, "success_rate": 0.0}
                )
                entry["trials"] += 1
                if r.success:
                    entry["passed"] += 1
            for entry in per_benchmark.values():
                entry["success_rate"] = round(entry["passed"] / entry["trials"], 4) if entry["trials"] else 0.0
            summary = {
                "total_trials": total,
                "passed": passed,
                "failed": total - passed,
                "success_rate": round(passed / total, 4) if total else 0.0,
                "avg_iterations": round(
                    sum(r.iterations for r in results) / total, 2
                ) if total else 0.0,
                "avg_cost_usd": round(
                    sum(r.cost_usd for r in results) / total, 6
                ) if total else 0.0,
                "cost_per_successful_task_usd": round(
                    sum(r.cost_usd for r in results) / passed, 6
                ) if passed else 0.0,
                "avg_duration_ms": round(
                    sum(r.duration_ms for r in results) / total, 1
                ) if total else 0.0,
                "total_cost_usd": round(sum(r.cost_usd for r in results), 6),
                "total_tokens": sum(r.total_tokens for r in results),
                "recovery_attempts_total": sum(r.recovery_attempts for r in results),
                "per_benchmark": per_benchmark,
                "model": {
                    "provider": self.provider.name,
                    "model": self.provider.model,
                },
                "completed_successes": len(completed_results),
            }
            run.summary = summary
            run.status = "COMPLETED"
            run.finished_at = datetime.now(timezone.utc)
            await session.commit()

    async def _create_benchmark_task(self, definition: dict[str, Any]) -> str:
        start_url = resolve_start_url(definition, self.settings.fixture_base_url)
        config = copy.deepcopy(definition.get("budget_overrides") or {})
        async with session_scope() as session:
            manager = TaskManager(session, self.settings, self.event_bus)
            task = await manager.create_task(
                objective=definition["objective"],
                start_url=start_url,
                success_criteria=copy.deepcopy(definition["success_criteria"]),
                config=config,
                emit=True,
            )
            return task.id

    async def _run_single(self, run_id: str, definition: dict[str, Any], trial: int) -> None:
        task_id = await self._create_benchmark_task(definition)
        if self.worker is not None:
            self.worker.enqueue(task_id)
            await self._wait_for_task(task_id, definition)
        else:
            async with session_scope() as session:
                orchestrator = Orchestrator(
                    settings=self.settings,
                    session=session,
                    provider=self.provider,
                    browser_manager=self.browser_manager,  # type: ignore[arg-type]
                    event_bus=self.event_bus,
                )
                await orchestrator.run_task(task_id)
            if self.browser_manager is not None:
                await self.browser_manager.close_task(task_id)

        async with session_scope() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return
            metrics = compute_task_metrics(task)
            passed, reason = judge_benchmark_result(
                definition,
                status=task.status,
                failure_category=task.failure_category,
                state=task.state or {},
                error=task.error,
                result=task.result,
            )
            saved_results = (task.state or {}).get("saved_results") or []
            session.add(
                BenchmarkResult(
                    run_id=run_id,
                    benchmark_id=definition["id"],
                    trial=trial,
                    task_id=task_id,
                    success=passed,
                    status=task.status,
                    failure_category=task.failure_category,
                    iterations=metrics["iterations"],
                    duration_ms=metrics["duration_ms"],
                    cost_usd=metrics["cost_usd"],
                    prompt_tokens=metrics["prompt_tokens"],
                    completion_tokens=metrics["completion_tokens"],
                    total_tokens=metrics["total_tokens"],
                    recovery_attempts=metrics["recovery_attempts"],
                    details={
                        "reason": reason,
                        "error": task.error,
                        "saved_results_count": len(saved_results),
                        "browser_actions": metrics["browser_actions"],
                        "verification_checks": metrics["verification_checks"],
                        "verification_passed": metrics["verification_passed"],
                    },
                    error=task.error,
                )
            )
            await session.commit()
        if self.browser_manager is not None:
            await self.browser_manager.close_task(task_id)

    async def _wait_for_task(self, task_id: str, definition: dict[str, Any]) -> None:
        budget_overrides = definition.get("budget_overrides") or {}
        max_duration = float(budget_overrides.get("max_duration_seconds") or self.settings.default_max_duration_seconds)
        timeout = max_duration + 45.0
        started = asyncio.get_event_loop().time()
        while True:
            await asyncio.sleep(0.25)
            async with session_scope() as session:
                task = await session.get(Task, task_id)
                if task is None:
                    return
                status = task.status
                if status in DONE_STATUSES:
                    return
                elapsed = asyncio.get_event_loop().time() - started
                if elapsed > timeout:
                    manager = TaskManager(session, self.settings, self.event_bus)
                    try:
                        await manager.cancel_task(task_id)
                    except ValueError:
                        pass
                    return
