"""Integration tests for plan approval, step-through/manual pause, and editable approvals."""

from __future__ import annotations

import copy

import pytest
from app.agents.orchestrator import Orchestrator
from app.database.models import ApprovalRequest, Task, TaskEvent
from app.database.session import session_scope
from app.execution.task_manager import TaskManager
from sqlalchemy import select

from tests.helpers import ScriptedProvider, decision_response, dynamic, find_ref, plan_response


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
        return task, list(events)


@pytest.mark.asyncio
async def test_plan_approval_with_edits_resumes_and_completes(settings, browser_manager, event_bus):
    criteria = [
        {"type": "url_contains", "value": "/docs/page/3"},
        {"type": "text_present", "value": "security@looppilot-fixture.test"},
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
        objective="Find the security contact email on the final docs page.",
        start_path="/docs/page/1",
        criteria=copy.deepcopy(criteria),
        config={"require_plan_approval": True},
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.error == "Plan approval required"
    assert len(provider.calls) == 1  # planning only, no actions before approval
    assert await browser_manager.has_controller(task_id)
    assert not any(e.type == "action" and not (e.data or {}).get("setup") for e in events)

    edited_steps = [
        "Open the help documentation",
        "Move to page 2",
        "Move to page 3",
        "Report the security email",
    ]
    edited_criteria = copy.deepcopy(criteria) + [
        {
            "type": "field_equals",
            "path": "security_email",
            "value": "security@looppilot-fixture.test",
        }
    ]
    async with session_scope() as session:
        approval = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().one()
        assert approval.kind == "plan"
        manager = TaskManager(session, settings, event_bus)
        resolved, resumed = await manager.resolve_approval(
            approval.id,
            decision="approve",
            note="Edited before approval",
            edited_plan=edited_steps,
            edited_criteria=edited_criteria,
        )
        assert str(resolved.status) == "APPROVED"
        assert resumed.status == "CREATED"
        assert [s["description"] for s in resumed.plan["steps"]] == edited_steps
        assert resumed.success_criteria == edited_criteria

    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.result["extracted"]["security_email"] == "security@looppilot-fixture.test"
    assert task.state["plan_approved_revision"] == 0
    assert task.state["approval_history"][-1]["kind"] == "plan"
    assert task.state["approval_history"][-1]["edited_plan"] is True
    assert task.state["approval_history"][-1]["edited_criteria"] is True
    assert len(provider.purposes) == 4  # plan + 3 decisions
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_plan_rejection_stops_task_without_actions(settings, browser_manager, event_bus):
    provider = ScriptedProvider([plan_response()])
    task_id = await create_task(
        settings,
        event_bus,
        objective="Search the shop for Mechanical Keyboard.",
        start_path="/shop",
        criteria=[{"type": "text_present", "value": "Mechanical Keyboard"}],
        config={"require_plan_approval": True},
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    async with session_scope() as session:
        approval = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().one()
        manager = TaskManager(session, settings, event_bus)
        resolved, rejected_task = await manager.resolve_approval(
            approval.id, decision="reject", note="Too risky"
        )
        assert str(resolved.status) == "REJECTED"
        assert rejected_task.status == "FAILED"
        assert "Too risky" in (rejected_task.error or "")
        assert rejected_task.failure_category is None
    await browser_manager.close_task(task_id)
    task, events = await load_task(task_id)
    assert task.status == "FAILED"
    assert not any(e.type == "decision" for e in events)
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_step_mode_pauses_after_each_iteration_and_resumes(settings, browser_manager, event_bus):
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
        objective="Navigate docs and report the security email.",
        start_path="/docs/page/1",
        criteria=[
            {"type": "url_contains", "value": "/docs/page/3"},
            {"type": "text_present", "value": "security@looppilot-fixture.test"},
            {"type": "field_equals", "path": "security_email", "value": "security@looppilot-fixture.test"},
        ],
        config={"step_mode": True},
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["step_pause"] is not None
    assert task.state["step_pause"]["iteration"] == 1
    assert task.state["iterations"] == 1
    assert await browser_manager.has_controller(task_id)
    assert len(provider.purposes) == 2  # plan + first decision

    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        resumed = await manager.resume_task(task_id)
        assert resumed.status == "CREATED"
        assert resumed.state["step_pause"] is None
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["step_pause"]["iteration"] == 2
    assert task.state["iterations"] == 2
    assert len(provider.purposes) == 3

    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        await manager.resume_task(task_id)
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.state["iterations"] == 3
    assert len(provider.purposes) == 4
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_manual_pause_request_and_resume(settings, browser_manager, event_bus):
    provider = ScriptedProvider(
        [
            plan_response(),
            decision_response(
                {"type": "finish", "result": "Shop page confirmed.", "extracted": {}}
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Confirm the shop page loads.",
        start_path="/shop",
        criteria=[{"type": "text_present", "value": "Shop"}],
    )
    # Simulate an actively running task receiving a cooperative pause request.
    async with session_scope() as session:
        task = await session.get(Task, task_id)
        task.status = "RUNNING"
        await session.commit()
        manager = TaskManager(session, settings, event_bus)
        paused_request = await manager.request_pause(task_id)
        assert paused_request.status == "RUNNING"
        assert paused_request.state["pause_requested"] is True

    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, events = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    assert task.state["manual_pause"] is True
    assert task.state["iterations"] == 0
    assert len(provider.calls) == 0
    assert await browser_manager.has_controller(task_id)
    assert any(e.type == "checkpoint" for e in events)

    async with session_scope() as session:
        manager = TaskManager(session, settings, event_bus)
        resumed = await manager.resume_task(task_id)
        assert resumed.status == "CREATED"
        # Resolving approval/human request via resume is rejected while paused? resume clears manual pause.
        with pytest.raises(ValueError):
            await manager.resume_task(task_id)  # no longer NEEDS_HUMAN

    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert len(provider.calls) == 2
    assert not await browser_manager.has_controller(task_id)


@pytest.mark.asyncio
async def test_editable_action_approval_validates_and_executes_edited_value(
    settings, browser_manager, event_bus
):
    provider = ScriptedProvider(
        [
            plan_response(),
            dynamic(
                lambda msgs: decision_response(
                    {
                        "type": "fill",
                        "ref": find_ref(msgs, "textbox", name="New password"),
                        "value": "InitialPass123",
                    }
                )
            ),
            decision_response(
                {
                    "type": "finish",
                    "result": "New password field completed.",
                    "extracted": {},
                }
            ),
        ]
    )
    task_id = await create_task(
        settings,
        event_bus,
        objective="Enter a new password in the New password field.",
        start_path="/forms/password",
        criteria=[{"type": "text_present", "value": "New password"}],
    )
    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "NEEDS_HUMAN"
    async with session_scope() as session:
        approval = (
            await session.execute(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id))
        ).scalars().one()
        manager = TaskManager(session, settings, event_bus)
        # Editing to a different action type is rejected before changing approval state.
        with pytest.raises(ValueError):
            await manager.resolve_approval(
                approval.id,
                decision="approve",
                edited_action={"type": "navigate", "url": "https://evil.example/x"},
            )
        await session.refresh(approval)
        assert approval.status == "PENDING"
        original_action = approval.action["action"]
        cleaned_ref = original_action["ref"]
        resolved, resumed = await manager.resolve_approval(
            approval.id,
            decision="approve",
            edited_action={"type": "fill", "ref": cleaned_ref, "value": "EditedPass456"},
            note="Use stronger password",
        )
        assert str(resolved.status) == "APPROVED"
        assert resumed.state["approved_approval_id"] == approval.id
        assert resolved.action["action"]["value"] == "EditedPass456"
        assert not hasattr(resumed, "approved_action") or resumed.state.get("approved_action") is None

    await run_task(task_id, settings, provider, browser_manager, event_bus)
    task, _ = await load_task(task_id)
    assert task.status == "COMPLETED"
    assert task.state["approval_history"][-1]["edited_action"] == {
        "type": "fill",
        "value_edited": True,
    }
    assert not await browser_manager.has_controller(task_id)
