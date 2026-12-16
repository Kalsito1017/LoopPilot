"""Tests for deterministic model escalation routing."""

from __future__ import annotations

from app.models.routing import select_model


def test_disabled_escalation_always_default():
    selection = select_model(
        "replan",
        state={"consecutive_failures": 3, "plan_revisions": 2},
        default_model="base-model",
        escalation_model="",
    )
    assert selection.model == "base-model"
    assert selection.tier == "default"
    assert selection.escalated is False

    same_model = select_model(
        "decide",
        state={"consecutive_failures": 2},
        default_model="base-model",
        escalation_model="base-model",
    )
    assert same_model.escalated is False


def test_escalation_policy():
    base = "base-model"
    strong = "strong-model"

    initial = select_model("plan", state={}, default_model=base, escalation_model=strong)
    assert (initial.model, initial.tier, initial.escalated) == (base, "default", False)

    initial_failure_retry = select_model(
        "plan",
        state={"consecutive_failures": 1},
        default_model=base,
        escalation_model=strong,
    )
    assert initial_failure_retry.model == strong
    assert initial_failure_retry.tier == "escalated"

    replan = select_model(
        "replan", state={"plan_revisions": 0}, default_model=base, escalation_model=strong
    )
    assert replan.model == strong and replan.escalated

    plan_after_revision = select_model(
        "plan", state={"plan_revisions": 1}, default_model=base, escalation_model=strong
    )
    assert plan_after_revision.model == strong

    routine_decide = select_model(
        "decide", state={"consecutive_failures": 0}, default_model=base, escalation_model=strong
    )
    assert (routine_decide.model, routine_decide.tier) == (base, "default")

    recovery_decide = select_model(
        "decide", state={"consecutive_failures": 1}, default_model=base, escalation_model=strong
    )
    assert (recovery_decide.model, recovery_decide.tier) == (strong, "escalated")
