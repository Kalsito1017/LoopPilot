"""Tests for OpenAI-compatible provider, redaction, and agent validation."""

from __future__ import annotations

import json

import httpx
import pytest
from app.agents.decider import validate_action, validate_decision
from app.agents.errors import AgentOutputError
from app.agents.planner import Planner
from app.config.redaction import (
    clear_registered_secrets,
    redact_text,
    redact_value,
    register_secret,
)
from app.domain import FailureCategory
from app.models.openai_compatible import OpenAICompatibleProvider, extract_json_object
from app.models.pricing import Pricing
from app.models.provider import LLMError

from tests.helpers import ScriptedProvider, plan_response


def make_provider(handler, **kwargs) -> OpenAICompatibleProvider:
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    defaults = dict(
        base_url="https://api.example.test",
        api_key="test-key",
        model="test-model",
        max_retries=0,
        client=client,
        pricing=Pricing(input_cost_per_mtok=1.0, output_cost_per_mtok=2.0),
    )
    defaults.update(kwargs)
    return OpenAICompatibleProvider(**defaults)


def completion_payload(content: str | None = None, tool_calls=None, usage=None):
    message: dict = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-1",
        "model": "test-model",
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        "usage": usage or {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
    }


@pytest.mark.asyncio
async def test_provider_json_mode_parses_fenced_json_and_usage():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=completion_payload(
                content='```json\n{"answer": 42}\n```',
                usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            ),
        )

    provider = make_provider(handler)
    response = await provider.complete(
        [{"role": "system", "content": "You output JSON"}, {"role": "user", "content": "hi"}],
        schema={"type": "object", "properties": {"answer": {"type": "integer"}}},
            schema_name="submit_answer",
    )
    await provider.aclose()
    assert captured["url"] == "https://api.example.test/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    body = captured["body"]
    assert body["response_format"] == {"type": "json_object"}
    assert "submit_answer" not in json.dumps(body.get("tools", []))
    assert "JSON Schema" in body["messages"][0]["content"]
    assert response.structured == {"answer": 42}
    assert response.usage.prompt_tokens == 1000
    assert response.usage.completion_tokens == 500
    assert response.usage.total_tokens == 1500
    # 1000/1M * $1 + 500/1M * $2 = 0.001 + 0.001 = 0.002
    assert response.usage.cost_usd == pytest.approx(0.002)


@pytest.mark.asyncio
async def test_provider_tool_structured_mode_parses_tool_call():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=completion_payload(
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "submit_answer", "arguments": '{"answer": 7}'},
                    }
                ]
            ),
        )

    provider = make_provider(handler, structured_mode="tool")
    response = await provider.complete(
        [{"role": "user", "content": "compute"}],
        schema={"type": "object"},
        schema_name="submit_answer",
    )
    await provider.aclose()
    body = captured["body"]
    assert body["tools"][0]["function"]["name"] == "submit_answer"
    assert body["tool_choice"] == {"type": "function", "function": {"name": "submit_answer"}}
    assert response.structured == {"answer": 7}
    assert response.tool_calls[0]["name"] == "submit_answer"


@pytest.mark.asyncio
async def test_provider_retries_transient_errors(monkeypatch):
    calls = {"n": 0}

    async def fake_sleep(_):
        return None

    monkeypatch.setattr("app.models.openai_compatible.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="overloaded")
        return httpx.Response(200, json=completion_payload(content='{"ok": true}'))

    provider = make_provider(handler, max_retries=1)
    response = await provider.complete(
        [{"role": "user", "content": "hi"}], schema={"type": "object"}, schema_name="x"
    )
    await provider.aclose()
    assert calls["n"] == 2
    assert response.structured == {"ok": True}


@pytest.mark.asyncio
async def test_provider_errors_classified():
    def context_handler(request):
        return httpx.Response(400, text="maximum context length exceeded")

    provider = make_provider(context_handler)
    with pytest.raises(LLMError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])
    await provider.aclose()
    assert exc_info.value.category == FailureCategory.CONTEXT_LIMIT
    assert not exc_info.value.retryable

    def timeout_handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    provider = make_provider(timeout_handler)
    with pytest.raises(LLMError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])
    await provider.aclose()
    assert exc_info.value.category == FailureCategory.TIMEOUT

    provider = make_provider(lambda request: httpx.Response(200, json=completion_payload(content="not json")))
    with pytest.raises(LLMError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "hi"}], schema={"type": "object"}, schema_name="x"
        )
    await provider.aclose()
    assert exc_info.value.category == FailureCategory.MODEL_ERROR

    provider = make_provider(lambda request: httpx.Response(200, json=completion_payload()), api_key="")
    with pytest.raises(LLMError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])
    await provider.aclose()
    assert "LLM_API_KEY" in exc_info.value.message


