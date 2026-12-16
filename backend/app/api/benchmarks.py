"""Benchmark definitions and run management endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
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
                "budget_overrides": body.budget_overrides or {},
                "fixture_base_url": settings.fixture_base_url,
                "model": settings.llm_model,
                "escalation_model": settings.escalation_model or None,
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


@router.get("/benchmarks/compare")
async def compare_benchmark_runs(
    run_ids: str = Query(..., description="Comma-separated benchmark run IDs to compare"),
) -> dict[str, Any]:
    ids = [item.strip() for item in run_ids.split(",") if item.strip()]
    if not ids:
        raise HTTPException(status_code=422, detail="run_ids must contain at least one run id")
    if len(ids) > 10:
        raise HTTPException(status_code=422, detail="At most 10 runs can be compared at once")
    async with session_scope() as session:
        runs: list[BenchmarkRun] = []
        for run_id in ids:
            run = await session.get(BenchmarkRun, run_id)
            if run is None:
                raise HTTPException(status_code=404, detail=f"Benchmark run not found: {run_id}")
            runs.append(run)
        serialized_runs = [serialize_run(r) for r in runs]
        per_benchmark: dict[str, dict[str, Any]] = {}
        benchmark_ids: set[str] = set()
        for run in runs:
            summary = run.summary or {}
            for benchmark_id, stats in (summary.get("per_benchmark") or {}).items():
                benchmark_ids.add(benchmark_id)
                per_benchmark.setdefault(benchmark_id, {})[run.id] = stats
        benchmarks_payload: dict[str, Any] = {}
        for benchmark_id in sorted(benchmark_ids):
            definition = get_benchmark(benchmark_id) or {}
            benchmarks_payload[benchmark_id] = {
                "name": definition.get("name", benchmark_id),
                "runs": per_benchmark.get(benchmark_id, {}),
            }
        return {
            "run_ids": [r.id for r in runs],
            "runs": serialized_runs,
            "benchmarks": benchmarks_payload,
        }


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


@router.get("/benchmarks/runs/{run_id}/export")
async def export_benchmark_run(run_id: str) -> JSONResponse:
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
        payload = serialize_run(run, results=list(results))
        payload["exported_at"] = datetime.now(timezone.utc).isoformat()
        filename = f"looppilot-benchmark-{run_id}.json"
        return JSONResponse(
            content=payload,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
