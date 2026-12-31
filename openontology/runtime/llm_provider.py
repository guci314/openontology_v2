"""Unified OpenAI-compatible & Agents SDK LLM provider substrate (Layer B · Runtime PSM).

Consolidates credential loading, SSRF/key-exfiltration base_url guarding, tool/message
formatting, transient-error retry, and client construction across:
* ``OpenAIAgentsRoleRunner`` & ``OpenAICompatibleLLMClient`` (``openai_agents.py``)
* ``brain_sim.py`` (pure-PIM brain simulation)
* ``counter_chat.py`` (RFC-0012 public counter & private chat)
* ``openontology/distill/llm.py`` (RFC-0005 multi-role distillation)
* ``openontology_stdlib/person_pool.py`` (natural-person LLM brains)
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

DEFAULT_DOTENV_PATHS: tuple[Path, ...] = (
    Path.home() / ".dsh" / ".env",
    Path.home() / ".openontology" / ".env",
    Path.home() / ".gemini" / "config" / "plugins" / "openontology" / ".env",
)

DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"


@dataclass(frozen=True)
class ResolvedLLMEndpoint:
    """Resolved provider configuration for an OpenAI-compatible Chat Completions call."""

    model: str
    api_key: str
    base_url: str | None = None
    provider: str = "openai_compatible"
    timeout: float = 45.0
    temperature: float | None = None
    max_tokens: int | None = None
    supports_vision: bool | None = None

    @property
    def vision_enabled(self) -> bool:
        from .multimodal import model_supports_vision

        return model_supports_vision(self.model, explicit=self.supports_vision)


@dataclass(frozen=True)
class ParsedToolCall:
    """Normalized function-call parsed from an OpenAI-compatible completion."""

    id: str
    name: str
    arguments: dict[str, Any]


def read_dotenv_values(path: Path) -> dict[str, str]:
    """Parse ``KEY=VALUE`` pairs from a dotenv file, ignoring comments and blanks."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v:
                out[k] = v
    except OSError:
        return {}
    return out


