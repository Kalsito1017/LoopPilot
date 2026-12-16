"""Tests for benchmark statistics, comparison endpoint and export."""

from __future__ import annotations

import json

import pytest
from app.api.benchmarks import compare_benchmark_runs, export_benchmark_run
from app.database.models import BenchmarkRun
from app.database.session import session_scope
from app.evaluation.stats import mean, numeric_summary, stdev, summarize_results, wilson_interval
from fastapi import HTTPException


def test_wilson_interval_known_values():
    assert wilson_interval(0, 0) is None
    perfect = wilson_interval(10, 10)
    assert perfect is not None
    assert 0.71 < perfect[0] < 0.73
    assert perfect[1] == pytest.approx(1.0)
    half = wilson_interval(5, 10)
    assert half is not None
    assert 0.23 < half[0] < 0.25
    assert 0.75 < half[1] < 0.77


def test_numeric_stats():
    values = [1.0, 2.0, 3.0]
    assert mean(values) == pytest.approx(2.0)
    assert stdev(values) == pytest.approx(0.8165, abs=0.001)
    summary = numeric_summary(values)
    assert summary["min"] == 1.0 and summary["max"] == 3.0 and summary["count"] == 3
    assert numeric_summary([])["count"] == 0


def test_summarize_results_includes_ci_and_failure_categories():
    results = [
        {"benchmark_id": "B01", "success": True, "iterations": 3, "cost_usd": 0.01, "duration_ms": 1000, "total_tokens": 500, "pipeline": None},
        {"benchmark_id": "B01", "success": False, "failure_category": "BUDGET_EXCEEDED", "iterations": 1, "cost_usd": 0.002, "duration_ms": 500, "total_tokens": 100},
        {"benchmark_id": "B02", "success": True, "iterations": 2, "cost_usd": 0.004, "duration_ms": 700, "total_tokens": 300},
    ]
    summary = summarize_results(results)
    assert summary["total_trials"] == 3
    assert summary["passed"] == 2
    assert summary["success_rate"] == pytest.approx(0.6667)
    assert summary["success_rate_ci95"] is not None
    assert summary["failure_categories"] == {"BUDGET_EXCEEDED": 1}
    assert summary["per_benchmark"]["B01"]["trials"] == 2
    assert summary["per_benchmark"]["B01"]["passed"] == 1
    assert summary["per_benchmark"]["B01"]["success_rate_ci95"] is not None
    assert summary["per_benchmark"]["B02"]["success_rate"] == 1.0
    assert summary["cost_per_successful_task_usd"] == pytest.approx((0.01 + 0.002 + 0.004) / 2, rel=1e-3)


@pytest.mark.asyncio
async def test_compare_and_export_endpoints(settings):
    async with session_scope() as session:
        session.add(
            BenchmarkRun(
                id="run_a",
                name="Run A",
                status="COMPLETED",
                config={"trials": 2},
                summary={
                    "total_trials": 2,
                    "passed": 2,
                    "success_rate": 1.0,
                    "success_rate_ci95": [0.34, 1.0],
                    "per_benchmark": {
                        "B01_product_search": {
                            "trials": 2,
                            "passed": 2,
                            "success_rate": 1.0,
                            "success_rate_ci95": [0.34, 1.0],
                            "avg_iterations": 3.0,
                            "avg_cost_usd": 0.01,
                            "avg_duration_ms": 1200.0,
                            "failure_categories": {},
                        }
                    },
                },
            )
        )
        session.add(
            BenchmarkRun(
                id="run_b",
                name="Run B",
                status="COMPLETED",
                config={"trials": 2, "model": "model-b"},
                summary={
                    "total_trials": 2,
                    "passed": 1,
                    "success_rate": 0.5,
                    "per_benchmark": {
                        "B01_product_search": {
                            "trials": 2,
                            "passed": 1,
                            "success_rate": 0.5,
                            "avg_iterations": 5.0,
                            "avg_cost_usd": 0.02,
                            "avg_duration_ms": 1800.0,
                            "failure_categories": {"VERIFICATION_FAILURE": 1},
                        }
                    },
                },
            )
        )
        await session.commit()

    comparison = await compare_benchmark_runs(run_ids="run_a,run_b")
    assert comparison["run_ids"] == ["run_a", "run_b"]
    assert len(comparison["runs"]) == 2
    bench = comparison["benchmarks"]["B01_product_search"]
    assert bench["runs"]["run_a"]["success_rate"] == 1.0
    assert bench["runs"]["run_b"]["success_rate"] == 0.5
    assert "Search for a specific product" in comparison["benchmarks"]["B01_product_search"]["name"]

    with pytest.raises(HTTPException) as exc_info:
        await compare_benchmark_runs(run_ids="run_a,missing")
    assert exc_info.value.status_code == 404

    response = await export_benchmark_run("run_a")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    body = json.loads(response.body)
    assert body["id"] == "run_a"
    assert body["summary"]["passed"] == 2
    assert "exported_at" in body
