"""Tests for policy, budgets, and recovery engine."""

from __future__ import annotations

import pytest

from app.browser.policy import PolicyEngine
from app.domain import FailureCategory, RecoveryStrategy, VerificationOutcome
from app.execution.budget import BudgetConfig, budget_from_config, check_budget
from app.verification.recovery import RecoveryEngine, action_fingerprint


def make_policy() -> PolicyEngine:
    return PolicyEngine(
        allowed_domains=["localhost", "127.0.0.1", "example.test"],
        sensitive_patterns=["buy", "purchase", "confirm purchase", "send", "delete", "change password"],
        approval_required_enabled=True,
    )


def make_obs():
    return {
        "elements": [
            {"ref": "e1", "role": "link", "name": "Products", "href": "http://localhost/products"},
            {"ref": "e2", "role": "button", "name": "Confirm Purchase $89.99", "input_type": None},
            {"ref": "e3", "role": "link", "name": "External", "href": "https://evil.example.com/x"},
            {"ref": "e4", "role": "textbox", "name": "Card number", "input_type": "text"},
            {"ref": "e5", "role": "textbox", "name": "New password", "input_type": "password"},
            {"ref": "e6", "role": "textbox", "name": "Search products", "input_type": "search"},
        ]
    }


def test_domain_allowlist():
    policy = make_policy()
    assert policy.is_url_allowed("http://localhost:8100/shop")
    assert policy.is_url_allowed("http://127.0.0.1:8100/shop")
    assert policy.is_url_allowed("https://sub.example.test/a")
    assert not policy.is_url_allowed("https://example.test.evil.com/")
    assert not policy.is_url_allowed("https://evil.com")
    assert not policy.is_url_allowed("javascript:alert(1)")
    assert not policy.is_url_allowed("file:///etc/passwd")


def test_navigate_policy():
    policy = make_policy()
    ok = policy.evaluate({"type": "navigate", "url": "http://localhost:8100/shop"})
    assert ok.allowed and not ok.requires_approval
    blocked = policy.evaluate({"type": "navigate", "url": "https://evil.com"})
    assert not blocked.allowed
    assert blocked.category == FailureCategory.SAFETY_VIOLATION


def test_sensitive_click_requires_approval():
    policy = make_policy()
    obs = make_obs()
    decision = policy.evaluate({"type": "click", "ref": "e2"}, obs)
    assert decision.allowed and decision.requires_approval
    assert "purchase" in decision.reason.lower()

    normal = policy.evaluate({"type": "click", "ref": "e1"}, obs)
    assert normal.allowed and not normal.requires_approval

    external = policy.evaluate({"type": "click", "ref": "e3"}, obs)
    assert not external.allowed
    assert external.category == FailureCategory.SAFETY_VIOLATION

    fill_normal = policy.evaluate({"type": "fill", "ref": "e6", "value": "x"}, obs)
    assert fill_normal.allowed and not fill_normal.requires_approval

    fill_payment = policy.evaluate({"type": "fill", "ref": "e4", "value": "4111"}, obs)
    assert fill_payment.allowed and fill_payment.requires_approval

    fill_new_password = policy.evaluate({"type": "fill", "ref": "e5", "value": "secret"}, obs)
    assert fill_new_password.allowed and fill_new_password.requires_approval


def test_policy_disable_approval():
    policy = PolicyEngine(allowed_domains=["localhost"], sensitive_patterns=["buy"], approval_required_enabled=False)
    decision = policy.evaluate({"type": "click", "ref": "e2"}, make_obs())
    assert decision.allowed and not decision.requires_approval


def test_budget_checks():
    budget = BudgetConfig(
        max_iterations=3,
        max_retries_per_action=2,
        max_duration_seconds=10,
        max_tokens=1000,
        max_cost_usd=0.5,
        max_consecutive_failures=2,
    )
    check = check_budget(
        budget, iterations=0, elapsed_seconds=0, tokens_used=0, cost_usd=0, consecutive_failures=0
    )
    assert not check.exceeded
    assert check_budget(
        budget, iterations=3, elapsed_seconds=0, tokens_used=0, cost_usd=0, consecutive_failures=0
    ).exceeded
    assert check_budget(
        budget, iterations=0, elapsed_seconds=11, tokens_used=0, cost_usd=0, consecutive_failures=0
    ).exceeded
    assert check_budget(
        budget, iterations=0, elapsed_seconds=0, tokens_used=1000, cost_usd=0, consecutive_failures=0
    ).exceeded
    assert check_budget(
        budget, iterations=0, elapsed_seconds=0, tokens_used=0, cost_usd=0.5, consecutive_failures=0
    ).exceeded
    assert check_budget(
        budget, iterations=0, elapsed_seconds=0, tokens_used=0, cost_usd=0, consecutive_failures=2
    ).exceeded


