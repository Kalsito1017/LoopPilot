"""OpenAI-compatible chat completions provider (DeepSeek, OpenAI, OpenRouter, ...)."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any

import httpx

from app.config.logging import get_logger
from app.config.redaction import redact_text
from app.domain import FailureCategory
from app.models.pricing import Pricing
from app.models.provider import LLMError, LLMProvider, LLMResponse, LLMUsage

logger = get_logger(__name__)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort extraction of a JSON object from model output."""
    if not text:
        return None
    candidates: list[str] = [text.strip()]
    for match in _JSON_FENCE_RE.finditer(text):
        candidates.insert(0, match.group(1).strip())
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # Remove first and last fence lines even if regex missed the closing fence
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        candidates.append("\n".join(lines).strip())
    first = cleaned.find("{")
    last = cleaned.rfind("}")
    if first != -1 and last > first:
        candidates.append(cleaned[first : last + 1])
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _classify_http_error(status_code: int, body: str) -> tuple[FailureCategory, bool, str]:
    lower = body.lower()
    if status_code == 429:
        return FailureCategory.MODEL_ERROR, True, "rate limited"
    if status_code >= 500:
        return FailureCategory.MODEL_ERROR, True, "provider server error"
    if any(
        phrase in lower
        for phrase in (
            "context length",
            "maximum context",
            "too many tokens",
            "context_length_exceeded",
            "maximum number of tokens",
        )
    ):
        return FailureCategory.CONTEXT_LIMIT, False, "context limit exceeded"
    return FailureCategory.MODEL_ERROR, False, "provider request rejected"


