"""Domain allowlist, tool permission boundaries and approval policies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.domain import ActionType, FailureCategory

_NAVIGATION_ACTIONS = {ActionType.NAVIGATE, ActionType.BACK}


@dataclass
class PolicyDecision:
    allowed: bool
    requires_approval: bool = False
    reason: str = ""
    category: FailureCategory | None = None


class PolicyEngine:
    def __init__(
        self,
        *,
        allowed_domains: list[str] | None = None,
        sensitive_patterns: list[str] | None = None,
        approval_required_enabled: bool = True,
    ) -> None:
        self.allowed_domains = [d.lower().strip() for d in (allowed_domains or []) if d.strip()]
        self.sensitive_patterns = [p.lower().strip() for p in (sensitive_patterns or []) if p.strip()]
        self.approval_required_enabled = approval_required_enabled

    def is_host_allowed(self, hostname: str | None) -> bool:
        if not hostname:
            return False
        host = hostname.lower().strip(".")
        if not self.allowed_domains:
            return False
        for allowed in self.allowed_domains:
            if host == allowed or host.endswith(f".{allowed}"):
                return True
        return False

    def is_url_allowed(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
        except Exception:  # noqa: BLE001
            return False
        if parsed.scheme not in {"http", "https"}:
            return False
        return self.is_host_allowed(parsed.hostname)

    def _element_for_ref(self, action: dict[str, Any], observation: dict[str, Any] | None) -> dict[str, Any] | None:
        ref = action.get("ref")
        if not ref or not observation:
            return None
        for el in observation.get("elements") or []:
            if el.get("ref") == ref:
                return el
        return None

    def _requires_approval_for_text(self, text: str) -> str | None:
        if not self.approval_required_enabled:
            return None
        lowered = text.lower()
        for pattern in self.sensitive_patterns:
            if pattern and pattern in lowered:
                return pattern
        return None

    def evaluate(self, action: dict[str, Any], observation: dict[str, Any] | None = None) -> PolicyDecision:
        action_type = action.get("type")

        if action_type == ActionType.NAVIGATE:
            url = str(action.get("url") or "")
            if not self.is_url_allowed(url):
                host = urlparse(url).hostname or url
                return PolicyDecision(
                    allowed=False,
                    reason=f"Domain {host!r} is not in the allowlist. Allowed domains: {self.allowed_domains}",
                    category=FailureCategory.SAFETY_VIOLATION,
                )
            return PolicyDecision(allowed=True)

        if action_type == ActionType.BACK:
            return PolicyDecision(allowed=True)

        if action_type in {ActionType.CLICK, ActionType.PRESS, ActionType.FILL, ActionType.SELECT}:
            element = self._element_for_ref(action, observation)
            if element is None:
                # Validation/execution will report a stale or invalid reference.
                return PolicyDecision(allowed=True)
            element_name = f"{element.get('name', '')} {element.get('value', '')}".strip()
            href = element.get("href")
            if action_type in {ActionType.CLICK, ActionType.PRESS} and href:
                parsed = urlparse(str(href))
                if parsed.scheme in {"http", "https"} and not self.is_host_allowed(parsed.hostname):
                    return PolicyDecision(
                        allowed=False,
                        reason=f"Link target host {parsed.hostname!r} is not in the allowlist.",
                        category=FailureCategory.SAFETY_VIOLATION,
                    )
            if action_type in {ActionType.CLICK, ActionType.PRESS}:
                matched = self._requires_approval_for_text(element_name)
                if matched:
                    return PolicyDecision(
                        allowed=True,
                        requires_approval=True,
                        reason=(
                            f"Action on element '{element.get('name', '')}' matches sensitive phrase "
                            f"'{matched}' and requires explicit human authorization."
                        ),
                    )
                if self.approval_required_enabled and action.get("dialog_action") == "accept":
                    return PolicyDecision(
                        allowed=True,
                        requires_approval=True,
                        reason="Accepting a JavaScript dialog requires explicit human authorization.",
                    )
            if action_type == ActionType.FILL:
                input_type = (element.get("input_type") or "text").lower()
                field_name = str(element.get("name", "")).lower()
                sensitive_field = input_type == "password" and any(
                    word in field_name for word in ("new", "confirm", "change")
                )
                sensitive_payment = any(
                    word in field_name for word in ("card number", "card_number", "credit card", "cvv", "cvc")
                )
                if sensitive_field or sensitive_payment:
                    return PolicyDecision(
                        allowed=True,
                        requires_approval=True,
                        reason=f"Filling sensitive field '{element.get('name', '')}' requires explicit human authorization.",
                    )
            return PolicyDecision(allowed=True)

        if action_type == ActionType.UPLOAD:
            if self.approval_required_enabled:
                return PolicyDecision(
                    allowed=True,
                    requires_approval=True,
                    reason="Uploading a file requires explicit human authorization.",
                )
            return PolicyDecision(allowed=True)

        if action_type in {ActionType.SWITCH_TAB, ActionType.CLOSE_TAB}:
            return PolicyDecision(allowed=True)

        if action_type in {
            ActionType.SCROLL,
            ActionType.WAIT,
            ActionType.REMEMBER,
            ActionType.SAVE_RESULTS,
            ActionType.FINISH,
            ActionType.REQUEST_HUMAN,
        }:
            return PolicyDecision(allowed=True)

        return PolicyDecision(
            allowed=False,
            reason=f"Unsupported action type: {action_type!r}",
            category=FailureCategory.INVALID_ACTION,
        )
