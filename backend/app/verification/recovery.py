"""Bounded recovery strategies for failed actions and verification checks."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from app.domain import FailureCategory, RecoveryStrategy, VerificationOutcome


@dataclass
class RecoveryDecision:
    strategy: RecoveryStrategy
    reason: str
    delay_seconds: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)


def action_fingerprint(action: dict[str, Any]) -> str:
    """Stable key for retry accounting without storing sensitive values verbatim."""
    canonical = json.dumps(action, sort_keys=True, default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
    return f"{action.get('type', 'unknown')}:{digest}"


class RecoveryEngine:
    """Deterministic recovery policy with bounded retries and escalation."""

    def __init__(
        self,
        *,
        max_retries_per_action: int = 2,
        retry_base_delay_seconds: float = 0.5,
        max_plan_revisions: int | None = None,
    ) -> None:
        self.max_retries_per_action = max(0, max_retries_per_action)
        self.retry_base_delay_seconds = max(0.0, retry_base_delay_seconds)
        self.max_plan_revisions = (
            max_plan_revisions
            if max_plan_revisions is not None
            else max(1, max_retries_per_action)
        )

    def _retry_delay(self, attempt: int) -> float:
        return min(self.retry_base_delay_seconds * (2 ** max(0, attempt - 1)), 5.0)

    def decide(
        self,
        *,
        failure_category: FailureCategory | str,
        outcome: VerificationOutcome | str = VerificationOutcome.RETRYABLE_FAILURE,
        action_key: str = "generic",
        retry_counts: dict[str, int] | None = None,
        plan_revisions: int = 0,
        safe_resets: int = 0,
        has_safe_state: bool = False,
        message: str = "",
    ) -> RecoveryDecision:
        category = FailureCategory(str(failure_category))
        outcome_enum = VerificationOutcome(str(outcome))
        retries = int((retry_counts or {}).get(action_key, 0))

        if category in {FailureCategory.BUDGET_EXCEEDED, FailureCategory.SAFETY_VIOLATION}:
            return RecoveryDecision(
                strategy=RecoveryStrategy.STOP,
                reason=f"{category}: {message}".strip(": "),
            )
        if category == FailureCategory.CONTEXT_LIMIT:
            return RecoveryDecision(
                strategy=RecoveryStrategy.STOP,
                reason=f"Context limit exceeded: {message}".strip(": "),
            )
        if outcome_enum == VerificationOutcome.NEEDS_HUMAN or category == FailureCategory.INTERNAL_ERROR:
            return RecoveryDecision(
                strategy=RecoveryStrategy.REQUEST_HUMAN,
                reason=f"Human intervention required: {message}".strip(": "),
            )
        if outcome_enum == VerificationOutcome.PERMANENT_FAILURE:
            if plan_revisions < self.max_plan_revisions:
                return RecoveryDecision(
                    strategy=RecoveryStrategy.REPLAN,
                    reason="Permanent failure requires plan revision",
                )
            return RecoveryDecision(
                strategy=RecoveryStrategy.STOP,
                reason=f"Unrecoverable failure: {message}".strip(": "),
            )

        if outcome_enum == VerificationOutcome.UNEXPECTED_STATE:
            if retries <= self.max_retries_per_action:
                if has_safe_state and safe_resets < 1:
                    return RecoveryDecision(
                        strategy=RecoveryStrategy.RETURN_TO_SAFE_STATE,
                        reason="Unexpected page state; returning to last known safe state",
                        details={"retry_count": retries},
                    )
                return RecoveryDecision(
                    strategy=RecoveryStrategy.REINSPECT,
                    reason="Unexpected page state; re-inspecting environment",
                    delay_seconds=self._retry_delay(retries),
                    details={"retry_count": retries},
                )
            if plan_revisions < self.max_plan_revisions:
                return RecoveryDecision(
                    strategy=RecoveryStrategy.REPLAN,
                    reason="Repeated unexpected state; revising plan",
                )
            return RecoveryDecision(
                strategy=RecoveryStrategy.STOP,
                reason=f"Unrecoverable unexpected state: {message}".strip(": "),
            )

        retryable_categories = {
            FailureCategory.MODEL_ERROR,
            FailureCategory.BROWSER_ERROR,
            FailureCategory.NETWORK_ERROR,
            FailureCategory.TIMEOUT,
            FailureCategory.INVALID_ACTION,
            FailureCategory.VERIFICATION_FAILURE,
        }
        if category in retryable_categories:
            if retries <= self.max_retries_per_action:
                use_reinspect = category in {
                    FailureCategory.INVALID_ACTION,
                    FailureCategory.BROWSER_ERROR,
                }
                strategy = (
                    RecoveryStrategy.REINSPECT if use_reinspect else RecoveryStrategy.RETRY
                )
                return RecoveryDecision(
                    strategy=strategy,
                    reason=(
                        f"{category} (attempt {retries}/{self.max_retries_per_action}); "
                        f"{'re-observing and re-selecting element' if use_reinspect else 'retrying'}"
                    ),
                    delay_seconds=self._retry_delay(retries),
                    details={"retry_count": retries},
                )
            if plan_revisions < self.max_plan_revisions:
                return RecoveryDecision(
                    strategy=RecoveryStrategy.REPLAN,
                    reason=f"{category} persisted after retries; revising execution plan",
                    details={"retry_count": retries},
                )
            if has_safe_state and safe_resets < 1:
                return RecoveryDecision(
                    strategy=RecoveryStrategy.RETURN_TO_SAFE_STATE,
                    reason="Retries and replans exhausted; returning to last known safe state",
                )
            return RecoveryDecision(
                strategy=RecoveryStrategy.STOP,
                reason=f"{category} remained unrecoverable after retries: {message}".strip(": "),
            )

        return RecoveryDecision(
            strategy=RecoveryStrategy.STOP,
            reason=f"Unhandled failure category {category}: {message}".strip(": "),
        )
