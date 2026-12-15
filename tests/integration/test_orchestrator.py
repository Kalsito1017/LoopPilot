"""End-to-end orchestrator integration tests using real Chromium + fixture site."""

from __future__ import annotations

import copy

import pytest
from sqlalchemy import func, select

from app.agents.orchestrator import Orchestrator
from app.database.models import ApprovalRequest, LLMCall, Task, TaskEvent
from app.database.session import session_scope
from app.evaluation.definitions import get_benchmark, judge_benchmark_result
from app.execution.task_manager import TaskManager
from tests.helpers import (
    ScriptedProvider,
    decision_response,
    dynamic,
    find_ref,
    plan_response,
)


async def create_task(settings, event_bus, *, objective, start_path, criteria, config=None):
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        task = await manager.create_task(
            objective=objective,
            start_url=settings.fixture_base_url + start_path,
            success_criteria=criteria,
            config=config or {},
            emit=False,
        )
        return task.id


async def run_task(task_id, settings, provider, browser_manager, event_bus):
    async with session_scope() as session:
        orchestrator = Orchestrator(
            settings=settings,
            session=session,
            provider=provider,
            browser_manager=browser_manager,
            event_bus=event_bus,
        )
        await orchestrator.run_task(task_id)


async def load_task(task_id):
    async with session_scope() as session:
        task = await session.get(Task, task_id)
        events = (
            await session.execute(
                select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.seq.asc())
            )
        ).scalars().all()
        llm_calls = (
            await session.execute(select(LLMCall).where(LLMCall.task_id == task_id))
        ).scalars().all()
        return task, list(events), list(llm_calls)


def event_types(events):
    return [e.type for e in events]


@pytest.mark.asyncio
async def test_search_task_completes_with_verification_and_usage(settings, browser_manager, event_bus):
    b = get_benchmark("B01_product_search")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "searchbox", name="Search products"),
                        "value": "Mechanical Keyboard",
                    },
                    completed_step_indices=[1],
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "click",
                        "ref": find_ref(msgs, "button", name="Search"),
                    },
                    expected_outcome={
                        "description": "search results shown",
                        "assertions": [{"type": "text_present", "value": "Search results"}],
                    },
                    completed_step_indices=[1],
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "finish",
                        "result": "Mechanical Keyboard is listed at $89.99 in the search results.",
                        "extracted": {},
                    },
                    completed_step_indices=[1, 2],
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, llm_calls = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result is not None
    assert "$89.99" in task.result["summary"]
    assert task.failure_category is None
    assert task.error is None
    assert task.state["iterations"] == 3
    assert task.state["browser_actions"] == 3  # start URL + fill + click
    assert task.state["successful_actions"] == 3
    assert task.state["failed_actions"] == 0
    assert task.state["usage"]["llm_calls"] == 4
    assert task.state["usage"]["total_tokens"] == 600
    assert task.state["usage"]["cost_usd"] > 0
    assert len(llm_calls) == 4
    assert sum(c.total_tokens for c in llm_calls) == 600
    assert provider.purposes == ["plan", "decide", "decide", "decide"]
    types = event_types(events)
    assert types[0] == "task_created"
    assert "plan" in types and "decision" in types and "action" in types
    assert "verification" in types and "final" in types
    assert task.completed_at is not None
    # Browser context is closed after terminal state
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_human_approval_pauses_and_resumes_to_completion(settings, browser_manager, event_bus):
    b = get_benchmark("B10_human_authorization")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Review Order")},
                    expected_outcome={
                        "description": "checkout page",
                        "assertions": [{"type": "text_present", "value": "Checkout"}],
                    },
                    completed_step_indices=[1],
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "click",
                        "ref": find_ref(msgs, "button", name_contains="Confirm Purchase"),
                    },
                    expected_outcome={
                        "description": "purchase complete",
                        "assertions": [{"type": "text_present", "value": "Purchase complete"}],
                    },
                    completed_step_indices=[2],
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "finish",
                        "result": "Purchase complete for the Mechanical Keyboard.",
                        "extracted": {},
                    },
                    completed_step_indices=[2],
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["pending_approval"] is not None
    assert task.state["pending_approval"]["action"]["type"] == "click"
    assert "purchase" in task.state["pending_approval"]["reason"].lower()
    assert task.state["browser"]["url"].endswith("/checkout/mechanical-keyboard")
    assert provider.purposes == ["plan", "decide", "decide"]  # stopped before finish
    assert "approval_requested" in event_types(events)
    # Browser context kept alive while waiting for approval
    assert await browser_manager.has_controller(task_id)

    async with session_scope() as session:
        approvals = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().all()
        assert len(approvals) == 1
        approval = approvals[0]
        assert approval.status == "PENDING"
        manager = TaskManager(session, settings, event_bus)
        resolved, resumed_task = await manager.resolve_approval(
            approval.id, decision="approve", note="Approved in test"
        )
        assert str(resolved.status) == "APPROVED"
        assert resumed_task.status == "CREATED"
        approval_id = approval.id

    # Resume the task (worker would enqueue this)
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result is not None
    assert "Purchase complete" in task.result["summary"]
    assert task.state["approval_history"][0]["decision"] == "APPROVED"
    assert task.state["approval_history"][0]["approval_id"] == approval_id
    assert provider.purposes == ["plan", "decide", "decide", "decide"]
    assert "approval_resolved" in event_types(events)
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_human_rejection_replans_and_does_not_execute_action(settings, browser_manager, event_bus):
    b = get_benchmark("B10_human_authorization")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Review Order")},
                    expected_outcome={
                        "desc": "checkout",
                        "assertions": [{"type": "text_present", "value": "Checkout"}],
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "button", name_contains="Confirm Purchase")},
                    expected_outcome={
                        "description": "purchase",
                        "assertions": [{"type": "text_present", "value": "Purchase complete"}],
                    },
                )
            ),
            # After rejection, the task is replanned, then the agent asks for a human
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "request_human",
                        "reason": "The human rejected the purchase action; stopping without purchasing.",
                    }
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["pending_approval"] is not None
    async with session_scope() as session:
        approval = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().one()
        manager = TaskManager(session, settings, event_bus)
        await manager.resolve_approval(approval.id, decision="reject", note="Not allowed")
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.result is None
    assert task.state["plan_revisions"] == 1
    assert task.state["approval_history"][-1]["decision"] == "REJECTED"
    assert task.state["rejection_context"] is None
    assert "rejected" in (task.error or "").lower()
    # The purchase click was never executed; page stayed on checkout
    urls = [e.data.get("url") for e in events if e.type == "action" and e.data.get("action")]
    assert not any("/purchase/" in str(u) for u in urls)


