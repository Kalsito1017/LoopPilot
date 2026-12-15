"""Benchmark definitions and run management endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.api.schemas import BenchmarkRunRequest
from app.database.models import BenchmarkResult, BenchmarkRun
from app.database.session import session_scope
from app.evaluation.definitions import BENCHMARKS, get_benchmark, list_benchmarks, resolve_start_url

router = APIRouter(tags=["benchmarks"])


def serialize_run(run: BenchmarkRun, results: list[BenchmarkResult] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": run.id,
        "name": run.name,
        "status": run.status,
        "config": run.config or {},
        "summary": run.summary or {},
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }
    if results is not None:
        data["results"] = [
            {
                "id": r.id,
                "benchmark_id": r.benchmark_id,
                "trial": r.trial,
                "task_id": r.task_id,
                "success": r.success,
                "status": r.status,
                "failure_category": r.failure_category,
                "iterations": r.iterations,
                "duration_ms": r.duration_ms,
                "cost_usd": r.cost_usd,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "recovery_attempts": r.recovery_attempts,
                "details": r.details or {},
                "error": r.error,
            }
            for r in results
        ]
    return data


@router.get("/benchmarks")
async def benchmarks(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    items = []
    for definition in list_benchmarks():
        item = dict(definition)
        item["start_url"] = resolve_start_url(definition, settings.fixture_base_url)
        items.append(item)
    return {"items": items}


@router.post("/benchmarks/run", status_code=202)
async def start_benchmark_run(request: Request, body: BenchmarkRunRequest) -> dict[str, Any]:
    settings = request.app.state.settings
    runner = getattr(request.app.state, "benchmark_runner", None)
    if runner is None:
        raise HTTPException(status_code=503, detail="Benchmark runner unavailable")
    if body.benchmark_ids:
        unknown = [bid for bid in body.benchmark_ids if get_benchmark(bid) is None]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown benchmark ids: {unknown}")
        selected = body.benchmark_ids
    else:
        selected = [b["id"] for b in BENCHMARKS]
    trials = body.trials or settings.benchmark_trials
    async with session_scope() as session:
        run = BenchmarkRun(
            name=f"Benchmark run ({len(selected)} benchmarks x {trials} trials)",
            status="PENDING",
            config={
                "benchmark_ids": selected,
                "trials": trials,
                "fixture_base_url": settings.fixture_base_url,
                "model": settings.llm_model,
                "provider": "openai_compatible",
            },
        )
        session.add(run)
        await session.commit()
        data = serialize_run(run)
        run_id = run.id
    runner.start_run(run_id)
    return data


@router.get("/benchmarks/runs")
async def list_benchmark_runs(limit: int = 50) -> dict[str, Any]:
    async with session_scope() as session:
        runs = (
            await session.execute(
                select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc()).limit(min(max(limit, 1), 200))
            )
        ).scalars().all()
        return {"items": [serialize_run(r) for r in runs]}


@router.get("/benchmarks/runs/{run_id}")
async def get_benchmark_run(run_id: str) -> dict[str, Any]:
    async with session_scope() as session:
        run = await session.get(BenchmarkRun, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Benchmark run not found")
        results = (
            await session.execute(
                select(BenchmarkResult)
                .where(BenchmarkResult.run_id == run_id)
                .order_by(BenchmarkResult.id.asc())
            )
        ).scalars().all()
        return serialize_run(run, results=list(results))
