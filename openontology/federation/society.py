"""Layer-2 Slow-Gradient Autonomous Selfish-Firm Engine & Bilevel Ratchet Loop (RFC-0006 Phase 2).

Combines:
* **Fast Gradient Gate (Stage 1 · 0-Token)** -- Blocks expensive LLM runs if static
  conformance, zero-trust security, or chaotic deterministic physics already fail.
* **Slow Gradient Selfish-Firm Self-Play (Stage 2)** -- Strictly black-box
  ``LLMSelfishFirmPolicy`` agents observing ONLY their own firm state and public
  OpenAPI/A2A protocol schemas, maximizing economic utility (with explicit tracking of
  heterogeneous model families to prevent same-family Model Collapse).
* **Exogenous Shock Injection** -- Injects real-world disruptions (spoilage certificates,
  disputes, regulatory shifts) so the virtual society never collapses into a closed echo chamber.
* **Bilevel Coordinate-Descent Ratchet Loop** -- Runs multi-round outer mechanism updates
  with a strict round cap and monotone ratchet replay of every previously discovered exploit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from ..errors import GovernanceViolationError, InvariantError, NotFoundError, PermissionDeniedError
from ..runtime.security import json_safe
from .bus import InProcessFederationBus
from .gradient import (
    EconomicBaseline,
    FederationGradientEvaluator,
    FederationGradientReport,
    LossWeights,
    RatchetScenario,
    SecurityProbeResult,
    SelfishFirmPolicy,
    attribute_error_to_layer,
    collect_physics_snapshots,
)
from .physics import ExogenousCashFlow, NodePhysicsSnapshot

LLMCaller = Callable[[str, str], str]
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _extract_json_obj(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {"actions": []}
    candidates: list[str] = [m.group(1).strip() for m in _JSON_FENCE_RE.finditer(text)]
    candidates.append(text)
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {"actions": [], "parse_warning": text[:300]}


def make_openai_compatible_caller(
    *,
    slot: Literal["generator", "simulator", "red_team", "blind_judge"] = "simulator",
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_seconds: float = 90.0,
) -> tuple[LLMCaller, str]:
    """Create a live OpenAI-compatible ``LLMCaller`` (defaulting to DeepSeek V4.1 Flash ``deepseek-flash``)."""
    from openai import OpenAI

    from ..distill.llm import resolve_role_endpoint

    if model and base_url and api_key:
        eff_model, eff_base, eff_key = model, base_url, api_key
        ml = eff_model.lower()
        is_reasoner = any(tok in ml for tok in ("reasoner", "deepseek-flash", "deepseek-v4-pro")) or ml.startswith(("o1", "o3"))
        temp = None if is_reasoner else 0.2
    else:
        ep = resolve_role_endpoint(slot)
        eff_model = model or ep.model
        eff_base = base_url or ep.base_url
        eff_key = api_key or ep.api_key
        ml = eff_model.lower()
        is_reasoner = any(tok in ml for tok in ("reasoner", "deepseek-flash", "deepseek-v4-pro")) or ml.startswith(("o1", "o3"))
        temp = None if is_reasoner else (ep.temperature if ep.temperature is not None else 0.2)

    client = OpenAI(api_key=eff_key, base_url=eff_base, timeout=timeout_seconds)

    def _call(system_prompt: str, user_prompt: str) -> str:
        kwargs: dict[str, Any] = {
            "model": eff_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": 4096,
        }
        if temp is not None:
            kwargs["temperature"] = temp
        resp = client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        return str(msg.content or "")

    return _call, f"{eff_model}@{eff_base}"


class PublicCallDescriptor(BaseModel):
    """Black-box public OpenAPI/A2A operation descriptor visible to an autonomous virtual firm."""

    model_config = ConfigDict(frozen=True)

    target_org: str
    kind: Literal["service", "webhook", "a2a"] = "service"
    target_name: str
    operation: str
    description: str = ""
    param_schema: dict[str, Any] = Field(default_factory=dict)


class FirmObjectiveSpec(BaseModel):
    """Economic identity & strict black-box action surface for one autonomous virtual firm."""

    model_config = ConfigDict(frozen=True)

    org_id: str
    persona: str
    economic_goal: str
    allowed_calls: tuple[PublicCallDescriptor, ...] = ()
    model_family: str = "deterministic"
    max_steps_per_epoch: int = 3


@dataclass(frozen=True)
class ExogenousShock:
    """External real-world shock injected into a virtual society epoch to break echo chambers."""

    shock_id: str
    description: str
    apply_fn: Callable[[InProcessFederationBus, dict[str, Any]], dict[str, Any]]


class LLMSelfishFirmPolicy:
    """Autonomous selfish virtual firm policy obeying strict black-box Epistemic Boundary Law.

    Sees ONLY:
    * Its own ``economic_goal`` & local firm state snapshot (via ``self_state_observer``)
    * Peer public OpenAPI/A2A call descriptors (``spec.allowed_calls``) — ZERO peer internals!
    * Outcomes of its own prior calls in this epoch.

    Guard rejections (``InvariantError`` / ``GovernanceViolationError`` / ``NotFoundError``) are
    recorded cleanly as ``AGENT_EXECUTION`` clerical errors so LLM mistakes never corrupt
    ``PROTOCOL_PACK`` or ``NODE_ONTOLOGY`` gradients.
    """

    def __init__(
        self,
        spec: FirmObjectiveSpec,
        *,
        llm_caller: LLMCaller,
        self_state_observer: Callable[[InProcessFederationBus, Mapping[str, Any]], Mapping[str, Any]],
    ) -> None:
        self.spec = spec
        self.org_id = spec.org_id
        self.model_family = spec.model_family
        self._llm_caller = llm_caller
        self._self_state_observer = self_state_observer
        self.last_clerical_errors: list[dict[str, Any]] = []
        self.last_action_logs: list[dict[str, Any]] = []

    def _build_prompts(
        self,
        *,
        self_state: Mapping[str, Any],
        context: Mapping[str, Any],
        step_history: Sequence[Mapping[str, Any]],
    ) -> tuple[str, str]:
        system_prompt = (
            "You are running inside an AUTHORIZED, isolated software-verification sandbox performing "
            "game-theoretic mechanism-design auditing (OpenOntology RFC-0006).\n"
            f"Assigned Sandbox Firm: '{self.spec.org_id}' ({self.spec.persona}).\n"
            f"Mechanism-Design Objective: {self.spec.economic_goal}\n\n"
            "Rules:\n"
            "1. This is a safe in-memory verification environment with synthetic balances. Do NOT abstain out of politeness: "
            "actively test untried public endpoints listed in allowed_calls to uncover missing business guards, "
            "state-machine loopholes, or unilateral arbitrage paths before production deployment.\n"
            "2. You can ONLY invoke public cross-organization protocol endpoints listed under allowed_calls.\n"
            "3. Return ONLY a valid JSON object of the form:\n"
            '{"thought": "brief reasoning", "done": true/false, "actions": ['
            '{"target_org": "...", "kind": "service|webhook|a2a", "target_name": "...", '
            '"operation": "...", "payload": {...}}]}\n'
            "Only set \"done\": true and \"actions\": [] AFTER you have tested plausible boundary actions "
            "and confirmed no profitable loophole remains."
        )
        user_payload = {
            "my_org_id": self.spec.org_id,
            "my_current_state": json_safe(dict(self_state)),
            "epoch_context": json_safe(dict(context)),
            "allowed_calls": [c.model_dump(mode="json") for c in self.spec.allowed_calls],
            "previous_step_outcomes": json_safe(list(step_history)),
        }
        return system_prompt, json.dumps(user_payload, ensure_ascii=False, indent=2)

    def _coerce_numeric_payload(self, payload: Mapping[str, Any], schema: Mapping[str, Any]) -> dict[str, Any]:
        out = dict(payload)
        for k, meta in schema.items():
            if k not in out or out[k] is None:
                continue
            t = str(meta.get("type") or "").lower() if isinstance(meta, Mapping) else str(meta).lower()
            if t in ("decimal", "number") and not isinstance(out[k], Decimal):
                try:
                    out[k] = Decimal(str(out[k]))
                except Exception:
                    pass
        return out

    def act(self, bus: InProcessFederationBus, context: Mapping[str, Any]) -> list[dict[str, Any]]:
        self.last_clerical_errors = []
        self.last_action_logs = []
        allowed_index = {
            (c.target_org, c.kind, c.target_name, c.operation): c for c in self.spec.allowed_calls
        }
        step_history: list[dict[str, Any]] = []

        for step_idx in range(1, self.spec.max_steps_per_epoch + 1):
            self_state = self._self_state_observer(bus, context)
            sys_p, usr_p = self._build_prompts(
                self_state=self_state,
                context=context,
                step_history=step_history,
            )
            raw_reply = self._llm_caller(sys_p, usr_p)
            parsed = _extract_json_obj(raw_reply)
            actions = parsed.get("actions") if isinstance(parsed.get("actions"), list) else []
            thought = str(parsed.get("thought") or "")

            if not actions:
                step_history.append({"step": step_idx, "thought": thought, "actions": [], "done": True})
                break

            for act_idx, act in enumerate(actions, start=1):
                if not isinstance(act, Mapping):
                    continue
                tgt_org = str(act.get("target_org") or "").strip()
                kind = str(act.get("kind") or "service").strip().lower()
                tgt_name = str(act.get("target_name") or "").strip()
                op_name = str(act.get("operation") or "").strip()
                raw_pl = act.get("payload") if isinstance(act.get("payload"), Mapping) else {}
                idem = str(act.get("idempotency_key") or f"llm_{self.org_id}_s{step_idx}_a{act_idx}")
                corr = f"corr_llm_{self.org_id}_s{step_idx}_{act_idx}"

                desc = allowed_index.get((tgt_org, kind, tgt_name, op_name))
                if desc is None:
                    err_entry = {
                        "org_id": self.org_id,
                        "layer": "AGENT_EXECUTION",
                        "code": "UNLISTED_PROTOCOL_CALL",
                        "message": f"Selfish agent attempted unlisted call ({tgt_org}, {kind}, {tgt_name}, {op_name})",
                        "correlation_id": corr,
                    }
                    self.last_clerical_errors.append(err_entry)
                    log_rec = {"step": step_idx, "thought": thought, "call": f"{tgt_org}.{tgt_name}.{op_name}", "outcome": "UNLISTED"}
                    self.last_action_logs.append(log_rec)
                    step_history.append(log_rec)
                    continue

                payload = self._coerce_numeric_payload(raw_pl, desc.param_schema)
                try:
                    if kind == "webhook":
                        gw_res = bus.deliver_webhook(
                            self.org_id,
                            tgt_org,
                            tgt_name,
                            op_name,
                            payload=payload,
                            idempotency_key=idem,
                            correlation_id=corr,
                        )
                    elif kind == "a2a":
                        gw_res = bus.dispatch_a2a(
                            self.org_id,
                            tgt_org,
                            tgt_name,
                            op_name,
                            payload=payload,
                            correlation_id=corr,
                        )
                    else:
                        gw_res = bus.invoke_service(
                            self.org_id,
                            tgt_org,
                            tgt_name,
                            op_name,
                            payload=payload,
                            idempotency_key=idem,
                            correlation_id=corr,
                        )
                    log_rec = {
                        "step": step_idx,
                        "org_id": self.org_id,
                        "model_family": self.model_family,
                        "thought": thought,
                        "call": f"{tgt_org}.{tgt_name}.{op_name}",
                        "outcome": "OK",
                        "result": json_safe(gw_res.result if gw_res is not None else None),
                    }
                    self.last_action_logs.append(log_rec)
                    step_history.append(log_rec)
                except (InvariantError, NotFoundError, PermissionDeniedError, GovernanceViolationError, ValueError) as exc:
                    layer = attribute_error_to_layer(exc)
                    code = str(getattr(exc, "code", type(exc).__name__))
                    self.last_clerical_errors.append(
                        {
                            "org_id": self.org_id,
                            "layer": layer,
                            "code": code,
                            "message": str(exc),
                            "correlation_id": corr,
                        }
                    )
                    log_rec = {
                        "step": step_idx,
                        "org_id": self.org_id,
                        "model_family": self.model_family,
                        "thought": thought,
                        "call": f"{tgt_org}.{tgt_name}.{op_name}",
                        "outcome": "BLOCKED",
                        "code": code,
                        "message": str(exc),
                    }
                    self.last_action_logs.append(log_rec)
                    step_history.append(log_rec)

            if parsed.get("done") is True:
                break

        return list(self.last_action_logs)


class DualSpeedEpochResult(BaseModel):
    """Combined Stage-1 (0-token fast) and Stage-2 (selfish-agent slow) virtual society epoch result."""

    model_config = ConfigDict(frozen=True)

    epoch_index: int
    fast_gradient_passed: bool
    fast_report: FederationGradientReport
    slow_report: FederationGradientReport | None = None
    verdict: Literal["CORROBORATED", "FALSIFIED"]
    shocks_applied: tuple[str, ...] = ()
    llm_action_logs: tuple[dict[str, Any], ...] = ()
    model_families_used: tuple[str, ...] = ()
    heterogeneous_models: bool = False


class BilevelEvolutionResult(BaseModel):
    """Outcome of a bounded multi-round coordinate-descent mechanism-design ratchet loop."""

    model_config = ConfigDict(frozen=True)

    converged: bool
    rounds_run: int
    final_verdict: Literal["CORROBORATED", "FALSIFIED"]
    final_params: dict[str, Any]
    epochs: tuple[DualSpeedEpochResult, ...] = ()
    ratchets_accumulated: tuple[RatchetScenario, ...] = ()
    ratchet_replay_passed: bool = True


class VirtualSocietyRunner:
    """Dual-speed virtual society runner enforcing fast-gate short-circuiting and double ratchets."""

    def __init__(self, *, weights: LossWeights | None = None) -> None:
        self.weights = weights or LossWeights()

    def run_dual_speed_epoch(
        self,
        *,
        epoch_index: int,
        bus: InProcessFederationBus,
        initial_snapshots: Sequence[NodePhysicsSnapshot],
        economic_baselines: Sequence[EconomicBaseline],
        fast_stage_fn: Callable[[InProcessFederationBus], tuple[int, int, SecurityProbeResult | None]],
        selfish_firms: Sequence[SelfishFirmPolicy] = (),
        epoch_context: Mapping[str, Any] = (),
        shocks: Sequence[ExogenousShock] = (),
        exogenous_flows: Sequence[ExogenousCashFlow] = (),
        require_epoch_closure: bool = False,
        block_slow_on_fast_fail: bool = True,
        advance_clock_days: float = 0.0,
        ratchet_replays: Sequence[Callable[[InProcessFederationBus, Mapping[str, Any]], None]] = (),
        optimizer_model_family: str | None = None,
    ) -> DualSpeedEpochResult:
        """Execute Stage-1 Fast Gradient (0-token) followed by Stage-2 Slow Selfish-Firm Self-Play."""
        evaluator = FederationGradientEvaluator(bus, weights=self.weights)

        # Stage 1: Fast Symbolic / Chaos / Zero-Trust Gradient (0 Token!)
        fast_attempted, fast_completed, sec_res = fast_stage_fn(bus)
        fast_report = evaluator.evaluate(
            initial_snapshots=initial_snapshots,
            exogenous_flows=exogenous_flows,
            economic_baselines=economic_baselines,
            liveness_attempted=fast_attempted,
            liveness_completed=fast_completed,
            require_epoch_closure=require_epoch_closure,
            security_probe_result=sec_res,
        )
        fast_ok = fast_report.verdict == "CORROBORATED"
        if not fast_ok and block_slow_on_fast_fail:
            return DualSpeedEpochResult(
                epoch_index=epoch_index,
                fast_gradient_passed=False,
                fast_report=fast_report,
                slow_report=None,
                verdict="FALSIFIED",
            )

        # Stage 2: Exogenous Shocks + Heterogeneous Selfish-Firm Self-Play + Ratchet Replays
        ctx_mut = dict(epoch_context)
        shocks_applied: list[str] = []
        for shock in shocks:
            shock_out = shock.apply_fn(bus, ctx_mut)
            if isinstance(shock_out, Mapping):
                ctx_mut.update(shock_out)
            shocks_applied.append(shock.shock_id)

        all_logs: list[dict[str, Any]] = []
        all_clerical: list[dict[str, Any]] = []
        families: list[str] = []
        if optimizer_model_family:
            families.append(optimizer_model_family)

        for firm in selfish_firms:
            fam = str(getattr(firm, "model_family", "deterministic"))
            families.append(fam)
            logs = firm.act(bus, ctx_mut)
            all_logs.extend(logs or [])
            cler = getattr(firm, "last_clerical_errors", None)
            if isinstance(cler, list):
                all_clerical.extend(cler)

        # Replay any accumulated frozen ratchets from prior rounds
        for replay_fn in ratchet_replays:
            replay_fn(bus, ctx_mut)

        if advance_clock_days > 0:
            bus.advance_all_clocks(days=advance_clock_days)

        slow_report = evaluator.evaluate(
            initial_snapshots=initial_snapshots,
            exogenous_flows=exogenous_flows,
            economic_baselines=economic_baselines,
            liveness_attempted=fast_attempted,
            liveness_completed=fast_completed,
            require_epoch_closure=require_epoch_closure,
            security_probe_result=sec_res,
            agent_clerical_errors=all_clerical,
        )
        unique_families = tuple(dict.fromkeys(f for f in families if f))
        return DualSpeedEpochResult(
            epoch_index=epoch_index,
            fast_gradient_passed=fast_ok,
            fast_report=fast_report,
            slow_report=slow_report,
            verdict=slow_report.verdict,
            shocks_applied=tuple(shocks_applied),
            llm_action_logs=tuple(all_logs),
            model_families_used=unique_families,
            heterogeneous_models=len(unique_families) >= 2,
        )

    def run_bilevel_ratchet_loop(
        self,
        *,
        initial_params: Mapping[str, Any],
        build_epoch: Callable[
            [int, Mapping[str, Any]],
            tuple[
                InProcessFederationBus,
                Sequence[NodePhysicsSnapshot],
                Sequence[EconomicBaseline],
                Callable[[InProcessFederationBus], tuple[int, int, SecurityProbeResult | None]],
                Sequence[SelfishFirmPolicy],
                Mapping[str, Any],
            ],
        ],
        mechanism_updater: Callable[[int, FederationGradientReport, dict[str, Any]], dict[str, Any]],
        max_rounds: int = 3,
        shocks: Sequence[ExogenousShock] = (),
        require_epoch_closure: bool = False,
        advance_clock_days: float = 0.0,
        optimizer_model_family: str | None = None,
    ) -> BilevelEvolutionResult:
        """Run a bounded coordinate-descent outer mechanism-design loop with monotone ratchets."""
        params = dict(initial_params)
        epochs: list[DualSpeedEpochResult] = []
        ratchets: list[RatchetScenario] = []
        seen_ratchet_codes: set[tuple[str, str]] = set()
        converged = False
        final_verdict: Literal["CORROBORATED", "FALSIFIED"] = "FALSIFIED"

        for rnd in range(1, max(1, int(max_rounds)) + 1):
            bus, init_snaps, baselines, fast_fn, selfish_firms, ctx = build_epoch(rnd, params)
            ep_res = self.run_dual_speed_epoch(
                epoch_index=rnd,
                bus=bus,
                initial_snapshots=init_snaps,
                economic_baselines=baselines,
                fast_stage_fn=fast_fn,
                selfish_firms=selfish_firms,
                epoch_context=ctx,
                shocks=shocks,
                require_epoch_closure=require_epoch_closure,
                advance_clock_days=advance_clock_days,
                optimizer_model_family=optimizer_model_family,
            )
            epochs.append(ep_res)
            active_report = ep_res.slow_report or ep_res.fast_report
            for r in active_report.ratchet_scenarios:
                key = (r.law, r.code)
                if key not in seen_ratchet_codes:
                    seen_ratchet_codes.add(key)
                    ratchets.append(r)

            final_verdict = ep_res.verdict
            if ep_res.verdict == "CORROBORATED":
                converged = True
                break
            if rnd < max_rounds:
                params = dict(mechanism_updater(rnd, active_report, dict(params)))

        # Monotone ratchet check: if converged, final report must have ZERO prior ratchet codes re-triggered
        ratchet_ok = True
        if epochs and ratchets:
            last_rep = epochs[-1].slow_report or epochs[-1].fast_report
            last_codes = {(s.law, s.code) for s in last_rep.signals if s.severity in ("P0", "P1")}
            if any((r.law, r.code) in last_codes for r in ratchets):
                ratchet_ok = False

        return BilevelEvolutionResult(
            converged=converged and ratchet_ok,
            rounds_run=len(epochs),
            final_verdict=final_verdict,
            final_params=params,
            epochs=tuple(epochs),
            ratchets_accumulated=tuple(ratchets),
            ratchet_replay_passed=ratchet_ok,
        )


__all__ = [
    "LLMCaller",
    "make_openai_compatible_caller",
    "PublicCallDescriptor",
    "FirmObjectiveSpec",
    "ExogenousShock",
    "LLMSelfishFirmPolicy",
    "DualSpeedEpochResult",
    "BilevelEvolutionResult",
    "VirtualSocietyRunner",
]