def load_llm_env(
    extra_dotenv_paths: Sequence[Path] = (),
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load merged LLM environment from standard dotenv locations overridden by process env."""
    env: dict[str, str] = {}
    for p in (*DEFAULT_DOTENV_PATHS, *extra_dotenv_paths):
        env.update(read_dotenv_values(p))
    src_env = os.environ if environ is None else environ
    env.update({k: v for k, v in src_env.items() if v})
    return env


def _assert_trusted_base_url(
    base_url: str | None,
    *,
    explicit_api_key: str | None,
    env: Mapping[str, str],
) -> None:
    """Security guard: never forward ambient environment API keys to an untrusted custom base_url."""
    if not base_url or explicit_api_key:
        return
    trusted_bases = {
        b.rstrip("/")
        for b in (
            env.get("OO_COUNTER_BASE_URL"),
            env.get("OO_SIM_BASE_URL"),
            env.get("DEEPSEEK_BASE_URL"),
            env.get("OPENAI_BASE_URL"),
            DEEPSEEK_DEFAULT_BASE_URL,
            "https://api.deepseek.com",
            OPENAI_DEFAULT_BASE_URL,
        )
        if b
    }
    if base_url.rstrip("/") not in trusted_bases:
        raise ValueError(
            "Refusing to attach ambient environment API key to untrusted custom base_url; "
            "pass api_key explicitly or configure OO_SIM_BASE_URL / OO_COUNTER_BASE_URL in the environment."
        )


def resolve_llm_endpoint(
    *,
    profile: str = "default",
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float = 45.0,
    temperature: float | None = None,
    max_tokens: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> ResolvedLLMEndpoint:
    """Resolve model, base_url, and API key across all OpenOntology AI profiles.

    Supported profiles:
    * ``"default"`` / ``"sim"``: ``OO_SIM_*`` -> ``DEEPSEEK_*`` (default ``deepseek-flash``) -> ``OPENAI_*``
    * ``"counter"``: ``OO_COUNTER_*`` -> ``OO_SIM_*`` -> ``DEEPSEEK_*`` (default ``deepseek-chat``) -> ``OPENAI_*``
    * ``"person"``: ``OO_SIM_*`` -> ``DEEPSEEK_*`` (default ``deepseek-chat``) -> ``OPENAI_*``
    * ``"distill_<slot>"`` (e.g. ``"distill_generator"``, ``"distill_red_team"``):
      ``OO_DISTILL_<SLOT>_*`` -> ``OO_SIM_*`` / ``DEEPSEEK_*`` -> ``OPENAI_*``
    """
    env = load_llm_env(environ=environ)
    _assert_trusted_base_url(base_url, explicit_api_key=api_key, env=env)

    prof = (profile or "default").strip().lower()
    if prof.startswith("distill_"):
        slot = prof[len("distill_") :]
        prefix = f"OO_DISTILL_{slot.upper()}_"
        custom_key = api_key or env.get(f"{prefix}API_KEY")
        custom_base = base_url or env.get(f"{prefix}BASE_URL")
        custom_model = model or env.get(f"{prefix}MODEL")
        fallback_key = env.get("OO_SIM_API_KEY") or env.get("DEEPSEEK_API_KEY") or env.get("OPENAI_API_KEY") or ""
        eff_key = custom_key or fallback_key
        if not eff_key:
            raise ValueError(
                f"No API key configured for distillation slot {slot!r}. "
                "Set DEEPSEEK_API_KEY, OO_SIM_API_KEY, OPENAI_API_KEY, or OO_DISTILL_<ROLE>_API_KEY."
            )
        using_deepseek = not custom_base and bool(env.get("DEEPSEEK_API_KEY") or env.get("OO_SIM_API_KEY"))
        if custom_base:
            eff_base: str | None = custom_base
        elif using_deepseek:
            eff_base = env.get("DEEPSEEK_BASE_URL") or env.get("OO_SIM_BASE_URL") or DEEPSEEK_DEFAULT_BASE_URL
        else:
            eff_base = env.get("OPENAI_BASE_URL") or OPENAI_DEFAULT_BASE_URL
        if custom_model:
            eff_model = custom_model
        elif using_deepseek:
            if slot in ("red_team", "blind_judge"):
                eff_model = env.get("DEEPSEEK_REASONER_MODEL") or "deepseek-v4-pro"
            else:
                eff_model = env.get("DEEPSEEK_MODEL") or "deepseek-flash"
        else:
            eff_model = env.get("OPENAI_MODEL") or "gpt-4o-mini"
        ml = eff_model.lower()
        is_reasoner = any(tok in ml for tok in ("reasoner", "deepseek-flash", "deepseek-v4-pro")) or ml.startswith(("o1", "o3"))
        eff_temp = temperature if temperature is not None else (None if is_reasoner else (0.4 if slot == "generator" else 0.15))
        return ResolvedLLMEndpoint(
            model=eff_model,
            api_key=eff_key,
            base_url=eff_base,
            provider="deepseek" if using_deepseek else "openai_compatible",
            timeout=timeout,
            temperature=eff_temp,
            max_tokens=max_tokens if max_tokens is not None else 8192,
        )

    if prof == "counter":
        eff_key = (
            api_key
            or env.get("OO_COUNTER_API_KEY")
            or env.get("OO_SIM_API_KEY")
            or env.get("DEEPSEEK_API_KEY")
            or env.get("OPENAI_API_KEY")
        )
        if not eff_key:
            raise RuntimeError("NO_COUNTER_LLM_KEY")
        using_deepseek = (
            api_key is None
            and not env.get("OO_COUNTER_API_KEY")
            and not env.get("OO_SIM_API_KEY")
            and bool(env.get("DEEPSEEK_API_KEY"))
        )
        eff_base = (
            base_url
            or env.get("OO_COUNTER_BASE_URL")
            or env.get("OO_SIM_BASE_URL")
            or (env.get("DEEPSEEK_BASE_URL") or DEEPSEEK_DEFAULT_BASE_URL if using_deepseek else env.get("OPENAI_BASE_URL"))
        )
        eff_model = (
            model
            or env.get("OO_COUNTER_MODEL")
            or env.get("OO_SIM_MODEL")
            or (env.get("DEEPSEEK_MODEL") or "deepseek-chat" if using_deepseek else env.get("OPENAI_MODEL") or "gpt-4o-mini")
        )
        return ResolvedLLMEndpoint(
            model=eff_model,
            api_key=eff_key,
            base_url=eff_base,
            provider="deepseek" if using_deepseek else "openai_compatible",
            timeout=timeout,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    # Default / sim / person profile
    eff_key = (
        api_key
        or env.get("OO_SIM_API_KEY")
        or env.get("DEEPSEEK_API_KEY")
        or env.get("OPENAI_API_KEY")
    )
    if not eff_key:
        raise ValueError(
            "No LLM API key found. Set OO_SIM_API_KEY, DEEPSEEK_API_KEY, "
            "or OPENAI_API_KEY (or pass api_key / model explicitly)."
        )
    using_deepseek = (
        api_key is None
        and not env.get("OO_SIM_API_KEY")
        and bool(env.get("DEEPSEEK_API_KEY"))
    )
    eff_base = (
        base_url
        or env.get("OO_SIM_BASE_URL")
        or (env.get("DEEPSEEK_BASE_URL") or DEEPSEEK_DEFAULT_BASE_URL if using_deepseek else env.get("OPENAI_BASE_URL"))
    )
    default_ds_model = "deepseek-chat" if prof == "person" else "deepseek-flash"
    eff_model = (
        model
        or env.get("OO_SIM_MODEL")
        or (env.get("DEEPSEEK_MODEL") or default_ds_model if using_deepseek else env.get("OPENAI_MODEL") or "gpt-4o-mini")
    )
    return ResolvedLLMEndpoint(
        model=eff_model,
        api_key=eff_key,
        base_url=eff_base,
        provider="deepseek" if using_deepseek else "openai_compatible",
        timeout=timeout,
        temperature=temperature,
        max_tokens=max_tokens,
    )


def has_configured_llm(
    profile: str = "default",
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True if credentials exist for the requested profile."""
    try:
        resolve_llm_endpoint(profile=profile, environ=environ)
        return True
    except (ValueError, RuntimeError):
        return False


def encode_tool_name(oo_name: str) -> str:
    """Encode dotted OpenOntology tool names (``Service.op``) into OpenAI-safe ``Service__op``."""
    return re.sub(r"[^A-Za-z0-9_-]+", "__", str(oo_name))


def format_openai_tools(
    tools: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str]]:
    """Convert MCP/OSDK tool dicts into OpenAI function-calling schema + bidirectional name maps."""
    oa_tools: list[dict[str, Any]] = []
    alias_to_real: dict[str, str] = {}
    real_to_alias: dict[str, str] = {}
    for t in tools:
        real_name = str(t["name"])
        alias = encode_tool_name(real_name)
        alias_to_real[alias] = real_name
        real_to_alias[real_name] = alias
        oa_tools.append(
            {
                "type": "function",
                "function": {
                    "name": alias,
                    "description": str(t.get("description") or real_name)[:1024],
                    "parameters": dict(t.get("inputSchema") or {"type": "object", "properties": {}}),
                },
            }
        )
    return oa_tools, alias_to_real, real_to_alias


