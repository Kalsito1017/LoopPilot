"""Verification engine: evaluates action effects and task success criteria."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.browser.observer import observation_signature
from app.domain import ActionType, VerificationOutcome
from app.verification.criteria import validate_assertion


@dataclass
class VerificationReport:
    passed: bool
    outcome: VerificationOutcome
    results: list[dict[str, Any]] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "outcome": str(self.outcome),
            "results": self.results,
            "summary": self.summary,
        }


def _normalize_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return str(value).strip().lower()


def get_path(data: Any, path: str) -> tuple[bool, Any]:
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return False, None
            current = current[part]
        elif isinstance(current, list):
            try:
                index = int(part)
            except ValueError:
                return False, None
            if index < 0 or index >= len(current):
                return False, None
            current = current[index]
        else:
            return False, None
    return True, current


class VerificationEngine:
    async def _evaluate_assertion(
        self,
        assertion: dict[str, Any],
        *,
        controller: Any,
        state: dict[str, Any],
        extracted: dict[str, Any],
        saved_results: list[dict[str, Any]],
    ) -> tuple[bool, str]:
        assertion = validate_assertion(assertion)
        kind = assertion["type"]

        if kind in {
            "url_contains",
            "url_matches",
            "title_contains",
            "text_present",
            "text_absent",
            "element_exists",
            "element_count_at_least",
        }:
            if controller is None:
                return False, "No browser page available for page assertion"
        _ = saved_results

        if kind == "url_contains":
            url = await controller.current_url()
            return assertion["value"] in url, f"url={url!r} expected to contain {assertion['value']!r}"

        if kind == "url_matches":
            url = await controller.current_url()
            ok = re.search(assertion["pattern"], url) is not None
            return ok, f"url={url!r} expected to match /{assertion['pattern']}/"

        if kind == "title_contains":
            title = await controller.current_title()
            ok = assertion["value"].lower() in title.lower()
            return ok, f"title={title!r} expected to contain {assertion['value']!r}"

        if kind in {"text_present", "text_absent"}:
            text = (await controller.page_text()).lower()
            needle = assertion["value"].lower()
            found = needle in text
            ok = found if kind == "text_present" else not found
            label = "present" if kind == "text_present" else "absent"
            return ok, f"text {needle!r} expected {label} (found={found})"

        if kind in {"element_exists", "element_count_at_least"}:
            selector = assertion.get("selector")
            role = assertion.get("role")
            name = assertion.get("name")
            if selector:
                count = await controller.count_selector(selector)
                target = f"selector={selector!r}"
            else:
                count = await controller.count_role(role, name)
                target = f"role={role!r} name={name!r}"
            if kind == "element_exists":
                return count > 0, f"{target}: count={count}, expected >= 1"
            expected = assertion["count"]
            return count >= expected, f"{target}: count={count}, expected >= {expected}"

        if kind == "field_present":
            found, _ = get_path(extracted, assertion["path"])
            return found, f"extracted field {assertion['path']!r} present={found}"

        if kind == "field_equals":
            found, actual = get_path(extracted, assertion["path"])
            if not found:
                return False, f"extracted field {assertion['path']!r} is missing"
            expected = assertion["value"]
            ok = _normalize_scalar(actual) == _normalize_scalar(expected)
            return ok, f"extracted[{assertion['path']!r}]={actual!r}, expected {expected!r}"

        if kind == "field_contains":
            found, actual = get_path(extracted, assertion["path"])
            if not found:
                return False, f"extracted field {assertion['path']!r} is missing"
            ok = assertion["value"].lower() in str(actual).lower()
            return ok, f"extracted[{assertion['path']!r}]={actual!r}, expected to contain {assertion['value']!r}"

        if kind == "saved_count_at_least":
            count = len(saved_results)
            return count >= assertion["count"], f"saved results count={count}, expected >= {assertion['count']}"

        if kind in {"saved_field_value_count_at_least", "saved_field_contains_count_at_least"}:
            field_name = assertion["field"]
            matched = 0
            for item in saved_results:
                if not isinstance(item, dict):
                    continue
                value = item.get(field_name)
                if value is None:
                    continue
                if kind == "saved_field_value_count_at_least":
                    if _normalize_scalar(value) == _normalize_scalar(assertion["equals"]):
                        matched += 1
                else:
                    if assertion["contains"].lower() in str(value).lower():
                        matched += 1
            expected = assertion["count"]
            return matched >= expected, f"saved items matching field {field_name!r}: {matched}, expected >= {expected}"

        if kind == "saved_field_present_all":
            field_name = assertion["field"]
            missing = [
                idx for idx, item in enumerate(saved_results)
                if not isinstance(item, dict) or item.get(field_name) in (None, "")
            ]
            ok = len(saved_results) > 0 and not missing
            return ok, f"saved results missing field {field_name!r} at indexes {missing}"

        if kind == "result_contains":
            haystack = json.dumps(
                {"extracted": extracted, "saved_results": saved_results}, default=str
            ).lower()
            ok = assertion["value"].lower() in haystack
            return ok, f"result expected to contain {assertion['value']!r}"

        if kind in {"download_count_at_least", "download_filename_contains", "download_file_exists"}:
            downloads = [d for d in (state.get("downloads") or []) if isinstance(d, dict)]
            completed = [d for d in downloads if d.get("completed")]
            if kind == "download_count_at_least":
                expected = assertion["count"]
                return len(completed) >= expected, f"completed downloads={len(completed)}, expected >= {expected}"
            if kind == "download_filename_contains":
                needle = assertion["value"].lower()
                names = [
                    f"{d.get('filename', '')} {d.get('suggested_filename', '')}".lower()
                    for d in completed
                ]
                ok = any(needle in name for name in names)
                return ok, f"download filenames={names}, expected one containing {needle!r}"
            needle = (assertion.get("filename_contains") or "").lower()
            matches = [
                d
                for d in completed
                if not needle
                or needle in str(d.get("filename", "")).lower()
                or needle in str(d.get("suggested_filename", "")).lower()
            ]
            for entry in matches:
                rel_path = entry.get("path")
                if controller is not None and rel_path:
                    artifacts_dir = getattr(getattr(controller, "manager", None), "artifacts_dir", None)
                    if artifacts_dir is not None and (Path(artifacts_dir) / rel_path).is_file():
                        return True, f"download artifact exists: {rel_path}"
                elif entry.get("completed"):
                    return True, f"download completed: {entry.get('filename')}"
            return False, f"no completed download artifact matched {needle!r}"

        if kind == "dialog_seen":
            dialogs = [d for d in (state.get("dialogs") or []) if isinstance(d, dict)]
            wanted_type = assertion.get("dialog_type")
            wanted_msg = (assertion.get("message_contains") or "").lower()
            for dialog in dialogs:
                if wanted_type and dialog.get("type") != wanted_type:
                    continue
                if wanted_msg and wanted_msg not in str(dialog.get("message", "")).lower():
                    continue
                return True, f"dialog matched: {dialog}"
            return False, f"no dialog matched type={wanted_type!r} message_contains={wanted_msg!r} in {dialogs}"

        return False, f"Unknown assertion type: {kind}"

    async def evaluate_assertions(
        self,
        assertions: list[dict[str, Any]],
        *,
        controller: Any = None,
        state: dict[str, Any] | None = None,
        extracted: dict[str, Any] | None = None,
        saved_results: list[dict[str, Any]] | None = None,
    ) -> VerificationReport:
        state = state or {}
        extracted = extracted if extracted is not None else state.get("extracted", {}) or {}
        saved = saved_results if saved_results is not None else state.get("saved_results", []) or []
        results: list[dict[str, Any]] = []
        failures: list[str] = []
        for assertion in assertions:
            try:
                ok, detail = await self._evaluate_assertion(
                    assertion,
                    controller=controller,
                    state=state,
                    extracted=extracted,
                    saved_results=saved,
                )
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"Assertion evaluation error: {exc}"
            results.append({"assertion": assertion, "passed": ok, "detail": detail})
            if not ok:
                failures.append(detail)
        passed = bool(results) and all(r["passed"] for r in results)
        summary = "All assertions passed" if passed else "; ".join(failures) or "No assertions provided"
        return VerificationReport(
            passed=passed,
            outcome=VerificationOutcome.SUCCESS if passed else VerificationOutcome.RETRYABLE_FAILURE,
            results=results,
            summary=summary,
        )

    async def evaluate_action(
        self,
        *,
        action: dict[str, Any],
        expected_outcome: dict[str, Any] | None,
        execution_result: dict[str, Any],
        pre_observation: dict[str, Any],
        post_observation: dict[str, Any],
        controller: Any,
        state: dict[str, Any],
    ) -> VerificationReport:
        action_type = action.get("type")
        results: list[dict[str, Any]] = []

        def add(check: str, passed: bool, detail: str) -> None:
            results.append({"check": check, "passed": passed, "detail": detail})

        if action_type == ActionType.NAVIGATE:
            status = execution_result.get("status")
            url = post_observation.get("url") or ""
            if status is None:
                add("navigate_status", False, f"No HTTP response status; url={url!r}")
            else:
                add(
                    "navigate_status",
                    200 <= int(status) < 400,
                    f"HTTP status {status} for url={url!r}",
                )
            if url.startswith("chrome-error://"):
                add("navigate_error_page", False, f"Browser error page: {url}")

        elif action_type == ActionType.FILL:
            if execution_result.get("value_masked"):
                ok = bool(execution_result.get("has_value"))
                add("fill_readback", ok, "Sensitive field value verification (presence only)")
            else:
                actual = str(execution_result.get("value", ""))
                expected = str(action.get("value", ""))
                add("fill_readback", actual == expected, f"input value {actual!r}, expected {expected!r}")

        elif action_type == ActionType.SELECT:
            selected_values = [str(v) for v in execution_result.get("selected_values", [])]
            selected_labels = [str(v) for v in execution_result.get("selected_labels", [])]
            wanted = str(action.get("value", ""))
            ok = wanted in selected_values or wanted in selected_labels
            add(
                "select_readback",
                ok,
                f"selected values={selected_values}, labels={selected_labels}, expected {wanted!r}",
            )

        elif action_type in {ActionType.CLICK, ActionType.PRESS}:
            has_aux = bool(
                execution_result.get("dialogs")
                or execution_result.get("downloads")
                or execution_result.get("new_tab")
            )
            if not expected_outcome and not has_aux:
                before = observation_signature(pre_observation)
                after = observation_signature(post_observation)
                add(
                    "state_transition",
                    before != after,
                    "Page state changed after action" if before != after else "Page state did not change after action",
                )
            elif has_aux and not expected_outcome:
                add("auxiliary_effect", True, "Dialog, download, or new tab observed")

        elif action_type == ActionType.UPLOAD:
            files = execution_result.get("files") or []
            expected_name = str(action.get("filename", ""))
            ok = any(
                str(f.get("name", "")) == expected_name or str(f.get("name", "")) == Path(expected_name).name
                for f in files
                if isinstance(f, dict)
            )
            add("upload_readback", ok, f"selected files={files}, expected filename {expected_name!r}")

        elif action_type == ActionType.BACK:
            if not expected_outcome:
                before_url = pre_observation.get("url")
                after_url = post_observation.get("url")
                add(
                    "back_navigation",
                    before_url != after_url,
                    f"url changed from {before_url!r} to {after_url!r}",
                )

        elif action_type == ActionType.SAVE_RESULTS:
            added = int(execution_result.get("added", 0))
            saved_count = int(execution_result.get("saved_count", 0))
            expected_added = len(action.get("items") or [])
            ok = added == expected_added and saved_count >= added
            add("save_results", ok, f"added={added}, expected={expected_added}, saved_count={saved_count}")

        elif action_type in {
            ActionType.SCROLL,
            ActionType.WAIT,
            ActionType.SWITCH_TAB,
            ActionType.CLOSE_TAB,
            ActionType.REMEMBER,
        }:
            add("execution", True, "Action completed without error")

        if expected_outcome and expected_outcome.get("assertions"):
            for assertion in expected_outcome["assertions"]:
                ok, detail = await self._evaluate_assertion(
                    assertion,
                    controller=controller,
                    state=state,
                    extracted=state.get("extracted", {}) or {},
                    saved_results=state.get("saved_results", []) or [],
                )
                add(f"expected:{assertion.get('type')}", ok, detail)

        if not results:
            passed = True
            summary = "Action completed"
        else:
            passed = all(r["passed"] for r in results)
            failures = [r["detail"] for r in results if not r["passed"]]
            summary = "Action verified" if passed else "; ".join(failures)
        return VerificationReport(
            passed=passed,
            outcome=VerificationOutcome.SUCCESS if passed else VerificationOutcome.RETRYABLE_FAILURE,
            results=results,
            summary=summary,
        )
