"""Multi-role / multi-provider LLM router for RFC-0005 Ontology Distillation.

Supports assigning distinct OpenAI-compatible endpoints & models per role:
* ``generator``   -- fast synthesis & code compilation (default: ``deepseek-flash`` / DeepSeek V4.1 Flash)
* ``simulator``   -- internal Role & virtual-society execution (default: ``deepseek-flash`` / DeepSeek V4.1 Flash)
* ``red_team``    -- adversarial commercial-loss exploit discovery (default: ``deepseek-v4-pro``)
* ``blind_judge`` -- independent read-only Mermaid/trace reviewer (default: ``deepseek-v4-pro``)

Any role can be overridden independently via environment variables:
``OO_DISTILL_<ROLE>_MODEL``, ``OO_DISTILL_<ROLE>_BASE_URL``, ``OO_DISTILL_<ROLE>_API_KEY``
(e.g., pointing ``RED_TEAM`` or ``BLIND_JUDGE`` at Gemini / OpenAI / Claude gateways).
"""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ContextManager, Literal, TypeVar

from openai import AsyncOpenAI, OpenAI
from pydantic import BaseModel

TModel = TypeVar("TModel", bound=BaseModel)
RoleSlot = Literal["generator", "simulator", "red_team", "blind_judge"]

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_PYTHON_BLOCK_RE = re.compile(r"```(?:python|py)?\s*([\s\S]*?)```", re.IGNORECASE)


def _load_env_with_dotenv() -> dict[str, str]:
    env: dict[str, str] = {}
    for p in (
        Path.home() / ".dsh" / ".env",
        Path.home() / ".openontology" / ".env",
        Path.home() / ".gemini" / "config" / "plugins" / "openontology" / ".env",
    ):
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and v:
                    env[k] = v
        except OSError:
            continue
    env.update({k: v for k, v in os.environ.items() if v})
    return env


@dataclass(frozen=True)
class ModelEndpointConfig:
    model: str
    base_url: str
    api_key: str
    temperature: float | None = 0.2
    max_tokens: int = 8192


def resolve_role_endpoint(slot: RoleSlot) -> ModelEndpointConfig:
    """Resolve model/endpoint for a distillation role slot from env vars."""
    env = _load_env_with_dotenv()
    prefix = f"OO_DISTILL_{slot.upper()}_"

    custom_key = env.get(f"{prefix}API_KEY")
    custom_base = env.get(f"{prefix}BASE_URL")
    custom_model = env.get(f"{prefix}MODEL")

    # Default to DeepSeek (chat for fast generation/simulation, reasoner for red_team/blind_judge)
    fallback_key = env.get("OO_SIM_API_KEY") or env.get("DEEPSEEK_API_KEY") or env.get("OPENAI_API_KEY") or ""
    api_key = custom_key or fallback_key
    if not api_key:
        raise ValueError(
            f"No API key configured for distillation slot {slot!r}. "
            "Set DEEPSEEK_API_KEY, OO_SIM_API_KEY, OPENAI_API_KEY, or OO_DISTILL_<ROLE>_API_KEY."
        )

    using_deepseek = not custom_base and bool(env.get("DEEPSEEK_API_KEY") or env.get("OO_SIM_API_KEY"))
    if custom_base:
        base_url = custom_base
    elif using_deepseek:
        base_url = env.get("DEEPSEEK_BASE_URL") or env.get("OO_SIM_BASE_URL") or "https://api.deepseek.com/v1"
    else:
        base_url = env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"

    if custom_model:
        model = custom_model
    elif using_deepseek:
        if slot in ("red_team", "blind_judge"):
            model = env.get("DEEPSEEK_REASONER_MODEL") or "deepseek-v4-pro"
        else:
            model = env.get("DEEPSEEK_MODEL") or "deepseek-flash"
    else:
        model = env.get("OPENAI_MODEL") or "gpt-4o-mini"

    ml = model.lower()
    is_reasoner = any(tok in ml for tok in ("reasoner", "deepseek-flash", "deepseek-v4-pro")) or ml.startswith(("o1", "o3"))
    temp = None if is_reasoner else (0.4 if slot == "generator" else 0.15)
    return ModelEndpointConfig(model=model, base_url=base_url, api_key=api_key, temperature=temp)