def format_openai_messages(
    system_prompt: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    real_to_alias: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Convert OpenOntology chat history into OpenAI Chat Completions message list."""
    oa_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    pending_call_ids: list[str] = []
    call_seq = 0
    r2a = real_to_alias or {}
    for msg in messages:
        role = str(msg.get("role") or "user")
        if role == "assistant" and msg.get("tool_calls"):
            tc_objs = []
            pending_call_ids = []
            for idx, tc in enumerate(msg["tool_calls"]):
                call_seq += 1
                cid = str(tc.get("id") or f"call_{call_seq}")
                pending_call_ids.append(cid)
                raw_name = str(tc["name"])
                tc_objs.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": r2a.get(raw_name, encode_tool_name(raw_name)),
                            "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                        },
                    }
                )
            oa_messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tc_objs})
        elif role == "tool":
            cid = str(msg.get("tool_call_id") or (pending_call_ids.pop(0) if pending_call_ids else f"call_{call_seq}"))
            oa_messages.append({"role": "tool", "tool_call_id": cid, "content": str(msg.get("content") or "{}")})
        else:
            raw_content = msg.get("content")
            if isinstance(raw_content, (list, tuple)):
                from .multimodal import to_openai_content

                oa_messages.append({"role": role, "content": to_openai_content(raw_content)})
            else:
                oa_messages.append({"role": role, "content": str(raw_content or "")})
    return oa_messages


def parse_openai_response(
    resp: Any,
    alias_to_real: Mapping[str, str],
) -> tuple[str, list[ParsedToolCall]]:
    """Parse text content and normalized tool calls from an OpenAI Chat Completions response."""
    choice_msg = resp.choices[0].message
    text = str(choice_msg.content or "")
    parsed: list[ParsedToolCall] = []
    for idx, tc in enumerate(getattr(choice_msg, "tool_calls", None) or ()):
        raw_name = str(tc.function.name)
        real_name = alias_to_real.get(raw_name, raw_name)
        raw_args = tc.function.arguments or "{}"
        if isinstance(raw_args, str):
            try:
                args_obj = json.loads(raw_args)
            except Exception:
                args_obj = {}
        else:
            args_obj = dict(raw_args)
        parsed.append(
            ParsedToolCall(
                id=str(getattr(tc, "id", None) or f"call_{idx}"),
                name=real_name,
                arguments=args_obj if isinstance(args_obj, dict) else {},
            )
        )
    return text, parsed


def build_sync_openai_client(endpoint: ResolvedLLMEndpoint) -> Any:
    """Create a synchronous ``openai.OpenAI`` client from a resolved endpoint."""
    from openai import OpenAI

    kw: dict[str, Any] = {"api_key": endpoint.api_key, "timeout": endpoint.timeout}
    if endpoint.base_url:
        kw["base_url"] = endpoint.base_url
    return OpenAI(**kw)


def build_async_openai_client(endpoint: ResolvedLLMEndpoint) -> Any:
    """Create an async ``openai.AsyncOpenAI`` client from a resolved endpoint."""
    from openai import AsyncOpenAI

    kw: dict[str, Any] = {"api_key": endpoint.api_key, "timeout": endpoint.timeout}
    if endpoint.base_url:
        kw["base_url"] = endpoint.base_url
    return AsyncOpenAI(**kw)


def build_agents_sdk_model(endpoint: ResolvedLLMEndpoint) -> Any:
    """Create an official OpenAI Agents SDK ``OpenAIChatCompletionsModel`` from a resolved endpoint."""
    from agents import OpenAIChatCompletionsModel

    return OpenAIChatCompletionsModel(
        model=endpoint.model,
        openai_client=build_async_openai_client(endpoint),
    )


def _is_transient_llm_error(exc: Exception) -> bool:
    name = type(exc).__name__.lower()
    if any(tok in name for tok in ("ratelimit", "timeout", "connection", "internalserver", "serviceunavailable")):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and status in (408, 429, 500, 502, 503, 504)


def invoke_openai_chat(
    endpoint: ResolvedLLMEndpoint,
    *,
    system_prompt: str,
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] = (),
    temperature: float | None = None,
    max_tokens: int | None = None,
    tool_choice: str | None = None,
    max_retries: int = 2,
    client: Any | None = None,
    on_telemetry: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, list[ParsedToolCall]]:
    """Unified synchronous OpenAI-compatible Chat Completions call with transient backoff retry."""
    eff_client = client if client is not None else build_sync_openai_client(endpoint)
    oa_tools, alias_to_real, real_to_alias = format_openai_tools(tools)
    oa_messages = format_openai_messages(system_prompt, messages, real_to_alias=real_to_alias)

    req_kw: dict[str, Any] = {"model": endpoint.model, "messages": oa_messages}
    if oa_tools:
        req_kw["tools"] = oa_tools
        if tool_choice:
            req_kw["tool_choice"] = tool_choice
    eff_temp = temperature if temperature is not None else endpoint.temperature
    if eff_temp is not None:
        req_kw["temperature"] = eff_temp
    eff_max_tok = max_tokens if max_tokens is not None else endpoint.max_tokens
    if eff_max_tok is not None:
        req_kw["max_tokens"] = eff_max_tok

    attempts = max(1, int(max_retries) + 1)
    t0 = time.monotonic()
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = eff_client.chat.completions.create(**req_kw)
            text, calls = parse_openai_response(resp, alias_to_real)
            if on_telemetry is not None:
                on_telemetry(
                    {
                        "provider": endpoint.provider,
                        "model": endpoint.model,
                        "attempts": attempt,
                        "elapsed_ms": int((time.monotonic() - t0) * 1000),
                        "tool_calls": len(calls),
                        "ok": True,
                    }
                )
            return text, calls
        except Exception as exc:
            last_exc = exc
            if attempt >= attempts or not _is_transient_llm_error(exc):
                if on_telemetry is not None:
                    on_telemetry(
                        {
                            "provider": endpoint.provider,
                            "model": endpoint.model,
                            "attempts": attempt,
                            "elapsed_ms": int((time.monotonic() - t0) * 1000),
                            "ok": False,
                            "error": type(exc).__name__,
                        }
                    )
                raise
            time.sleep(min(0.4 * attempt, 2.0))
    assert last_exc is not None
    raise last_exc