@pytest.mark.asyncio
async def test_finish_rejected_by_verification_recovers_and_completes(settings, browser_manager, event_bus):
    criterion = [
        {"type": "url_contains", "value": "/docs/page/3"},
        {"type": "text_present", "value": "security@looppilot-fixture.test"},
        {"type": "field_equals", "path": "security_email", "value": "security@looppilot-fixture.test"},
    ]
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Accounts")},
                    expected_outcome={
                        "description": "page 2",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}],
                    },
                    completed_step_indices=[1],
                )
            ),
            # Premature finish: page is still page 2 -> final verification must reject it
            decision_response(
                {
                    "type": "finish",
                    "result": "The email is security@looppilot-fixture.test",
                    "extracted": {"security_email": "security@looppilot-fixture.test"},
                }
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Security")},
                    expected_outcome={
                        "description": "page 3",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/3"}],
                    },
                    completed_step_indices=[1],
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "The security contact email is security@looppilot-fixture.test.",
                    "extracted": {"security_email": "security@looppilot-fixture.test"},
                },
                completed_step_indices=[1, 2],
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Navigate the help documentation to the final page and report the security contact email address.",
        start_path="/docs/page/1",
        criteria=criterion,
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, llm_calls = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result["extracted"]["security_email"] == "security@looppilot-fixture.test"
    assert task.state["failed_actions"] >= 1
    assert task.state["recovery_attempts"] >= 1
    assert task.state["iterations"] == 4
    assert task.state["consecutive_failures"] == 0
    assert len(llm_calls) == 5
    types = event_types(events)
    assert "failure" in types and "recovery" in types
    final_verifications = [e for e in events if e.type == "verification" and (e.data or {}).get("final")]
    assert len(final_verifications) >= 2
    assert final_verifications[0].data["passed"] is False
    assert final_verifications[-1].data["passed"] is True