@pytest.mark.asyncio
async def test_opencode_go_session_headers_are_sent_and_stable():
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), {k.lower(): v for k, v in request.headers.items()}))
        return httpx.Response(200, json=completion_payload(content='{"ok": true}'))

    provider = make_provider(handler, base_url="https://opencode.ai/inference/go/openai/v1")
    for _ in range(2):
        await provider.complete(
            [{"role": "user", "content": "hi"}], schema={"type": "object"}, schema_name="x"
        )
    await provider.aclose()
    assert len(seen) == 2
    assert seen[0][0] == "https://opencode.ai/inference/go/openai/v1/chat/completions"
    first_session = seen[0][1]["x-opencode-session"]
    assert first_session.startswith("ses_")
    assert seen[1][1]["x-opencode-session"] == first_session
    assert seen[0][1]["user-agent"] == "looppilot/0.1"

    # Explicit session ID is honored
    seen.clear()
    provider = make_provider(
        handler,
        base_url="https://opencode.ai/inference/go/openai/v1",
        session_id="ses_fixed_123",
    )
    await provider.complete([{"role": "user", "content": "hi"}], schema={"type": "object"})
    await provider.aclose()
    assert seen[0][1]["x-opencode-session"] == "ses_fixed_123"

    # Non-OpenCode endpoints do not get the session header
    seen.clear()
    provider = make_provider(handler)
    await provider.complete([{"role": "user", "content": "hi"}], schema={"type": "object"})
    await provider.aclose()
    assert "x-opencode-session" not in seen[0][1]


@pytest.mark.asyncio
async def test_provider_per_model_pricing_and_model_override():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body["model"])
        return httpx.Response(
            200,
            json=completion_payload(
                content='{"ok": true}',
                usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            ),
        )

    provider = make_provider(
        handler,
        model="base-model",
        pricing=Pricing(input_cost_per_mtok=1.0, output_cost_per_mtok=2.0),
        model_pricing={
            "base-model": Pricing(input_cost_per_mtok=1.0, output_cost_per_mtok=2.0),
            "strong-model": Pricing(input_cost_per_mtok=1.0, output_cost_per_mtok=3.0),
        },
    )
    base_resp = await provider.complete(
        [{"role": "user", "content": "hi"}], schema={"type": "object"}, schema_name="x"
    )
    strong_resp = await provider.complete(
        [{"role": "user", "content": "hi"}],
        schema={"type": "object"},
        schema_name="x",
        model="strong-model",
    )
    await provider.aclose()
    assert captured == ["base-model", "strong-model"]
    assert base_resp.usage.cost_usd == pytest.approx(0.002)
    assert strong_resp.usage.cost_usd == pytest.approx(0.0025)


def test_provider_from_settings_builds_pricing_map():
    from app.config.settings import Settings
    from app.models.openai_compatible import provider_from_settings

    settings = Settings(
        llm_api_key="test",
        llm_base_url="https://api.example.test",
        llm_model="base-model",
        llm_input_cost_per_mtok=0.1,
        llm_output_cost_per_mtok=0.2,
        llm_escalation_model="strong-model",
        llm_escalation_input_cost_per_mtok=1.0,
        llm_escalation_output_cost_per_mtok=3.0,
    )
    provider = provider_from_settings(settings)
    assert provider.model_pricing["base-model"].input_cost_per_mtok == 0.1
    assert provider.model_pricing["strong-model"].input_cost_per_mtok == 1.0
    assert provider.model_pricing["strong-model"].output_cost_per_mtok == 3.0