class OpenAICompatibleProvider(LLMProvider):
    """Provider for any OpenAI-compatible `/chat/completions` endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        structured_mode: str = "json",
        pricing: Pricing | None = None,
        model_pricing: dict[str, Pricing] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        user_agent: str = "looppilot/0.1",
        session_id: str | None = None,
        name: str = "openai_compatible",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.structured_mode = structured_mode if structured_mode in {"json", "tool"} else "json"
        self.pricing = pricing or Pricing()
        self.model_pricing = dict(model_pricing or {})
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.name = name
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._endpoint = f"{self.base_url}/chat/completions"
        self.user_agent = user_agent or "looppilot/0.1"
        self._opencode_go = "opencode.ai/inference/go" in self.base_url.lower()
        if session_id:
            self.session_id: str | None = session_id
        elif self._opencode_go:
            self.session_id = f"ses_{uuid.uuid4().hex[:24]}"
        else:
            self.session_id = None

    def _request_headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": self.user_agent,
        }
        # OpenCode Go requires a stable session header for routing/cache reuse.
        if self.session_id:
            headers["x-opencode-session"] = self.session_id
        return headers

    def _pricing_for(self, model: str) -> Pricing:
        if model in self.model_pricing:
            return self.model_pricing[model]
        return self.pricing

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        purpose: str = "generic",
        model: str | None = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMError(
                "LLM API key is not configured. Set LLM_API_KEY in .env.",
                category=FailureCategory.MODEL_ERROR,
                retryable=False,
            )

        active_model = (model or self.model).strip() or self.model
        request_messages = [dict(m) for m in messages]
        payload: dict[str, Any] = {
            "model": active_model,
            "messages": request_messages,
            "temperature": self.temperature if temperature is None else temperature,
        }
        if max_tokens is not None or self.max_tokens is not None:
            payload["max_tokens"] = max_tokens if max_tokens is not None else self.max_tokens

        structured_requested = schema is not None
        if structured_requested:
            use_tool = self.structured_mode == "tool"
            if use_tool:
                payload["tools"] = [
                    {
                        "type": "function",
                        "function": {
                            "name": schema_name,
                            "description": "Submit the structured result.",
                            "parameters": schema,
                        },
                    }
                ]
                payload["tool_choice"] = {"type": "function", "function": {"name": schema_name}}
            else:
                payload["response_format"] = {"type": "json_object"}
                schema_text = (
                    f"Return ONLY a valid JSON object matching this JSON Schema "
                    f"(no markdown, no prose): {json.dumps(schema)}"
                )
                # JSON mode on many providers requires the word "json" in the prompt.
                if any(m.get("role") == "system" for m in request_messages):
                    for message in request_messages:
                        if message.get("role") == "system":
                            message["content"] = f"{message.get('content', '')}\n\n{schema_text}"
                            break
                else:
                    request_messages.insert(0, {"role": "system", "content": schema_text})
        elif tools is not None:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        last_error: LLMError | None = None
        attempts = max(0, self.max_retries) + 1
        for attempt in range(attempts):
            start = time.perf_counter()
            try:
                response = await self._client.post(
                    self._endpoint,
                    headers=self._request_headers(),
                    json=payload,
                )
                latency_ms = int((time.perf_counter() - start) * 1000)
            except httpx.TimeoutException as exc:
                latency_ms = int((time.perf_counter() - start) * 1000)
                last_error = LLMError(
                    f"LLM request timed out after {latency_ms}ms: {redact_text(str(exc))}",
                    category=FailureCategory.TIMEOUT,
                    retryable=True,
                    latency_ms=latency_ms,
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(min(0.5 * (2**attempt), 5.0))
                    continue
                raise last_error from exc
            except httpx.HTTPError as exc:
                latency_ms = int((time.perf_counter() - start) * 1000)
                last_error = LLMError(
                    f"LLM network error: {redact_text(str(exc))}",
                    category=FailureCategory.NETWORK_ERROR,
                    retryable=True,
                    latency_ms=latency_ms,
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(min(0.5 * (2**attempt), 5.0))
                    continue
                raise last_error from exc

            if response.status_code >= 400:
                category, retryable, summary = _classify_http_error(
                    response.status_code, response.text
                )
                body_excerpt = redact_text(response.text[:500])
                last_error = LLMError(
                    f"LLM provider returned HTTP {response.status_code} ({summary}): {body_excerpt}",
                    category=category,
                    retryable=retryable,
                    status_code=response.status_code,
                    latency_ms=latency_ms,
                )
                if retryable and attempt < attempts - 1:
                    await asyncio.sleep(min(0.5 * (2**attempt), 5.0))
                    continue
                logger.warning(
                    "llm_http_error",
                    extra={"status_code": response.status_code, "purpose": purpose, "attempt": attempt},
                )
                raise last_error

            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError(
                    "LLM provider returned non-JSON HTTP body",
                    category=FailureCategory.MODEL_ERROR,
                    retryable=False,
                    latency_ms=latency_ms,
                ) from exc

            return self._parse_response(
                data,
                latency_ms=latency_ms,
                structured_requested=structured_requested,
                schema_name=schema_name,
                active_model=active_model,
            )

        raise last_error or LLMError("LLM request failed")

    def _parse_response(
        self,
        data: dict[str, Any],
        *,
        latency_ms: int,
        structured_requested: bool,
        schema_name: str,
        active_model: str | None = None,
    ) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(
                f"LLM response contained no choices: {redact_text(str(data)[:300])}",
                category=FailureCategory.MODEL_ERROR,
                retryable=False,
            )
        choice = choices[0] or {}
        message = choice.get("message") or {}
        content = message.get("content")
        raw_tool_calls = message.get("tool_calls") or []
        tool_calls: list[dict[str, Any]] = []
        for call in raw_tool_calls:
            function = call.get("function") or {}
            arguments_raw = function.get("arguments")
            arguments: Any = arguments_raw
            if isinstance(arguments_raw, str):
                try:
                    arguments = json.loads(arguments_raw)
                except ValueError:
                    arguments = arguments_raw
            tool_calls.append(
                {
                    "id": call.get("id"),
                    "name": function.get("name"),
                    "arguments": arguments,
                }
            )

        structured: dict[str, Any] | None = None
        if structured_requested:
            if tool_calls:
                for call in tool_calls:
                    if call.get("name") == schema_name and isinstance(call.get("arguments"), dict):
                        structured = call["arguments"]
                        break
                if structured is None and isinstance(tool_calls[0].get("arguments"), dict):
                    structured = tool_calls[0]["arguments"]
            if structured is None and isinstance(content, str):
                structured = extract_json_object(content)
            if structured is None:
                raise LLMError(
                    f"Model did not return valid structured JSON: {redact_text(str(content)[:300])}",
                    category=FailureCategory.MODEL_ERROR,
                    retryable=False,
                    latency_ms=latency_ms,
                )

        usage_raw = data.get("usage") or {}
        prompt_tokens = int(usage_raw.get("prompt_tokens") or 0)
        completion_tokens = int(usage_raw.get("completion_tokens") or 0)
        total_tokens = int(
            usage_raw.get("total_tokens") or (prompt_tokens + completion_tokens)
        )
        priced_model = active_model or self.model
        usage = LLMUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cost_usd=self._pricing_for(priced_model).estimate(prompt_tokens, completion_tokens),
        )
        return LLMResponse(
            content=content,
            structured=structured,
            tool_calls=tool_calls,
            usage=usage,
            model=str(data.get("model") or priced_model),
            provider=self.name,
            latency_ms=latency_ms,
            finish_reason=choice.get("finish_reason"),
        )


def provider_from_settings(settings: Any) -> OpenAICompatibleProvider:
    pricing = Pricing(
        input_cost_per_mtok=settings.llm_input_cost_per_mtok,
        output_cost_per_mtok=settings.llm_output_cost_per_mtok,
    )
    model_pricing: dict[str, Pricing] = {settings.llm_model: pricing}
    escalation_model = getattr(settings, "escalation_model", "") or ""
    if escalation_model:
        esc_input, esc_output = settings.escalation_pricing_rates()
        model_pricing[escalation_model] = Pricing(
            input_cost_per_mtok=esc_input, output_cost_per_mtok=esc_output
        )
    return OpenAICompatibleProvider(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        structured_mode=settings.llm_structured_mode,
        pricing=pricing,
        model_pricing=model_pricing,
        temperature=settings.llm_temperature,
        max_tokens=settings.llm_max_tokens,
        user_agent=getattr(settings, "llm_user_agent", "looppilot/0.1"),
        session_id=(getattr(settings, "llm_session_id", "") or "").strip() or None,
    )
