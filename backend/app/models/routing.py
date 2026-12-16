"""Deterministic model routing/escalation policy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelSelection:
    model: str
    tier: str  # "default" | "escalated"
    escalated: bool = False


def select_model(
    purpose: str,
    *,
    state: dict[str, Any],
    default_model: str,
    escalation_model: str = "",
) -> ModelSelection:
    """Choose the model for a call.

    Policy:
    - initial plan -> default model;
    - replans, or planning after failures/revisions -> escalation model;
    - routine decisions -> default model;
    - decisions while recovering from failures (consecutive_failures > 0) -> escalation model.
    When no escalation model is configured, always use the default model.
    """
    escalation = (escalation_model or "").strip()
    default = default_model or ""
    if not escalation or escalation == default:
        return ModelSelection(model=default, tier="default", escalated=False)

    plan_revisions = int(state.get("plan_revisions", 0) or 0)
    consecutive_failures = int(state.get("consecutive_failures", 0) or 0)
    purpose_norm = (purpose or "").lower()

    escalated = False
    if purpose_norm in {"plan", "replan"}:
        escalated = purpose_norm == "replan" or plan_revisions > 0 or consecutive_failures > 0
    elif purpose_norm == "decide":
        escalated = consecutive_failures > 0
    else:
        escalated = consecutive_failures > 0

    if escalated:
        return ModelSelection(model=escalation, tier="escalated", escalated=True)
    return ModelSelection(model=default, tier="default", escalated=False)