@pytest.mark.asyncio
async def test_provider_generic_tool_calling_passthrough():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=completion_payload(
                tool_calls=[{"id": "1", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"x"}'}}]
            ),
        )

    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    provider = make_provider(handler)
    response = await provider.complete(
        [{"role": "user", "content": "use tool"}], tools=tools, tool_choice="auto"
    )
    await provider.aclose()
    assert captured["body"]["tools"] == tools
    assert captured["body"]["tool_choice"] == "auto"
    assert response.tool_calls[0]["arguments"] == {"q": "x"}


def test_extract_json_object_handles_fences_and_prose():
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('Here is the result: {"a": {"b": 2}} thanks') == {"a": {"b": 2}}
    assert extract_json_object("no json here") is None


def test_redaction_text_and_values():
    clear_registered_secrets()
    register_secret("super-secret-value")
    text = "Authorization: Bearer abcdefghijk and key sk-1234567890 and super-secret-value password=hunter2"
    redacted = redact_text(text)
    assert "super-secret-value" not in redacted
    assert "sk-1234567890" not in redacted
    assert "hunter2" not in redacted
    data = redact_value({"api_key": "abc", "nested": {"password": "x", "safe": "ok"}})
    assert data["api_key"] == "***REDACTED***"
    assert data["nested"]["password"] == "***REDACTED***"
    assert data["nested"]["safe"] == "ok"
    clear_registered_secrets()


def test_validate_action_and_decision():
    assert validate_action({"type": "navigate", "url": "http://localhost/x"}) == {
        "type": "navigate",
        "url": "http://localhost/x",
    }
    assert validate_action({"type": "wait", "milliseconds": 99999})["milliseconds"] == 10000
    assert validate_action({"type": "save_results", "items": [{"a": 1}]})["items"] == [{"a": 1}]
    assert validate_action({"type": "finish", "result": "done"})["extracted"] == {}
    assert validate_action({"type": "request_human", "reason": "conflict"})["type"] == "request_human"

    bad_actions = [
        {"type": "navigate", "url": "ftp://x"},
        {"type": "navigate", "url": "not-a-url"},
        {"type": "click"},
        {"type": "fill", "ref": "e1"},
        {"type": "select", "ref": "e1", "value": {"a": 1}},
        {"type": "scroll", "direction": "left"},
        {"type": "save_results", "items": []},
        {"type": "finish", "result": ""},
        {"type": "request_human", "reason": ""},
        {"type": "explode"},
    ]
    for bad in bad_actions:
        with pytest.raises(AgentOutputError):
            validate_action(bad)

    decision = validate_decision(
        {
            "reasoning": "click it",
            "action": {"type": "click", "ref": "e2"},
            "expected_outcome": {"assertions": [{"type": "text_present", "value": "Done"}]},
            "completed_step_indices": ["1", "x", 2],
        }
    )
    assert decision["action"]["ref"] == "e2"
    assert decision["expected_outcome"]["assertions"][0]["type"] == "text_present"
    assert decision["completed_step_indices"] == [1, 2]

    with pytest.raises(AgentOutputError):
        validate_decision(
            {
                "reasoning": "x",
                "action": {"type": "click", "ref": "e1"},
                "expected_outcome": {"assertions": [{"type": "unknown"}]},
            }
        )


@pytest.mark.asyncio
async def test_planner_uses_provided_criteria_and_validates_generated():
    class S:
        max_observation_chars = 4000

    provider = ScriptedProvider([plan_response()])
    planner = Planner(provider, S())
    result = await planner.create_plan(
        objective="test",
        start_url="http://localhost/shop",
        observation={"url": "http://localhost/shop", "title": "Shop", "text": "", "headings": [], "elements": []},
        state={"plan_revisions": 0, "plan": {"steps": []}},
        provided_criteria=[{"type": "text_present", "value": "Shop"}],
    )
    assert result["success_criteria"] == [{"type": "text_present", "value": "Shop"}]
    assert len(result["plan"]["steps"]) == 2

    # Generated criteria validation failure
    bad = plan_response()
    bad["success_criteria"] = [{"type": "made_up"}]
    planner2 = Planner(ScriptedProvider([bad]), S())
    with pytest.raises(AgentOutputError):
        await planner2.create_plan(
            objective="test",
            start_url=None,
            observation={"url": "about:blank", "title": "", "text": "", "headings": [], "elements": []},
            state={"plan_revisions": 0, "plan": {"steps": []}},
        )