def extract_json_payload(raw_text: str) -> Any:
    """Robustly parse JSON object/array from raw LLM output (handling markdown fences & preambles)."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty LLM response when JSON was expected")

    candidates: list[str] = []
    for m in _JSON_BLOCK_RE.finditer(text):
        candidates.append(m.group(1).strip())
    candidates.append(text)

    # Also locate outermost {...} or [...]
    for open_c, close_c in (("{", "}"), ("[", "]")):
        i = text.find(open_c)
        j = text.rfind(close_c)
        if i != -1 and j > i:
            candidates.append(text[i : j + 1])

    last_err: Exception | None = None
    for cand in candidates:
        try:
            return json.loads(cand)
        except Exception as exc:
            last_err = exc
    raise ValueError(f"Could not parse JSON from LLM output: {last_err}; snippet={text[:300]!r}")


def extract_python_code(raw_text: str) -> str:
    """Extract clean Python module source from markdown fenced or raw LLM output (including truncated fences)."""
    text = (raw_text or "").strip()
    blocks = [m.group(1).strip() for m in _PYTHON_BLOCK_RE.finditer(text)]
    if blocks:
        # Pick the longest fenced block (handles commentary + final module)
        return max(blocks, key=len).strip() + "\n"
    # Handle truncated response with an opening ```python fence but no closing ```
    open_match = re.search(r"```(?:python|py)?\s*\n([\s\S]*)$", text, re.IGNORECASE)
    if open_match:
        body = open_match.group(1).rstrip()
        if body.endswith("```"):
            body = body[:-3].rstrip()
        return body + "\n"
    return text + "\n"


@dataclass
class DistillLLMRouter:
    """Centralized LLM client pool with per-slot routing, retries, and token accounting."""

    endpoints: dict[RoleSlot, ModelEndpointConfig] = field(default_factory=dict)
    max_retries: int = 3
    timeout_seconds: float = 180.0
    max_concurrency: int | None = None
    usage_totals: dict[str, int] = field(
        default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
    )
    _sync_clients: dict[RoleSlot, OpenAI] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _concurrency_sem: threading.BoundedSemaphore | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.max_concurrency is not None:
            limit = max(1, int(self.max_concurrency))
            self.max_concurrency = limit
            self._concurrency_sem = threading.BoundedSemaphore(limit)

    def set_max_concurrency(self, limit: int | None) -> None:
        """Configure a process-wide in-flight LLM call semaphore (prevents nested-pool 429 bursts)."""
        with self._lock:
            if limit is None:
                self.max_concurrency = None
                self._concurrency_sem = None
            else:
                capped = max(1, int(limit))
                self.max_concurrency = capped
                self._concurrency_sem = threading.BoundedSemaphore(capped)

    def _acquire_slot(self) -> ContextManager[Any]:
        sem = self._concurrency_sem
        return sem if sem is not None else nullcontext()

    @classmethod
    def from_env(
        cls,
        overrides: dict[RoleSlot, ModelEndpointConfig] | None = None,
    ) -> "DistillLLMRouter":
        eps: dict[RoleSlot, ModelEndpointConfig] = {}
        for slot in ("generator", "simulator", "red_team", "blind_judge"):
            if overrides and slot in overrides:
                eps[slot] = overrides[slot]
            else:
                eps[slot] = resolve_role_endpoint(slot)  # type: ignore[arg-type]
        return cls(endpoints=eps)

    def model_summary(self) -> dict[str, str]:
        return {slot: f"{cfg.model} @ {cfg.base_url}" for slot, cfg in self.endpoints.items()}

    def _client(self, slot: RoleSlot) -> OpenAI:
        with self._lock:
            if slot not in self._sync_clients:
                cfg = self.endpoints[slot]
                self._sync_clients[slot] = OpenAI(
                    api_key=cfg.api_key,
                    base_url=cfg.base_url,
                    timeout=self.timeout_seconds,
                )
            return self._sync_clients[slot]

    def build_agents_model(self, slot: RoleSlot) -> Any:
        """Build an ``agents.OpenAIChatCompletionsModel`` bound to this role's endpoint."""
        from agents import OpenAIChatCompletionsModel

        cfg = self.endpoints[slot]
        # Note: OpenAI Agents SDK tool-calling works most reliably with chat models;
        # if a slot uses deepseek-reasoner and tool calling is needed, caller can pick simulator/red_team appropriately.
        async_client = AsyncOpenAI(
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            timeout=self.timeout_seconds,
        )
        return OpenAIChatCompletionsModel(model=cfg.model, openai_client=async_client)

    def complete_text(
        self,
        slot: RoleSlot,
        *,
        system: str,
        user: str,
        temperature: float | None = None,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        cfg = self.endpoints[slot]
        client = self._client(slot)
        eff_temp = cfg.temperature if temperature is None else temperature
        ml = cfg.model.lower()
        is_reasoner = any(tok in ml for tok in ("reasoner", "deepseek-flash", "deepseek-v4-pro")) or ml.startswith(("o1", "o3"))
        eff_max_tokens = max_tokens or cfg.max_tokens
        if is_reasoner:
            eff_max_tokens = max(eff_max_tokens, 16384)

        req: dict[str, Any] = {
            "model": cfg.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": eff_max_tokens,
        }
        if not is_reasoner and eff_temp is not None:
            req["temperature"] = eff_temp
        if json_mode and not is_reasoner:
            req["response_format"] = {"type": "json_object"}

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                with self._acquire_slot():
                    resp = client.chat.completions.create(**req)
                usage = getattr(resp, "usage", None)
                with self._lock:
                    if usage is not None:
                        self.usage_totals["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
                        self.usage_totals["completion_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)
                    self.usage_totals["calls"] += 1
                return str(resp.choices[0].message.content or "")
            except Exception as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"LLM completion failed: {last_err}")

    def complete_json(
        self,
        slot: RoleSlot,
        *,
        system: str,
        user: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        raw = self.complete_text(
            slot,
            system=system,
            user=user,
            temperature=temperature,
            json_mode=True,
            max_tokens=max_tokens,
        )
        try:
            return extract_json_payload(raw)
        except ValueError:
            # One deterministic JSON-repair retry
            repaired = self.complete_text(
                "generator",
                system="You are a strict JSON repair formatter. Output ONLY valid JSON with zero prose.",
                user=f"Repair the following into valid JSON without losing any data:\n\n{raw}",
                temperature=0.0,
                json_mode=True,
            )
            return extract_json_payload(repaired)

    def complete_model(
        self,
        slot: RoleSlot,
        schema: type[TModel],
        *,
        system: str,
        user: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> TModel:
        data = self.complete_json(
            slot,
            system=system,
            user=user,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        try:
            return schema.model_validate(data)
        except Exception as exc:
            # One deterministic schema-alignment repair pass (handles minor field-name drift from reasoner models)
            repaired = self.complete_json(
                "generator",
                system="You are a strict JSON-to-Schema normalizer. Preserve all semantic content while fixing missing/misnamed fields to strictly satisfy the JSON Schema. Output ONLY valid JSON.",
                user=(
                    f"Validation error:\n{exc}\n\n"
                    f"Target JSON Schema:\n{json.dumps(schema.model_json_schema(), ensure_ascii=False)}\n\n"
                    f"Original JSON:\n{json.dumps(data, ensure_ascii=False, indent=2)}"
                ),
                temperature=0.0,
                max_tokens=max_tokens,
            )
            return schema.model_validate(repaired)
