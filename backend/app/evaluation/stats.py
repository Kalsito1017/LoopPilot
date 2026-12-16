"""Statistical summaries for benchmark runs (success-rate confidence intervals, variance)."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any


def _get(result: Any, key: str, default: Any = None) -> Any:
    if isinstance(result, dict):
        return result.get(key, default)
    return getattr(result, key, default)


def wilson_interval(successes: int, n: int, z: float = 1.96) -> list[float] | None:
    """Wilson score 95% confidence interval for a binomial proportion."""
    if n <= 0:
        return None
    p = successes / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p)) / n + (z * z) / (4.0 * n * n))
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def stdev(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    avg = mean(values)
    variance = sum((v - avg) ** 2 for v in values) / len(values)
    return math.sqrt(variance)


def numeric_summary(values: list[float], *, round_to: int = 4) -> dict[str, float | int]:
    if not values:
        return {"count": 0, "mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0}
    return {
        "count": len(values),
        "mean": round(mean(values), round_to),
        "std": round(stdev(values), round_to),
        "min": round(min(values), round_to),
        "max": round(max(values), round_to),
    }


def summarize_results(results: list[Any]) -> dict[str, Any]:
    """Compute overall + per-benchmark summary statistics for benchmark results."""
    total = len(results)
    passed = sum(1 for r in results if bool(_get(r, "success")))
    iterations = [float(_get(r, "iterations", 0) or 0) for r in results]
    costs = [float(_get(r, "cost_usd", 0.0) or 0.0) for r in results]
    durations = [float(_get(r, "duration_ms", 0) or 0) for r in results]
    failure_counts = Counter(
        str(_get(r, "failure_category") or "NONE") for r in results if not bool(_get(r, "success"))
    )

    per_benchmark: dict[str, dict[str, Any]] = {}
    by_benchmark: dict[str, list[Any]] = {}
    for r in results:
        by_benchmark.setdefault(str(_get(r, "benchmark_id", "")), []).append(r)
    for benchmark_id, items in sorted(by_benchmark.items()):
        n = len(items)
        ok = sum(1 for r in items if bool(_get(r, "success")))
        b_iterations = [float(_get(r, "iterations", 0) or 0) for r in items]
        b_costs = [float(_get(r, "cost_usd", 0.0) or 0.0) for r in items]
        b_durations = [float(_get(r, "duration_ms", 0) or 0) for r in items]
        b_failures = Counter(
            str(_get(r, "failure_category") or "NONE") for r in items if not bool(_get(r, "success"))
        )
        per_benchmark[benchmark_id] = {
            "trials": n,
            "passed": ok,
            "success_rate": round(ok / n, 4) if n else 0.0,
            "success_rate_ci95": wilson_interval(ok, n),
            "avg_iterations": round(mean(b_iterations), 2),
            "iterations_std": round(stdev(b_iterations), 2),
            "avg_cost_usd": round(mean(b_costs), 6),
            "avg_duration_ms": round(mean(b_durations), 1),
            "failure_categories": dict(b_failures),
        }

    summary: dict[str, Any] = {
        "total_trials": total,
        "passed": passed,
        "failed": total - passed,
        "success_rate": round(passed / total, 4) if total else 0.0,
        "success_rate_ci95": wilson_interval(passed, total),
        "avg_iterations": round(mean(iterations), 2),
        "iterations_std": round(stdev(iterations), 2),
        "avg_cost_usd": round(mean(costs), 6),
        "cost_std_usd": round(stdev(costs), 6),
        "cost_per_successful_task_usd": round(sum(costs) / passed, 6) if passed else 0.0,
        "avg_duration_ms": round(mean(durations), 1),
        "duration_std_ms": round(stdev(durations), 1),
        "total_cost_usd": round(sum(costs), 6),
        "total_tokens": sum(int(_get(r, "total_tokens", 0) or 0) for r in results),
        "total_prompt_tokens": sum(int(_get(r, "prompt_tokens", 0) or 0) for r in results),
        "total_completion_tokens": sum(int(_get(r, "completion_tokens", 0) or 0) for r in results),
        "recovery_attempts_total": sum(int(_get(r, "recovery_attempts", 0) or 0) for r in results),
        "failure_categories": dict(failure_counts),
        "per_benchmark": per_benchmark,
        "completed_successes": passed,
    }
    return summary
