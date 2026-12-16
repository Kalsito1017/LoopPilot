"""Agent orchestrator: deterministic Observe → Think → Act → Verify → Repeat loop."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.decider import DecisionMaker, validate_decision
from app.agents.errors import AgentOutputError
from app.agents.memory import (
    append_failure,
    append_recent_action,
    merge_step_indices,
    record_verification,
    update_usage,
)
from app.agents.planner import Planner
from app.agents.state import action_summary, normalize_state, public_action
from app.browser.controller import ActionExecutionError, BrowserManager
from app.browser.policy import PolicyEngine
from app.config.crypto import decrypt_payload, encrypt_payload
from app.config.logging import get_logger
from app.config.redaction import redact_text, redact_value
from app.database.models import ApprovalRequest, HumanInputRequest, LLMCall, Task, new_id, now_utc
from app.domain import (
    BROWSER_ACTION_TYPES,
    ActionType,
    ApprovalStatus,
    EventType,
    FailureCategory,
    HumanRequestStatus,
    RecoveryStrategy,
    TaskStatus,
    VerificationOutcome,
)
from app.execution.budget import BudgetConfig, budget_from_config, check_budget
from app.execution.events import EventBus, add_event, serialize_event
from app.models.provider import LLMError, LLMProvider, LLMResponse
from app.models.routing import select_model
from app.verification.engine import VerificationEngine
from app.verification.recovery import RecoveryEngine, action_fingerprint

logger = get_logger(__name__)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return _as_utc(parsed)
    except (ValueError, TypeError):
        return None


class Orchestrator:
    """Executes a single task through the bounded agent loop."""

    def __init__(
        self,
        *,
        settings: Any,
        session: AsyncSession,
        provider: LLMProvider,
        browser_manager: BrowserManager,
        event_bus: EventBus,
        recovery_engine: RecoveryEngine | None = None,
        verification_engine: VerificationEngine | None = None,
        policy_engine: PolicyEngine | None = None,
    ) -> None:
        self.settings = settings
        self.session = session
        self.provider = provider
        self.browser_manager = browser_manager
        self.event_bus = event_bus
        self.verification = verification_engine or VerificationEngine()
        self.policy = policy_engine or PolicyEngine(
            allowed_domains=settings.allowed_domain_list,
            sensitive_patterns=settings.sensitive_pattern_list,
            approval_required_enabled=settings.approval_required_enabled,
        )
        self.planner = Planner(provider, settings)
        self.decider = DecisionMaker(provider, settings)
        self.recovery_engine = recovery_engine

    # ------------------------------------------------------------------ utils
    def _now(self) -> datetime:
        return now_utc()

    def _elapsed_seconds(self, task: Task) -> float:
        if task.started_at is None:
            return 0.0
        started = _as_utc(task.started_at)
        return max(0.0, (self._now() - started).total_seconds())

    async def _commit(
        self,
        task: Task,
        state: dict[str, Any],
        *,
        event_type: str | None = None,
        iteration: int | None = None,
        message: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        task.state = copy.deepcopy(state)
        task.updated_at = self._now()
        event_payload: dict[str, Any] | None = None
        if event_type is not None:
            safe_data = redact_value(data or {})
            event = await add_event(
                self.session,
                task_id=task.id,
                event_type=str(event_type),
                iteration=iteration,
                message=redact_text(message) if message else None,
                data=safe_data,
            )
            event_payload = serialize_event(event)
        await self.session.commit()
        if event_payload is not None:
            await self.event_bus.publish(task.id, event_payload)
        return event_payload

    def _observation_summary(self, obs: dict[str, Any], *, max_text: int = 2000) -> dict[str, Any]:
        return {
            "url": obs.get("url", ""),
            "title": obs.get("title", ""),
            "headings": obs.get("headings") or [],
            "elements": obs.get("elements") or [],
            "frames": obs.get("frames") or [],
            "tabs": obs.get("tabs") or [],
            "text_excerpt": (obs.get("text") or "")[:max_text],
            "screenshot_path": obs.get("screenshot_path"),
            "captured_at": obs.get("captured_at"),
            "text_truncated": obs.get("text_truncated"),
        }

    def _post_observation_snapshot(self, obs: dict[str, Any]) -> dict[str, Any]:
        return {
            "url": obs.get("url", ""),
            "title": obs.get("title", ""),
            "headings": obs.get("headings") or [],
            "element_count": len(obs.get("elements") or []),
            "text_excerpt": (obs.get("text") or "")[:600],
            "screenshot_path": obs.get("screenshot_path"),
        }

    async def _record_llm_error(
        self, task: Task, purpose: str, error: LLMError, *, model: str | None = None
    ) -> None:
        self.session.add(
            LLMCall(
                task_id=task.id,
                purpose=purpose,
                provider=self.provider.name,
                model=model or self.provider.model,
                status="error",
                error=redact_text(error.message)[:1000],
                latency_ms=error.latency_ms,
            )
        )
        await self.session.flush()

    def _usage_callback(self, task: Task, state: dict[str, Any]):
        async def _on_usage(purpose: str, response: LLMResponse) -> None:
            usage = response.usage
            update_usage(state, usage.model_dump())
            self.session.add(
                LLMCall(
                    task_id=task.id,
                    purpose=purpose,
                    provider=response.provider or self.provider.name,
                    model=response.model or self.provider.model,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                    cost_usd=usage.cost_usd,
                    latency_ms=response.latency_ms,
                    status="success",
                )
            )
            await self.session.flush()

        return _on_usage

    # ----------------------------------------------------------- failure flow
    async def _fail_task(
        self,
        task: Task,
        state: dict[str, Any],
        *,
        category: FailureCategory,
        message: str,
        iteration: int | None = None,
    ) -> None:
        final_message = redact_text(message)
        task.status = str(TaskStatus.FAILED)
        task.error = final_message
        task.failure_category = str(category)
        task.claimed_by = None
        task.heartbeat_at = None
        task.lease_expires_at = None
        task.completed_at = self._now()
        state["final_result"] = {
            "status": str(TaskStatus.FAILED),
            "failure_category": str(category),
            "error": final_message,
        }
        append_failure(
            state,
            {
                "iteration": iteration,
                "category": str(category),
                "outcome": str(VerificationOutcome.PERMANENT_FAILURE),
                "message": final_message[:1000],
            },
        )
        await self._commit(
            task,
            state,
            event_type=EventType.FINAL,
            iteration=iteration,
            message=final_message,
            data=state["final_result"],
        )

    async def _handle_failure(
        self,
        *,
        task: Task,
        state: dict[str, Any],
        controller: Any,
        iteration: int,
        category: FailureCategory | str,
        outcome: VerificationOutcome | str,
        message: str,
        action_key: str,
        public_act: dict[str, Any] | None = None,
    ) -> str:
        """Record failure, apply recovery strategy. Returns continue|stop|human."""
        category_enum = FailureCategory(str(category))
        outcome_enum = VerificationOutcome(str(outcome))

        state["failed_actions"] = int(state.get("failed_actions", 0)) + 1
        state["consecutive_failures"] = int(state.get("consecutive_failures", 0)) + 1
        retry_counts = dict(state.get("retry_counts") or {})
        retry_counts[action_key] = int(retry_counts.get(action_key, 0)) + 1
        state["retry_counts"] = retry_counts
        append_failure(
            state,
            {
                "iteration": iteration,
                "category": str(category_enum),
                "outcome": str(outcome_enum),
                "message": redact_text(message)[:1000],
                "action": public_act,
            },
        )
        await self._commit(
            task,
            state,
            event_type=EventType.FAILURE,
            iteration=iteration,
            message=message[:500],
            data={
                "category": str(category_enum),
                "outcome": str(outcome_enum),
                "message": message[:1500],
                "action": public_act,
                "action_key": action_key,
                "retry_count": retry_counts[action_key],
                "consecutive_failures": state["consecutive_failures"],
            },
        )

        if self.recovery_engine is None:
            self.recovery_engine = RecoveryEngine(
                retry_base_delay_seconds=self.settings.retry_base_delay_seconds
            )
        recovery_engine = self.recovery_engine
        decision = recovery_engine.decide(
            failure_category=category_enum,
            outcome=outcome_enum,
            action_key=action_key,
            retry_counts=retry_counts,
            plan_revisions=int(state.get("plan_revisions", 0)),
            safe_resets=int(state.get("safe_resets", 0)),
            has_safe_state=bool(state.get("last_known_good_url")),
            message=message,
        )
        strategy = decision.strategy
        if strategy not in {RecoveryStrategy.STOP, RecoveryStrategy.REQUEST_HUMAN}:
            state["recovery_attempts"] = int(state.get("recovery_attempts", 0)) + 1

        recovery_data: dict[str, Any] = {
            "strategy": str(strategy),
            "reason": decision.reason,
            "delay_seconds": decision.delay_seconds,
            "action_key": action_key,
            "failure_category": str(category_enum),
            "retry_count": retry_counts[action_key],
            **decision.details,
        }

        if strategy in {RecoveryStrategy.RETRY, RecoveryStrategy.REINSPECT}:
            await self._commit(
                task,
                state,
                event_type=EventType.RECOVERY,
                iteration=iteration,
                message=decision.reason,
                data=recovery_data,
            )
            if decision.delay_seconds > 0:
                await asyncio.sleep(decision.delay_seconds)
            return "continue"

        if strategy in {RecoveryStrategy.REPLAN, RecoveryStrategy.FIND_ALTERNATIVE_SELECTOR}:
            state["needs_replan"] = True
            await self._commit(
                task,
                state,
                event_type=EventType.RECOVERY,
                iteration=iteration,
                message=decision.reason,
                data=recovery_data,
            )
            return "continue"

        if strategy == RecoveryStrategy.RETURN_TO_SAFE_STATE:
            target = state.get("last_known_good_url")
            state["safe_resets"] = int(state.get("safe_resets", 0)) + 1
            recovery_data["target_url"] = target
            reset_ok = False
            reset_error: str | None = None
            if target and self.policy.is_url_allowed(str(target)):
                try:
                    await controller.goto(str(target))
                    reset_ok = True
                except ActionExecutionError as exc:
                    reset_error = exc.message
            recovery_data["reset_ok"] = reset_ok
            if reset_error:
                recovery_data["reset_error"] = reset_error
            if int(state.get("plan_revisions", 0)) < recovery_engine.max_plan_revisions:
                state["needs_replan"] = True
            state["needs_fresh_observation"] = True
            await self._commit(
                task,
                state,
                event_type=EventType.RECOVERY,
                iteration=iteration,
                message=decision.reason,
                data=recovery_data,
            )
            return "continue"

        if strategy == RecoveryStrategy.REQUEST_HUMAN:
            task.status = str(TaskStatus.NEEDS_HUMAN)
            task.error = redact_text(message)
            task.failure_category = str(category_enum)
            recovery_data["resulting_status"] = str(TaskStatus.NEEDS_HUMAN)
            await self._commit(
                task,
                state,
                event_type=EventType.RECOVERY,
                iteration=iteration,
                message=decision.reason,
                data=recovery_data,
            )
            await self._commit(
                task,
                state,
                event_type=EventType.STATUS,
                iteration=iteration,
                message="Task requires human intervention",
                data={"status": str(TaskStatus.NEEDS_HUMAN), "reason": decision.reason},
            )
            return "human"

        # STOP — unrecoverable / budget / safety
        recovery_data["resulting_status"] = str(TaskStatus.FAILED)
        await self._commit(
            task,
            state,
            event_type=EventType.RECOVERY,
            iteration=iteration,
            message=decision.reason,
            data=recovery_data,
        )
        await self._fail_task(
            task,
            state,
            category=category_enum,
            message=message,
            iteration=iteration,
        )
        return "stop"

    # ----------------------------------------------------------- action exec
    async def _execute_action(
        self, controller: Any, action: dict[str, Any], state: dict[str, Any]
    ) -> dict[str, Any]:
        kind = action["type"]
        if kind == ActionType.NAVIGATE:
            return await controller.goto(action["url"])
        if kind == ActionType.CLICK:
            return await controller.click(
                action["ref"],
                dialog_action=action.get("dialog_action"),
                dialog_prompt_text=action.get("dialog_prompt_text"),
            )
        if kind == ActionType.FILL:
            return await controller.fill(action["ref"], action["value"])
        if kind == ActionType.SELECT:
            return await controller.select(action["ref"], action["value"])
        if kind == ActionType.PRESS:
            return await controller.press(
                action["ref"],
                action.get("key", "Enter"),
                dialog_action=action.get("dialog_action"),
                dialog_prompt_text=action.get("dialog_prompt_text"),
            )
        if kind == ActionType.UPLOAD:
            return await controller.upload(action["ref"], action["filename"])
        if kind == ActionType.SWITCH_TAB:
            return await controller.switch_tab(int(action["index"]))
        if kind == ActionType.CLOSE_TAB:
            return await controller.close_tab()
        if kind == ActionType.REMEMBER:
            fields = dict(action.get("fields") or {})
            extracted = dict(state.get("extracted") or {})
            extracted.update(fields)
            state["extracted"] = extracted
            return {
                "remembered_fields": list(fields.keys()),
                "extracted_keys": list(extracted.keys()),
            }
        if kind == ActionType.SCROLL:
            return await controller.scroll(action.get("direction", "down"), action.get("amount", 600))
        if kind == ActionType.WAIT:
            return await controller.wait(action.get("milliseconds", 500))
        if kind == ActionType.BACK:
            return await controller.back()
        if kind == ActionType.SAVE_RESULTS:
            items = list(action.get("items") or [])
            saved = list(state.get("saved_results") or [])
            saved.extend(items)
            state["saved_results"] = saved
            return {"added": len(items), "saved_count": len(saved)}
        raise ActionExecutionError(
            f"Unsupported action type {kind!r}", category=FailureCategory.INVALID_ACTION
        )

    async def _terminal(
        self,
        task: Task,
        state: dict[str, Any],
        *,
        status: TaskStatus,
        iteration: int,
        message: str,
        data: dict[str, Any],
        result: dict[str, Any] | None = None,
        error: str | None = None,
        failure_category: FailureCategory | str | None = None,
    ) -> None:
        task.status = str(status)
        task.updated_at = self._now()
        if status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            task.claimed_by = None
            task.heartbeat_at = None
            task.lease_expires_at = None
        if result is not None:
            task.result = result
        if error is not None:
            task.error = error
        if failure_category is not None:
            task.failure_category = str(failure_category)
        if status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            task.completed_at = self._now()
        await self._commit(
            task,
            state,
            event_type=EventType.FINAL,
            iteration=iteration,
            message=message,
            data=data,
        )
        await self._commit(
            task,
            state,
            event_type=EventType.STATUS,
            iteration=iteration,
            message=f"Task status: {status}",
            data={"status": str(status)},
        )

    # ---------------------------------------------------------------- main
    async def run_task(self, task_id: str) -> None:
        task = await self.session.get(Task, task_id)
        if task is None:
            return
        if task.status in {
            str(TaskStatus.COMPLETED),
            str(TaskStatus.FAILED),
            str(TaskStatus.CANCELLED),
        }:
            return
        if task.status == str(TaskStatus.NEEDS_HUMAN):
            # Awaiting human approval or intervention; only resumed after explicit resolution.
            return

        state = normalize_state(task.state, start_url=task.start_url)
        budget: BudgetConfig = budget_from_config(task.config, self.settings)
        if self.recovery_engine is None:
            self.recovery_engine = RecoveryEngine(
                max_retries_per_action=budget.max_retries_per_action,
                retry_base_delay_seconds=self.settings.retry_base_delay_seconds,
            )

        now = self._now()
        state["started_at"] = state.get("started_at") or now.isoformat()
        task.started_at = task.started_at or now
        # Shift execution clock by time spent paused for human approval.
        paused_at = _parse_iso(state.get("paused_at"))
        if paused_at is not None:
            pause_delta = max(0.0, (now - paused_at).total_seconds())
            task.started_at = _as_utc(task.started_at) + _as_duration(pause_delta)
            state["paused_at"] = None
        task.model_provider = self.provider.name
        task.model_name = self.provider.model
        task.status = str(TaskStatus.RUNNING)
        task.updated_at = now

        keep_browser_open = False
        controller: Any = None
        try:
            await self._commit(
                task,
                state,
                event_type=EventType.STATUS,
                iteration=0,
                message="Running",
                data={
                    "status": str(TaskStatus.RUNNING),
                    "provider": self.provider.name,
                    "model": self.provider.model,
                    "budget": budget.to_dict(),
                },
            )

            controller = await self.browser_manager.get_or_create(task.id)

            # Initial navigation to the start URL (setup step, verified via HTTP status)
            page_url = ""
            try:
                page_url = controller.page.url
            except Exception:  # noqa: BLE001
                page_url = "about:blank"
            fresh_page = page_url in {"", "about:blank"}
            if task.start_url and (not state.get("browser_initialized") or fresh_page):
                if not self.policy.is_url_allowed(task.start_url):
                    await self._fail_task(
                        task,
                        state,
                        category=FailureCategory.SAFETY_VIOLATION,
                        message=f"Start URL {task.start_url!r} is not permitted by the domain allowlist",
                        iteration=0,
                    )
                    return
                try:
                    nav_result = await controller.goto(task.start_url)
                except ActionExecutionError as exc:
                    await self._fail_task(
                        task,
                        state,
                        category=exc.category,
                        message=f"Failed to open start URL: {exc.message}",
                        iteration=0,
                    )
                    return
                state["browser_initialized"] = True
                state["last_known_good_url"] = task.start_url
                state["browser_actions"] = int(state.get("browser_actions", 0)) + 1
                state["successful_actions"] = int(state.get("successful_actions", 0)) + 1
                state["browser"] = {"url": nav_result.get("url", task.start_url), "title": ""}
                await self._commit(
                    task,
                    state,
                    event_type=EventType.ACTION,
                    iteration=0,
                    message=f"Opened start URL {task.start_url}",
                    data={
                        "action": {"type": "navigate", "url": task.start_url},
                        "result": nav_result,
                        "setup": True,
                    },
                )

            last_iteration_observation: dict[str, Any] | None = None
            cached_post_observation: dict[str, Any] | None = None
            while True:
                await self.session.refresh(task)
                if task.status == str(TaskStatus.CANCELLED):
                    return
                if task.status in {str(TaskStatus.COMPLETED), str(TaskStatus.FAILED)}:
                    return
                if task.status == str(TaskStatus.NEEDS_HUMAN):
                    # Only happens if something external changed status while running.
                    return

                state = normalize_state(task.state, start_url=task.start_url)
                if self.recovery_engine is None:
                    self.recovery_engine = RecoveryEngine(
                        max_retries_per_action=budget.max_retries_per_action,
                        retry_base_delay_seconds=self.settings.retry_base_delay_seconds,
                    )

                usage = state.get("usage") or {}
                budget_check = check_budget(
                    budget,
                    iterations=int(state.get("iterations", 0)),
                    elapsed_seconds=self._elapsed_seconds(task),
                    tokens_used=int(usage.get("total_tokens", 0)),
                    cost_usd=float(usage.get("cost_usd", 0.0)),
                    consecutive_failures=int(state.get("consecutive_failures", 0)),
                )
                if budget_check.exceeded:
                    message = "Execution budget exceeded: " + "; ".join(budget_check.reasons)
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.BUDGET,
                        iteration=int(state.get("iterations", 0)),
                        message=message,
                        data={**budget_check.snapshot, "reasons": budget_check.reasons},
                    )
                    await self._fail_task(
                        task,
                        state,
                        category=FailureCategory.BUDGET_EXCEEDED,
                        message=message,
                        iteration=int(state.get("iterations", 0)),
                    )
                    return

                now_pause = self._now()
                if state.get("pause_requested"):
                    state["pause_requested"] = False
                    state["manual_pause"] = True
                    state["paused_at"] = now_pause.isoformat()
                    state["checkpoint"] = {
                        "type": "manual",
                        "iteration": int(state.get("iterations", 0)),
                    }
                    task.status = str(TaskStatus.NEEDS_HUMAN)
                    task.error = "Paused by operator"
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.CHECKPOINT,
                        iteration=int(state.get("iterations", 0)),
                        message="Task paused by operator",
                        data={
                            "status": str(TaskStatus.NEEDS_HUMAN),
                            "reason": "manual_pause",
                            "iteration": int(state.get("iterations", 0)),
                        },
                    )
                    keep_browser_open = True
                    return

                step_mode = bool((task.config or {}).get("step_mode"))
                if step_mode and state.get("step_executed_since_resume"):
                    iteration_done = int(state.get("iterations", 0))
                    state["step_pause"] = {
                        "type": "step",
                        "iteration": iteration_done,
                        "completed_steps": list(state.get("completed_steps") or []),
                        "next_iteration": iteration_done + 1,
                    }
                    state["paused_at"] = now_pause.isoformat()
                    state["step_executed_since_resume"] = False
                    task.status = str(TaskStatus.NEEDS_HUMAN)
                    task.error = f"Paused (step-through) after iteration {iteration_done}"
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.CHECKPOINT,
                        iteration=iteration_done,
                        message=f"Step-through checkpoint after iteration {iteration_done}",
                        data={
                            "status": str(TaskStatus.NEEDS_HUMAN),
                            "reason": "step_mode",
                            "iteration": iteration_done,
                            "completed_steps": state["step_pause"]["completed_steps"],
                            "next_iteration": iteration_done + 1,
                        },
                    )
                    keep_browser_open = True
                    return

                iteration = int(state.get("iterations", 0)) + 1
                state["iterations"] = iteration
                if step_mode:
                    state["step_executed_since_resume"] = True

                # --- 1. Observe -------------------------------------------------
                if state.pop("needs_fresh_observation", False):
                    cached_post_observation = None
                previous_observation = last_iteration_observation
                if cached_post_observation is not None:
                    # Reuse the verified post-action observation from the previous iteration.
                    observation = cached_post_observation
                    cached_post_observation = None
                else:
                    try:
                        observation = await controller.observe(iteration)
                    except Exception as exc:  # noqa: BLE001
                        observe_category = (
                            exc.category if isinstance(exc, ActionExecutionError) else FailureCategory.BROWSER_ERROR
                        )
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=observe_category,
                            outcome=(
                                VerificationOutcome.PERMANENT_FAILURE
                                if observe_category == FailureCategory.SAFETY_VIOLATION
                                else VerificationOutcome.RETRYABLE_FAILURE
                            ),
                            message=f"Observation failed: {exc}",
                            action_key="observe",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return
                last_iteration_observation = observation

                state["browser"] = {
                    "url": observation.get("url", ""),
                    "title": observation.get("title", ""),
                }
                await self._commit(
                    task,
                    state,
                    event_type=EventType.OBSERVATION,
                    iteration=iteration,
                    message=f"Observed {observation.get('url', '')}",
                    data=self._observation_summary(observation),
                )

                # --- 2. Plan (initial or replan) --------------------------------
                if not (state.get("plan") or {}).get("steps") or state.get("needs_replan"):
                    was_replan = bool((state.get("plan") or {}).get("steps"))
                    task.status = str(TaskStatus.PLANNING)
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.STATUS,
                        iteration=iteration,
                        message="Planning" if not was_replan else "Replanning",
                        data={"status": str(TaskStatus.PLANNING), "revision": int(state.get("plan_revisions", 0))},
                    )
                    failure_context_parts: list[str] = []
                    human_guidance = state.get("human_guidance") or []
                    if human_guidance:
                        failure_context_parts.append(
                            "Human guidance provided while the task was paused (authoritative instruction): "
                            + _json_preview(human_guidance[-1], 1500)
                        )
                    if state.get("rejection_context"):
                        rejection = state["rejection_context"]
                        failure_context_parts.append(
                            "A human rejected a previously proposed action: "
                            + _json_preview(rejection, 1200)
                        )
                    last_failures = (state.get("failures") or [])[-2:]
                    if last_failures:
                        failure_context_parts.append(
                            "Recent failure(s): " + _json_preview(last_failures, 1800)
                        )
                    failure_context = "\n".join(failure_context_parts) or None
                    plan_purpose = "replan" if was_replan else "plan"
                    plan_selection = select_model(
                        plan_purpose,
                        state=state,
                        default_model=self.provider.model,
                        escalation_model=self.settings.llm_escalation_model,
                    )
                    try:
                        plan_result = await self.planner.create_plan(
                            objective=task.objective,
                            start_url=task.start_url,
                            observation=observation,
                            state=state,
                            provided_criteria=list(task.success_criteria or []) or None,
                            failure_context=failure_context,
                            purpose=plan_purpose,
                            on_usage=self._usage_callback(task, state),
                            model=plan_selection.model,
                        )
                    except LLMError as exc:
                        await self._record_llm_error(task, "plan", exc, model=plan_selection.model)
                        outcome = (
                            VerificationOutcome.PERMANENT_FAILURE
                            if not exc.retryable and exc.category == FailureCategory.MODEL_ERROR
                            else VerificationOutcome.RETRYABLE_FAILURE
                        )
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=exc.category,
                            outcome=outcome,
                            message=exc.message,
                            action_key="planner",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return
                    except AgentOutputError as exc:
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=exc.category,
                            outcome=VerificationOutcome.RETRYABLE_FAILURE,
                            message=exc.message,
                            action_key="planner",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return

                    if was_replan:
                        state["plan_revisions"] = int(state.get("plan_revisions", 0)) + 1
                    revision = int(state.get("plan_revisions", 0))
                    plan = copy.deepcopy(plan_result["plan"])
                    plan["revision"] = revision
                    state["plan"] = plan
                    criteria = plan_result["success_criteria"]
                    task.plan = copy.deepcopy(plan)
                    task.success_criteria = copy.deepcopy(criteria)
                    state["success_criteria"] = criteria
                    state["needs_replan"] = False
                    state["rejection_context"] = None
                    task.status = str(TaskStatus.RUNNING)
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.PLAN,
                        iteration=iteration,
                        message=f"Plan {'revised' if was_replan else 'created'} ({len(plan['steps'])} steps)",
                        data={
                            "analysis": plan_result.get("analysis", ""),
                            "steps": plan["steps"],
                            "success_criteria": criteria,
                            "revision": revision,
                            "model": plan_selection.model,
                            "tier": plan_selection.tier,
                        },
                    )

                    require_plan_approval = bool((task.config or {}).get("require_plan_approval"))
                    if require_plan_approval and state.get("plan_approved_revision") != revision:
                        plan_approval = ApprovalRequest(
                            id=new_id("appr"),
                            task_id=task.id,
                            kind="plan",
                            action=encrypt_payload(
                                {
                                    "analysis": plan_result.get("analysis", ""),
                                    "plan": copy.deepcopy(plan),
                                    "criteria": copy.deepcopy(criteria),
                                },
                                self.settings.app_encryption_key,
                            ),
                            reason="Plan approval required before execution.",
                            status=str(ApprovalStatus.PENDING),
                        )
                        self.session.add(plan_approval)
                        await self.session.flush()
                        state["pending_approval"] = {
                            "id": plan_approval.id,
                            "reason": plan_approval.reason,
                            "kind": "plan",
                        }
                        state["paused_at"] = self._now().isoformat()
                        task.status = str(TaskStatus.NEEDS_HUMAN)
                        task.error = "Plan approval required"
                        await self._commit(
                            task,
                            state,
                            event_type=EventType.APPROVAL_REQUESTED,
                            iteration=iteration,
                            message="Plan approval required before execution",
                            data={
                                "approval_id": plan_approval.id,
                                "kind": "plan",
                                "reason": plan_approval.reason,
                                "plan": plan,
                                "criteria": criteria,
                                "analysis": plan_result.get("analysis", ""),
                            },
                        )
                        await self._commit(
                            task,
                            state,
                            event_type=EventType.STATUS,
                            iteration=iteration,
                            message="Awaiting human plan approval",
                            data={
                                "status": str(TaskStatus.NEEDS_HUMAN),
                                "approval_id": plan_approval.id,
                                "reason": "plan_approval_required",
                            },
                        )
                        keep_browser_open = True
                        return

                # --- 3. Decide next action -------------------------------------
                from_approval = False
                decision_selection = None
                approved_payload = None
                approved_approval_id = state.get("approved_approval_id")
                if approved_approval_id:
                    state["approved_approval_id"] = None
                    approval = await self.session.get(ApprovalRequest, approved_approval_id)
                    if approval is not None and approval.status == str(ApprovalStatus.APPROVED):
                        try:
                            approved_payload = decrypt_payload(
                                approval.action, self.settings.app_encryption_key
                            )
                        except Exception as exc:  # noqa: BLE001
                            result = await self._handle_failure(
                                task=task,
                                state=state,
                                controller=controller,
                                iteration=iteration,
                                category=FailureCategory.INTERNAL_ERROR,
                                outcome=VerificationOutcome.NEEDS_HUMAN,
                                message=f"Could not decrypt approved action: {exc}",
                                action_key="decision",
                            )
                            if result == "continue":
                                continue
                            keep_browser_open = False
                            return
                    else:
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=FailureCategory.INVALID_ACTION,
                            outcome=VerificationOutcome.RETRYABLE_FAILURE,
                            message="Approved action record could not be loaded",
                            action_key="decision",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return
                else:
                    approved_payload = state.get("approved_action")
                if approved_payload:
                    state["approved_action"] = None
                    try:
                        decision = validate_decision(approved_payload)
                        from_approval = True
                        decision["reasoning"] = (
                            "Executing previously human-approved action. "
                            + str(decision.get("reasoning") or "")
                        ).strip()
                    except AgentOutputError as exc:
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=FailureCategory.INVALID_ACTION,
                            outcome=VerificationOutcome.RETRYABLE_FAILURE,
                            message=f"Approved action payload invalid: {exc.message}",
                            action_key="decision",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return
                else:
                    decision_selection = select_model(
                        "decide",
                        state=state,
                        default_model=self.provider.model,
                        escalation_model=self.settings.llm_escalation_model,
                    )
                    try:
                        decision = await self.decider.decide(
                            objective=task.objective,
                            start_url=task.start_url,
                            observation=observation,
                            state=state,
                            criteria=list(task.success_criteria or state.get("success_criteria") or []),
                            previous_observation=previous_observation,
                            on_usage=self._usage_callback(task, state),
                            model=decision_selection.model,
                        )
                    except LLMError as exc:
                        await self._record_llm_error(task, "decide", exc, model=decision_selection.model)
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=exc.category,
                            outcome=VerificationOutcome.RETRYABLE_FAILURE,
                            message=exc.message,
                            action_key="decision",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return
                    except AgentOutputError as exc:
                        result = await self._handle_failure(
                            task=task,
                            state=state,
                            controller=controller,
                            iteration=iteration,
                            category=exc.category,
                            outcome=VerificationOutcome.RETRYABLE_FAILURE,
                            message=exc.message,
                            action_key="decision",
                        )
                        if result == "continue":
                            continue
                        keep_browser_open = False
                        return

                action: dict[str, Any] = decision["action"]
                expected_outcome: dict[str, Any] | None = decision.get("expected_outcome")
                public_act = public_action(action, observation)
                merge_step_indices(state, decision.get("completed_step_indices") or [])

                await self._commit(
                    task,
                    state,
                    event_type=EventType.DECISION,
                    iteration=iteration,
                    message=f"Decision: {action_summary(public_act)}",
                    data={
                        "reasoning": decision.get("reasoning", ""),
                        "action": public_act,
                        "expected_outcome": expected_outcome,
                        "completed_step_indices": decision.get("completed_step_indices") or [],
                        "from_approval": from_approval,
                        "model": decision_selection.model if decision_selection else None,
                        "tier": decision_selection.tier if decision_selection else None,
                    },
                )

                # --- 4. Safety / permission policy ------------------------------
                policy_decision = self.policy.evaluate(action, observation)
                if not policy_decision.allowed:
                    outcome = (
                        VerificationOutcome.PERMANENT_FAILURE
                        if policy_decision.category == FailureCategory.SAFETY_VIOLATION
                        else VerificationOutcome.RETRYABLE_FAILURE
                    )
                    result = await self._handle_failure(
                        task=task,
                        state=state,
                        controller=controller,
                        iteration=iteration,
                        category=policy_decision.category or FailureCategory.SAFETY_VIOLATION,
                        outcome=outcome,
                        message=policy_decision.reason,
                        action_key=action_fingerprint(public_act),
                        public_act=public_act,
                    )
                    if result == "continue":
                        continue
                    keep_browser_open = False
                    return

                if policy_decision.requires_approval and not from_approval:
                    approval = ApprovalRequest(
                        id=new_id("appr"),
                        task_id=task.id,
                        action=encrypt_payload(
                            {
                                "reasoning": decision.get("reasoning", ""),
                                "action": copy.deepcopy(action),
                                "expected_outcome": expected_outcome,
                            },
                            self.settings.app_encryption_key,
                        ),
                        reason=policy_decision.reason,
                        status=str(ApprovalStatus.PENDING),
                    )
                    self.session.add(approval)
                    await self.session.flush()
                    state["pending_approval"] = {
                        "id": approval.id,
                        "reason": policy_decision.reason,
                        "action": public_act,
                    }
                    state["paused_at"] = self._now().isoformat()
                    task.status = str(TaskStatus.NEEDS_HUMAN)
                    task.error = None
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.APPROVAL_REQUESTED,
                        iteration=iteration,
                        message=policy_decision.reason,
                        data={
                            "approval_id": approval.id,
                            "action": public_act,
                            "reason": policy_decision.reason,
                            "expected_outcome": expected_outcome,
                        },
                    )
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.STATUS,
                        iteration=iteration,
                        message="Awaiting human approval",
                        data={
                            "status": str(TaskStatus.NEEDS_HUMAN),
                            "approval_id": approval.id,
                            "reason": "approval_required",
                        },
                    )
                    keep_browser_open = True
                    return

                # --- 5. Explicit human request ---------------------------------
                if action["type"] == ActionType.REQUEST_HUMAN:
                    reason = action["reason"]
                    human_request = HumanInputRequest(
                        id=new_id("hreq"),
                        task_id=task.id,
                        reason=reason,
                        context={
                            "observation": self._observation_summary(observation, max_text=1200),
                            "browser": {
                                "url": observation.get("url", ""),
                                "title": observation.get("title", ""),
                            },
                        },
                        status=str(HumanRequestStatus.PENDING),
                    )
                    self.session.add(human_request)
                    await self.session.flush()
                    state["human_reason"] = reason
                    state["pending_human_request"] = {
                        "id": human_request.id,
                        "reason": reason,
                    }
                    state["paused_at"] = self._now().isoformat()
                    task.status = str(TaskStatus.NEEDS_HUMAN)
                    task.error = reason
                    task.failure_category = None
                    append_recent_action(
                        state,
                        {
                            "iteration": iteration,
                            "action": public_act,
                            "outcome": "NEEDS_HUMAN",
                            "summary": reason[:300],
                        },
                        self.settings.max_history_items,
                    )
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.HUMAN_REQUESTED,
                        iteration=iteration,
                        message=reason,
                        data={
                            "reason": reason,
                            "action": public_act,
                            "request_id": human_request.id,
                        },
                    )
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.STATUS,
                        iteration=iteration,
                        message="Human intervention requested",
                        data={
                            "status": str(TaskStatus.NEEDS_HUMAN),
                            "reason": reason,
                            "request_id": human_request.id,
                        },
                    )
                    keep_browser_open = True
                    return

                # --- 6. Finish: verify task-level success criteria -------------
                if action["type"] == ActionType.FINISH:
                    extracted = action.get("extracted") or {}
                    merged_extracted = {**(state.get("extracted") or {}), **extracted}
                    state["extracted"] = merged_extracted
                    saved_results = list(state.get("saved_results") or [])
                    try:
                        current_url = await controller.current_url()
                    except Exception:  # noqa: BLE001
                        current_url = observation.get("url", "")
                    result_payload = {
                        "summary": action["result"],
                        "extracted": merged_extracted,
                        "saved_results": saved_results,
                        "browser": {
                            "url": current_url,
                            "title": observation.get("title", ""),
                        },
                    }
                    criteria = list(task.success_criteria or state.get("success_criteria") or [])
                    report = await self.verification.evaluate_assertions(
                        criteria,
                        controller=controller,
                        state=state,
                        extracted=merged_extracted,
                        saved_results=saved_results,
                    )
                    report_dict = report.to_dict()
                    record_verification(state, report_dict, label="final")
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.VERIFICATION,
                        iteration=iteration,
                        message=f"Final verification: {report.summary}",
                        data={
                            "final": True,
                            "action": public_act,
                            "candidate_result": action["result"],
                            **report_dict,
                        },
                    )
                    if report.passed:
                        state["final_result"] = result_payload
                        state["consecutive_failures"] = 0
                        state["extracted"] = merged_extracted
                        append_recent_action(
                            state,
                            {
                                "iteration": iteration,
                                "action": public_act,
                                "outcome": "SUCCESS",
                                "summary": action["result"][:300],
                            },
                            self.settings.max_history_items,
                        )
                        await self._terminal(
                            task,
                            state,
                            status=TaskStatus.COMPLETED,
                            iteration=iteration,
                            message="Task completed",
                            data={
                                "status": str(TaskStatus.COMPLETED),
                                "result": result_payload,
                                "verification": report_dict,
                            },
                            result=result_payload,
                            error=None,
                            failure_category=None,
                        )
                        keep_browser_open = False
                        return

                    append_recent_action(
                        state,
                        {
                            "iteration": iteration,
                            "action": public_act,
                            "outcome": "VERIFICATION_FAILED",
                            "summary": report.summary[:300],
                        },
                        self.settings.max_history_items,
                    )
                    result_label = await self._handle_failure(
                        task=task,
                        state=state,
                        controller=controller,
                        iteration=iteration,
                        category=FailureCategory.VERIFICATION_FAILURE,
                        outcome=report.outcome,
                        message=f"Finish rejected: {report.summary}",
                        action_key="finish",
                        public_act=public_act,
                    )
                    if result_label == "continue":
                        continue
                    keep_browser_open = False
                    return

                # --- 7. Execute action ------------------------------------------
                action_key = action_fingerprint(public_act)
                try:
                    execution_result = await self._execute_action(controller, action, state)
                except ActionExecutionError as exc:
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.ACTION,
                        iteration=iteration,
                        message=f"Action failed: {action_summary(public_act)}",
                        data={"action": public_act, "error": exc.message, "category": str(exc.category)},
                    )
                    append_recent_action(
                        state,
                        {
                            "iteration": iteration,
                            "action": public_act,
                            "outcome": "FAILED",
                            "summary": exc.message[:300],
                        },
                        self.settings.max_history_items,
                    )
                    result_label = await self._handle_failure(
                        task=task,
                        state=state,
                        controller=controller,
                        iteration=iteration,
                        category=exc.category,
                        outcome=VerificationOutcome.RETRYABLE_FAILURE,
                        message=exc.message,
                        action_key=action_key,
                        public_act=public_act,
                    )
                    if result_label == "continue":
                        continue
                    keep_browser_open = False
                    return

                if action["type"] in BROWSER_ACTION_TYPES:
                    state["browser_actions"] = int(state.get("browser_actions", 0)) + 1
                if execution_result.get("dialogs"):
                    dialogs = list(state.get("dialogs") or [])
                    dialogs.extend(execution_result["dialogs"])
                    state["dialogs"] = dialogs[-50:]
                if execution_result.get("downloads"):
                    downloads = list(state.get("downloads") or [])
                    downloads.extend(execution_result["downloads"])
                    state["downloads"] = downloads[-50:]
                await self._commit(
                    task,
                    state,
                    event_type=EventType.ACTION,
                    iteration=iteration,
                    message=f"Executed {action_summary(public_act)}",
                    data={"action": public_act, "result": execution_result},
                )

                # --- 8. Observe resulting state + verify ------------------------
                try:
                    post_observation = await controller.observe(iteration, label="post")
                except Exception as exc:  # noqa: BLE001
                    post_observation = {
                        "url": "",
                        "title": "",
                        "headings": [],
                        "text": "",
                        "elements": [],
                        "screenshot_path": None,
                    }
                    logger.warning(
                        "post_action_observation_failed",
                        extra={"task_id": task.id, "iteration": iteration, "error": str(exc)[:200]},
                    )

                if post_observation.get("url"):
                    # Reuse this fresh post-action observation at the start of the next iteration
                    # instead of capturing the same page twice.
                    cached_post_observation = post_observation

                if post_observation.get("url"):
                    state["browser"] = {
                        "url": post_observation.get("url", ""),
                        "title": post_observation.get("title", ""),
                    }

                report = await self.verification.evaluate_action(
                    action=action,
                    expected_outcome=expected_outcome,
                    execution_result=execution_result,
                    pre_observation=observation,
                    post_observation=post_observation,
                    controller=controller,
                    state=state,
                )
                report_dict = report.to_dict()
                record_verification(state, report_dict, label=action["type"])
                verification_data = {
                    "action": public_act,
                    "passed": report.passed,
                    "outcome": str(report.outcome),
                    "results": report.results,
                    "summary": report.summary,
                    "post_observation": self._post_observation_snapshot(post_observation),
                }

                if report.passed:
                    state["successful_actions"] = int(state.get("successful_actions", 0)) + 1
                    state["consecutive_failures"] = 0
                    retry_counts = dict(state.get("retry_counts") or {})
                    retry_counts.pop(action_key, None)
                    state["retry_counts"] = retry_counts
                    post_url = post_observation.get("url") or ""
                    if post_url and self.policy.is_url_allowed(post_url):
                        state["last_known_good_url"] = post_url
                    append_recent_action(
                        state,
                        {
                            "iteration": iteration,
                            "action": public_act,
                            "outcome": "SUCCESS",
                            "summary": report.summary[:300],
                        },
                        self.settings.max_history_items,
                    )
                    await self._commit(
                        task,
                        state,
                        event_type=EventType.VERIFICATION,
                        iteration=iteration,
                        message="Action verified",
                        data=verification_data,
                    )
                    continue

                append_recent_action(
                    state,
                    {
                        "iteration": iteration,
                        "action": public_act,
                        "outcome": "VERIFICATION_FAILED",
                        "summary": report.summary[:300],
                    },
                    self.settings.max_history_items,
                )
                await self._commit(
                    task,
                    state,
                    event_type=EventType.VERIFICATION,
                    iteration=iteration,
                    message=f"Verification failed: {report.summary}",
                    data=verification_data,
                )
                result_label = await self._handle_failure(
                    task=task,
                    state=state,
                    controller=controller,
                    iteration=iteration,
                    category=FailureCategory.VERIFICATION_FAILURE,
                    outcome=report.outcome,
                    message=report.summary,
                    action_key=action_key,
                    public_act=public_act,
                )
                if result_label == "continue":
                    continue
                keep_browser_open = False
                return

        except asyncio.CancelledError:
            try:
                await self.session.rollback()
            except Exception:  # noqa: BLE001
                pass
            keep_browser_open = False
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("orchestrator_internal_error", extra={"task_id": task_id})
            try:
                await self.session.rollback()
                await self.session.refresh(task)
                failed_state = normalize_state(task.state, start_url=task.start_url)
                await self._fail_task(
                    task,
                    failed_state,
                    category=FailureCategory.INTERNAL_ERROR,
                    message=f"Internal orchestrator error: {redact_text(str(exc))}",
                    iteration=int(failed_state.get("iterations", 0)),
                )
            except Exception:  # noqa: BLE001
                logger.exception("failed_to_mark_task_failed", extra={"task_id": task_id})
            keep_browser_open = False
        finally:
            if controller is not None and not keep_browser_open:
                await self.browser_manager.close_task(task_id)


def _json_preview(value: Any, limit: int = 1200) -> str:
    import json

    try:
        text = json.dumps(value, default=str)
    except Exception:  # noqa: BLE001
        text = str(value)
    return text[:limit]


def _as_duration(seconds: float):
    from datetime import timedelta

    return timedelta(seconds=seconds)