@pytest.mark.asyncio
async def test_budget_exceeded_stops_cleanly(settings, browser_manager, event_bus):
    b = get_benchmark("B08_budget_exceeded")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Accounts")},
                    expected_outcome={
                        "description": "page 2",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}],
                    },
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
        config=copy.deepcopy(b["budget_overrides"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "FAILED"
    assert task.failure_category == "BUDGET_EXCEEDED"
    assert "budget" in (task.error or "").lower()
    assert task.state["iterations"] == 1
    assert len(provider.calls) == 2  # no extra LLM call after budget exceeded
    types = event_types(events)
    assert "budget" in types and "final" in types
    passed, reason = judge_benchmark_result(
        b,
        status=task.status,
        failure_category=task.failure_category,
        state=task.state,
        error=task.error,
        result=task.result,
    )
    assert passed, reason
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_unexpected_state_redirect_is_recovered(settings, browser_manager, event_bus):
    b = get_benchmark("B06_recover_unexpected_state")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Open Quarterly Report")},
                    expected_outcome={
                        "description": "report page",
                        "assertions": [{"type": "url_contains", "value": "/recover/report"}],
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Return to Report")},
                    expected_outcome={
                        "description": "report content",
                        "assertions": [{"type": "text_present", "value": "QRP-7741"}],
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "The quarterly report access code is QRP-7741.",
                    "extracted": {"access_code": "QRP-7741"},
                }
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.state["failed_actions"] >= 1
    assert task.state["recovery_attempts"] >= 1
    assert task.result["extracted"]["access_code"] == "QRP-7741"
    # First click went to the expired-session page, then recovered
    action_events = [e for e in events if e.type == "action" and not (e.data or {}).get("setup")]
    assert any("Session Expired" in ((e.data or {}).get("result", {}).get("url") or "") for e in action_events) or task.state["failed_actions"] == 1


@pytest.mark.asyncio
async def test_missing_element_requests_human_without_faking_success(settings, browser_manager, event_bus):
    b = get_benchmark("B05_missing_element")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "request_human",
                        "reason": (
                            "The order page says the invoice is not available yet and there is "
                            "no invoice download button, so I cannot download the invoice."
                        ),
                    }
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert "invoice" in (task.error or "").lower()
    assert task.result is None
    assert "human_requested" in event_types(events)
    passed, reason = judge_benchmark_result(
        b,
        status=task.status,
        failure_category=task.failure_category,
        state=task.state,
        error=task.error,
        result=task.result,
    )
    assert passed, reason
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_failed_form_submission_is_detected(settings, browser_manager, event_bus):
    b = get_benchmark("B07_failed_form_submission")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "textbox", name="Name"),
                        "value": "Alex",
                    }
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "textbox", name="Email"),
                        "value": "alex@example.test",
                    }
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "textbox", name="Message"),
                        "value": "Great service",
                    }
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "button", name="Submit Feedback")},
                    expected_outcome={
                        "description": "submission result page",
                        "assertions": [{"type": "text_present", "value": "Submission Failed"}],
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "request_human",
                        "reason": (
                            "The feedback form submission failed with a server error and no "
                            "confirmation was recorded."
                        ),
                    }
                )
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective=b["objective"],
        start_path=b["start_path"],
        criteria=copy.deepcopy(b["success_criteria"]),
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.result is None
    passed, reason = judge_benchmark_result(
        b,
        status=task.status,
        failure_category=task.failure_category,
        state=task.state,
        error=task.error,
        result=task.result,
    )
    assert passed, reason
    assert task.state["browser_actions"] == 5  # start page + 3 fills + 1 click
    assert task.state["successful_actions"] == 5


@pytest.mark.asyncio
async def test_stale_ref_triggers_reinspect_recovery(settings, browser_manager, event_bus):
    provider = ScriptedProvider(
        [
            plan_response(),
            decision_response(
                {"type": "click", "ref": "e999"},
                expected_outcome={
                    "description": "page 2",
                    "assertions": [{"type": "url_contains", "value": "/docs/page/2"}],
                },
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Accounts")},
                    expected_outcome={
                        "description": "page 2",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}],
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Security")},
                    expected_outcome={
                        "description": "page 3",
                        "assertions": [{"type": "url_contains", "value": "/docs/page/3"}],
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "security@looppilot-fixture.test",
                    "extracted": {"security_email": "security@looppilot-fixture.test"},
                }
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Find the security contact email on the final documentation page.",
        start_path="/docs/page/1",
        criteria=[
            {"type": "url_contains", "value": "/docs/page/3"},
            {"type": "text_present", "value": "security@looppilot-fixture.test"},
            {"type": "field_equals", "path": "security_email", "value": "security@looppilot-fixture.test"},
        ],
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    failures = [e for e in events if e.type == "failure"]
    assert failures and failures[0].data["category"] == "INVALID_ACTION"
    recoveries = [e for e in events if e.type == "recovery"]
    assert recoveries and recoveries[0].data["strategy"] == "REINSPECT"
    assert task.state["recovery_attempts"] >= 1