def test_budget_from_config_overrides_and_ignores_invalid():
    class S:
        default_max_iterations = 20
        default_max_retries_per_action = 2
        default_max_duration_seconds = 300.0
        default_max_tokens = 200000
        default_max_cost_usd = 1.0
        default_max_consecutive_failures = 3

    cfg = budget_from_config({"max_iterations": 1, "max_cost_usd": 0.01, "max_tokens": -5}, S())
    assert cfg.max_iterations == 1
    assert cfg.max_cost_usd == 0.01
    assert cfg.max_tokens == 200000  # invalid ignored


def test_recovery_retry_replan_stop_paths():
    engine = RecoveryEngine(max_retries_per_action=2, retry_base_delay_seconds=1.0, max_plan_revisions=2)

    # first failure -> retry
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        outcome=VerificationOutcome.RETRYABLE_FAILURE,
        action_key="k",
        retry_counts={"k": 1},
    )
    assert d.strategy == RecoveryStrategy.RETRY
    assert d.delay_seconds == 1.0

    # third failure (retries exhausted) -> replan
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        action_key="k",
        retry_counts={"k": 3},
        plan_revisions=0,
    )
    assert d.strategy == RecoveryStrategy.REPLAN

    # replans exhausted -> safe state if available
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        action_key="k",
        retry_counts={"k": 3},
        plan_revisions=2,
        has_safe_state=True,
        safe_resets=0,
    )
    assert d.strategy == RecoveryStrategy.RETURN_TO_SAFE_STATE

    # safe reset used -> stop
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        action_key="k",
        retry_counts={"k": 3},
        plan_revisions=2,
        has_safe_state=True,
        safe_resets=1,
    )
    assert d.strategy == RecoveryStrategy.STOP

    # invalid action -> reinspect
    d = engine.decide(
        failure_category=FailureCategory.INVALID_ACTION,
        action_key="k",
        retry_counts={"k": 1},
    )
    assert d.strategy == RecoveryStrategy.REINSPECT

    # unexpected state -> safe state first
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        outcome=VerificationOutcome.UNEXPECTED_STATE,
        action_key="k",
        retry_counts={"k": 1},
        has_safe_state=True,
        safe_resets=0,
    )
    assert d.strategy == RecoveryStrategy.RETURN_TO_SAFE_STATE

    # budget and safety -> stop immediately
    assert engine.decide(failure_category=FailureCategory.BUDGET_EXCEEDED).strategy == RecoveryStrategy.STOP
    assert engine.decide(failure_category=FailureCategory.SAFETY_VIOLATION).strategy == RecoveryStrategy.STOP
    assert engine.decide(failure_category=FailureCategory.CONTEXT_LIMIT).strategy == RecoveryStrategy.STOP

    # needs human -> request human
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        outcome=VerificationOutcome.NEEDS_HUMAN,
    )
    assert d.strategy == RecoveryStrategy.REQUEST_HUMAN

    # permanent failure -> replan then stop
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        outcome=VerificationOutcome.PERMANENT_FAILURE,
        plan_revisions=0,
    )
    assert d.strategy == RecoveryStrategy.REPLAN
    d = engine.decide(
        failure_category=FailureCategory.VERIFICATION_FAILURE,
        outcome=VerificationOutcome.PERMANENT_FAILURE,
        plan_revisions=2,
    )
    assert d.strategy == RecoveryStrategy.STOP


def test_action_fingerprint_stable_and_bounded():
    fp1 = action_fingerprint({"type": "fill", "ref": "e1", "value": "secret-value"})
    fp2 = action_fingerprint({"value": "secret-value", "ref": "e1", "type": "fill"})
    assert fp1 == fp2
    assert "secret-value" not in fp1
    assert fp1.startswith("fill:")
