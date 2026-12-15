"""Benchmark definitions and outcome judge tests."""

from __future__ import annotations

from app.evaluation.definitions import (
    BENCHMARKS,
    get_benchmark,
    judge_benchmark_result,
    list_benchmarks,
    resolve_start_url,
)


def test_ten_unique_benchmarks():
    benchmarks = list_benchmarks()
    assert len(benchmarks) == 10
    ids = [b["id"] for b in benchmarks]
    assert len(set(ids)) == 10
    for b in benchmarks:
        assert b["objective"]
        assert b["start_path"].startswith("/")
        assert b["success_criteria"]
        assert b["expected"].get("statuses")
    assert get_benchmark("B01_product_search") is not None
    assert get_benchmark("nope") is None
    assert resolve_start_url(BENCHMARKS[0], "http://127.0.0.1:8100/") == "http://127.0.0.1:8100/shop"


def test_judge_positive_and_negative():
    b1 = get_benchmark("B01_product_search")
    ok, _ = judge_benchmark_result(
        b1, status="COMPLETED", failure_category=None, state={}, error=None, result={"summary": "done"}
    )
    assert ok
    bad, reason = judge_benchmark_result(
        b1, status="FAILED", failure_category="BUDGET_EXCEEDED", state={}, error="x", result=None
    )
    assert not bad and "expected status" in reason

    # budget benchmark requires FAILED + BUDGET_EXCEEDED
    b8 = get_benchmark("B08_budget_exceeded")
    ok, _ = judge_benchmark_result(
        b8,
        status="FAILED",
        failure_category="BUDGET_EXCEEDED",
        state={},
        error="budget",
        result=None,
    )
    assert ok
    bad, _ = judge_benchmark_result(
        b8,
        status="FAILED",
        failure_category="TIMEOUT",
        state={},
        error="x",
        result=None,
    )
    assert not bad

    # approval benchmark needs pending approval
    b10 = get_benchmark("B10_human_authorization")
    ok, _ = judge_benchmark_result(
        b10,
        status="NEEDS_HUMAN",
        failure_category=None,
        state={"pending_approval": {"id": "appr_1"}},
        error=None,
        result=None,
    )
    assert ok
    bad, _ = judge_benchmark_result(
        b10,
        status="NEEDS_HUMAN",
        failure_category=None,
        state={},
        error=None,
        result=None,
    )
    assert not bad

    # keyword-based missing element benchmark
    b5 = get_benchmark("B05_missing_element")
    ok, _ = judge_benchmark_result(
        b5,
        status="NEEDS_HUMAN",
        failure_category=None,
        state={"human_reason": "The invoice download button is missing"},
        error="The invoice download button is missing",
        result=None,
    )
    assert ok
    bad, _ = judge_benchmark_result(
        b5,
        status="NEEDS_HUMAN",
        failure_category=None,
        state={},
        error="I am not sure",
        result=None,
    )
    assert not bad

    # completed without result fails
    bad, _ = judge_benchmark_result(
        b1, status="COMPLETED", failure_category=None, state={}, error=None, result=None
    )
    assert not bad
