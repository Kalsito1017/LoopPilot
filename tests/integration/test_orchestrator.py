"""End-to-end orchestrator integration tests using real Chromium + fixture site."""

from __future__ import annotations

import copy

import pytest
from app.agents.orchestrator import Orchestrator
from app.database.models import ApprovalRequest, HumanInputRequest, LLMCall, Task, TaskEvent
from app.database.session import session_scope
from app.evaluation.definitions import get_benchmark, judge_benchmark_result
from app.execution.metrics import aggregate_metrics
from app.execution.task_manager import TaskManager
from sqlalchemy import select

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
async def test_encrypted_approval_payload_at_rest_and_resume(settings, browser_manager, event_bus):
    from app.config.crypto import ENCRYPTED_MARKER
    from app.execution.task_manager import serialize_approval
    from cryptography.fernet import Fernet

    settings.app_encryption_key = Fernet.generate_key().decode()
    b = get_benchmark("B10_human_authorization")
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Review Order")},
                    expected_outcome={
                        "assertions": [{"type": "text_present", "value": "Checkout"}]
                    },
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "button", name_contains="Confirm Purchase")},
                    expected_outcome={
                        "assertions": [{"type": "text_present", "value": "Purchase complete"}]
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "Purchase complete for the Mechanical Keyboard.",
                    "extracted": {},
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
    task, _, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["pending_approval"] is not None
    async with session_scope() as session:
        approval = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().one()
        assert set(approval.action.keys()) == {ENCRYPTED_MARKER}
        assert "Confirm Purchase" not in str(approval.action)
        decrypted_view = serialize_approval(
            approval, encryption_key=settings.app_encryption_key
        )
        assert decrypted_view["action"]["action"]["type"] == "click"
        unreadable_view = serialize_approval(approval, encryption_key="")
        assert "error" in unreadable_view["action"]
        manager = TaskManager(session, settings, event_bus)
        await manager.resolve_approval(approval.id, decision="approve")
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert "Purchase complete" in task.result["summary"]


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
    # Human input requests are resumable, so the browser context is kept while paused.
    assert await browser_manager.has_controller(task_id)
    assert task.state["pending_human_request"] is not None
    async with session_scope() as session:
        human_request = (
            await session.execute(
                select(HumanInputRequest).where(HumanInputRequest.task_id == task_id)
            )
        ).scalars().one()
        assert human_request.status == "PENDING"
    await browser_manager.close_task(task_id)


@pytest.mark.asyncio
async def test_request_human_resumes_with_guidance(settings, browser_manager, event_bus):
    criteria = [
        {"type": "text_present", "value": "Order #A100"},
        {"type": "field_equals", "path": "order_status", "value": "delivered"},
    ]
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "request_human",
                        "reason": "I need confirmation that the order status should be reported.",
                    }
                )
            ),
            plan_response(),
            decision_response(
                {
                    "type": "finish",
                    "result": "Order A100 status is delivered.",
                    "extracted": {"order_status": "delivered"},
                }
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Report the status of order A100.",
        start_path="/orders/A100",
        criteria=criteria,
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["pending_human_request"] is not None
    assert await browser_manager.has_controller(task_id)

    async with session_scope() as session:
        human_request = (
            await session.execute(
                select(HumanInputRequest).where(HumanInputRequest.task_id == task_id)
            )
        ).scalars().one()
        assert human_request.status == "PENDING"
        request_id = human_request.id
        manager = TaskManager(session, settings, event_bus)
        resolved, resumed_task = await manager.resolve_human_request(
            request_id,
            guidance=(
                "The order page shows the status is Delivered. Finish with extracted "
                "field order_status='delivered'."
            ),
        )
        assert str(resolved.status) == "RESOLVED"
        assert resumed_task.status == "CREATED"
        assert resolved.guidance and "Delivered" in resolved.guidance

    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, llm_calls = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result["extracted"]["order_status"] == "delivered"
    assert task.state["plan_revisions"] == 1
    assert task.state["human_guidance"][-1]["request_id"] == request_id
    assert "human_input_resolved" in event_types(events)
    # Human guidance was included in the re-planning prompt
    replan_prompt = provider.calls[2][-1]["content"]
    assert "order_status='delivered'" in replan_prompt or "Human guidance" in replan_prompt
    assert len(llm_calls) == 4
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_cancel_marks_human_request_cancelled(settings, browser_manager, event_bus):
    provider = ScriptedProvider(
        [
            plan_response(),
            decision_response(
                {"type": "request_human", "reason": "Need a human decision."}
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Report the status of order A100.",
        start_path="/orders/A100",
        criteria=[{"type": "text_present", "value": "Order #A100"}],
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert await browser_manager.has_controller(task_id)
    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        cancelled = await manager.cancel_task(task_id)
        assert cancelled.status == "CANCELLED"
        human_request = (
            await session.execute(
                select(HumanInputRequest).where(HumanInputRequest.task_id == task_id)
            )
        ).scalars().one()
        assert human_request.status == "CANCELLED"
    await browser_manager.close_task(task_id)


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
async def test_remember_action_persists_extracted_fields_until_finish(
    settings, browser_manager, event_bus
):
    provider = ScriptedProvider(
        [
            plan_response(),
            decision_response({"type": "remember", "fields": {"note": "kept", "code": "A1"}}),
            decision_response(
                {"type": "finish", "result": "Reported remembered facts.", "extracted": {"other": "x"}}
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Remember facts and finish.",
        start_path="/shop",
        criteria=[
            {"type": "text_present", "value": "Shop"},
            {"type": "field_equals", "path": "note", "value": "kept"},
            {"type": "field_equals", "path": "code", "value": "A1"},
            {"type": "field_equals", "path": "other", "value": "x"},
        ],
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result["extracted"] == {"note": "kept", "code": "A1", "other": "x"}
    assert any(e.type == "decision" and (e.data or {}).get("action", {}).get("type") == "remember" for e in events)


@pytest.mark.asyncio
async def test_observation_reuse_and_prompt_compaction(settings, browser_manager, event_bus):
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
                    }
                )
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "button", name="Search")},
                    expected_outcome={
                        "description": "search results",
                        "assertions": [{"type": "text_present", "value": "Search results"}],
                    },
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "Found Mechanical Keyboard at $89.99.",
                    "extracted": {},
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

    # Decision prompt for iteration 2 (after filling the same page) uses compact main-content
    # observation + compact state summary, while preserving elements and page content.
    second_decision_prompt = provider.calls[2][-1]["content"]
    assert "Observation mode: compact main-content snapshot" in second_decision_prompt
    assert "vs previous: URL unchanged" in second_decision_prompt
    assert "Execution state (structured memory):" in second_decision_prompt
    assert "Recent actions:" in second_decision_prompt
    assert "Search products" in second_decision_prompt
    assert "LoopFixtures Home Shop Jobs Docs" not in second_decision_prompt

    # Post-action observations are reused: only pre-iteration-1 + post screenshots are captured.
    screenshot_files = sorted(
        p.name for p in (settings.artifacts_path / task_id).iterdir() if p.is_file()
    )
    assert screenshot_files == ["iter_001.png", "iter_001_post.png", "iter_002_post.png"]
    observation_events = [e for e in events if e.type == "observation"]
    assert len(observation_events) == 3
    assert observation_events[1].data["screenshot_path"].endswith("iter_001_post.png")
    assert observation_events[2].data["screenshot_path"].endswith("iter_002_post.png")


@pytest.mark.asyncio
async def test_model_escalation_used_during_recovery(settings, browser_manager, event_bus):
    settings.llm_escalation_model = "strong-model"
    criteria = [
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
                        "assertions": [{"type": "url_contains", "value": "/docs/page/2"}]
                    },
                )
            ),
            # Premature finish -> failure + recovery
            decision_response(
                {
                    "type": "finish",
                    "result": "security@looppilot-fixture.test",
                    "extracted": {"security_email": "security@looppilot-fixture.test"},
                }
            ),
            dynamic(
                lambda msgs: decision_response(
                    {"type": "click", "ref": find_ref(msgs, "link", name="Next: Security")},
                    expected_outcome={
                        "assertions": [{"type": "url_contains", "value": "/docs/page/3"}]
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
        criteria=criteria,
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events, llm_calls = await load_task(task_id)
    assert task.status == "COMPLETED"
    # plan(default), click(default), finish(default -> rejected), recovery click(escalated),
    # then finish(default after success reset consecutive_failures).
    assert provider.models == [
        "scripted-test",
        "scripted-test",
        "scripted-test",
        "strong-model",
        "scripted-test",
    ]
    assert [c.model for c in llm_calls] == provider.models
    decision_events = [e for e in events if e.type == "decision"]
    recovery_decision = decision_events[2]
    assert recovery_decision.data["model"] == "strong-model"
    assert recovery_decision.data["tier"] == "escalated"
    plan_events = [e for e in events if e.type == "plan"]
    assert plan_events[0].data["model"] == "scripted-test"
    assert plan_events[0].data["tier"] == "default"

    async with session_scope() as session:
        metrics = await aggregate_metrics(session)
    usage_by_model = {entry["model"]: entry for entry in metrics["model_usage"]}
    assert usage_by_model["scripted-test"]["calls"] == 4
    assert usage_by_model["strong-model"]["calls"] == 1
    assert sum(entry["calls"] for entry in metrics["model_usage"]) == 5
    assert task.state["usage"]["cost_usd"] == pytest.approx(
        sum(entry["cost_usd"] for entry in metrics["model_usage"])
    )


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
