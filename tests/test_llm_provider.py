"""Unit tests for the unified ``openontology.runtime.llm_provider`` substrate."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from openontology.runtime.llm_provider import (
    ResolvedLLMEndpoint,
    encode_tool_name,
    format_openai_messages,
    format_openai_tools,
    has_configured_llm,
    invoke_openai_chat,
    resolve_llm_endpoint,
)


def test_resolve_llm_endpoint_profiles_and_untrusted_base_url_guard() -> None:
    env_ds = {"DEEPSEEK_API_KEY": "sk-test-ds-123"}
    ep_sim = resolve_llm_endpoint(profile="sim", environ=env_ds)
    assert ep_sim.model == "deepseek-flash"
    assert ep_sim.base_url == "https://api.deepseek.com/v1"
    assert ep_sim.provider == "deepseek"

    ep_counter = resolve_llm_endpoint(profile="counter", environ=env_ds)
    assert ep_counter.model == "deepseek-chat"
    assert ep_counter.base_url == "https://api.deepseek.com/v1"

    ep_red = resolve_llm_endpoint(profile="distill_red_team", environ=env_ds)
    assert ep_red.model == "deepseek-v4-pro"
    assert ep_red.temperature is None

    # Security: NEVER forward ambient env API key to untrusted custom base_url
    for prof in ("sim", "counter", "person", "distill_generator"):
        with pytest.raises(ValueError, match="untrusted custom base_url"):
            resolve_llm_endpoint(profile=prof, base_url="https://evil.example.com/v1", environ=env_ds)

    # Explicit api_key with custom base_url is allowed
    ep_explicit = resolve_llm_endpoint(
        profile="counter",
        api_key="sk-custom",
        base_url="https://custom.internal/v1",
        model="custom-m",
        environ={},
    )
    assert ep_explicit.api_key == "sk-custom"
    assert ep_explicit.base_url == "https://custom.internal/v1"
    assert ep_explicit.model == "custom-m"

    assert has_configured_llm(profile="counter", environ=env_ds) is True


def test_invoke_openai_chat_retries_transient_errors_and_emits_telemetry() -> None:
    class TransientRateLimitError(RuntimeError):
        status_code = 429

    calls_seen: list[dict[str, Any]] = []

    class FakeCompletions:
        def create(self, **kw: Any) -> Any:
            calls_seen.append(kw)
            if len(calls_seen) == 1:
                raise TransientRateLimitError("429 busy")
            fn = SimpleNamespace(name=encode_tool_name("OrderSvc.create_order"), arguments='{"qty": 3}')
            tc = SimpleNamespace(id="call_99", function=fn)
            msg = SimpleNamespace(content="已下单", tool_calls=[tc])
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    telemetry: list[dict[str, Any]] = []
    ep = ResolvedLLMEndpoint(model="deepseek-chat", api_key="sk-fake", provider="deepseek")
    tools = [
        {
            "name": "OrderSvc.create_order",
            "description": "创建订单",
            "inputSchema": {"type": "object", "properties": {"qty": {"type": "integer"}}},
        }
    ]
    text, parsed = invoke_openai_chat(
        ep,
        system_prompt="sys",
        messages=[{"role": "user", "content": "来3个"}],
        tools=tools,
        max_retries=2,
        client=fake_client,
        on_telemetry=telemetry.append,
    )
    assert len(calls_seen) == 2
    assert text == "已下单"
    assert len(parsed) == 1
    assert parsed[0].name == "OrderSvc.create_order"
    assert parsed[0].arguments == {"qty": 3}
    assert len(telemetry) == 1
    assert telemetry[0]["ok"] is True
    assert telemetry[0]["attempts"] == 2
    assert telemetry[0]["tool_calls"] == 1


def test_format_openai_tools_and_messages_roundtrip() -> None:
    oa_tools, a2r, r2a = format_openai_tools([{"name": "Sales.quote", "description": "报价"}])
    assert oa_tools[0]["function"]["name"] == "Sales__quote"
    assert a2r["Sales__quote"] == "Sales.quote"
    msgs = format_openai_messages(
        "sys",
        [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [{"name": "Sales.quote", "arguments": {"x": 1}}]},
            {"role": "tool", "content": '{"ok": true}'},
        ],
        real_to_alias=r2a,
    )
    assert msgs[0] == {"role": "system", "content": "sys"}
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "Sales__quote"
    assert msgs[3]["tool_call_id"] == msgs[2]["tool_calls"][0]["id"]
