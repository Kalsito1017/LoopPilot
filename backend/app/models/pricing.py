"""Token cost estimation from actual measured usage."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Pricing:
    input_cost_per_mtok: float = 0.15
    output_cost_per_mtok: float = 0.60

    def estimate(self, prompt_tokens: int, completion_tokens: int) -> float:
        return round(
            (prompt_tokens / 1_000_000) * self.input_cost_per_mtok
            + (completion_tokens / 1_000_000) * self.output_cost_per_mtok,
            8,
        )
