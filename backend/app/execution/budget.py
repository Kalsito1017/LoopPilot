"""Execution budgets and limit enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BudgetConfig:
    max_iterations: int = 20
    max_retries_per_action: int = 2
    max_duration_seconds: float = 300.0
    max_tokens: int = 200_000
    max_cost_usd: float = 1.0
    max_consecutive_failures: int = 3

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_iterations": self.max_iterations,
            "max_retries_per_action": self.max_retries_per_action,
            "max_duration_seconds": self.max_duration_seconds,
            "max_tokens": self.max_tokens,
            "max_cost_usd": self.max_cost_usd,
            "max_consecutive_failures": self.max_consecutive_failures,
        }


@dataclass
class BudgetCheck:
    exceeded: bool
    reasons: list[str]
    snapshot: dict[str, Any]


def budget_from_config(task_config: dict[str, Any] | None, settings: Any) -> BudgetConfig:
    cfg = task_config or {}

    def _pick(key: str, default: Any, cast: type) -> Any:
        value = cfg.get(key)
        if value is None:
            return default
        try:
            converted = cast(value)
            if cast in (int, float) and converted <= 0:
                return default
            return converted
        except (TypeError, ValueError):
            return default

    return BudgetConfig(
        max_iterations=_pick("max_iterations", settings.default_max_iterations, int),
        max_retries_per_action=_pick(
            "max_retries_per_action", settings.default_max_retries_per_action, int
        ),
        max_duration_seconds=_pick(
            "max_duration_seconds", settings.default_max_duration_seconds, float
        ),
        max_tokens=_pick("max_tokens", settings.default_max_tokens, int),
        max_cost_usd=_pick("max_cost_usd", settings.default_max_cost_usd, float),
        max_consecutive_failures=_pick(
            "max_consecutive_failures", settings.default_max_consecutive_failures, int
        ),
    )


def check_budget(
    budget: BudgetConfig,
    *,
    iterations: int,
    elapsed_seconds: float,
    tokens_used: int,
    cost_usd: float,
    consecutive_failures: int,
) -> BudgetCheck:
    reasons: list[str] = []
    if iterations >= budget.max_iterations:
        reasons.append(f"max iterations reached ({iterations}/{budget.max_iterations})")
    if elapsed_seconds >= budget.max_duration_seconds:
        reasons.append(
            f"max duration exceeded ({elapsed_seconds:.1f}s/{budget.max_duration_seconds:.1f}s)"
        )
    if tokens_used >= budget.max_tokens:
        reasons.append(f"max tokens exceeded ({tokens_used}/{budget.max_tokens})")
    if cost_usd >= budget.max_cost_usd:
        reasons.append(f"max cost exceeded (${cost_usd:.4f}/${budget.max_cost_usd:.4f})")
    if consecutive_failures >= budget.max_consecutive_failures:
        reasons.append(
            f"max consecutive failures reached ({consecutive_failures}/{budget.max_consecutive_failures})"
        )
    return BudgetCheck(
        exceeded=bool(reasons),
        reasons=reasons,
        snapshot={
            "iterations": iterations,
            "max_iterations": budget.max_iterations,
            "elapsed_seconds": round(elapsed_seconds, 3),
            "max_duration_seconds": budget.max_duration_seconds,
            "tokens_used": tokens_used,
            "max_tokens": budget.max_tokens,
            "cost_usd": round(cost_usd, 6),
            "max_cost_usd": budget.max_cost_usd,
            "consecutive_failures": consecutive_failures,
            "max_consecutive_failures": budget.max_consecutive_failures,
        },
    )
