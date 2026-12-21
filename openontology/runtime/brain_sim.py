"""Pure-PIM Brain Simulation Engine (OpenAI Agents SDK for internal Roles + Enumerated External Matrices).

Designed for the Builder (M1 · PIM) stage — thought experiments on the Brain *before* AI-FDE wires
real production adapters:
* Every internal/counter ``Role`` runs on a real ``OpenAIAgentsRoleRunner`` (physically locked to its
  OSDK ``oo_query_objects`` + authorized ``@action`` / ``Service.@op`` + readonly services — ZERO files,
  ZERO shell).
* Every external ``ServiceInterface`` and ``AgentInterface`` is driven by an explicit, reproducible
  enumerated scenario matrix (``ok / error / timeout`` for services; ``accept / reject / timeout``
  for external agents), systematically stress-testing internal ``Role`` ``@sop`` clarity, permission
  completeness, ``@invariant`` guards, and timeout recovery.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import sqlite3
import tempfile
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, Field

from ..dsl import Actor, Ontology, WorkItem
from ..errors import OpenOntologyError
from .adapters import AgentAdapter, AgentRequest, AgentResult, ServiceAdapter
from .engine import OntologyRuntime
from .openai_agents import OpenAIAgentsRoleRunner


class SeedStep(BaseModel):
    """Optional deterministic setup step run before Role Agents wake up."""

    actor_id: str = "sim:seed"
    role: str = "admin"
    rls_tags: dict[str, str] = Field(default_factory=dict)
    unmasked: bool = False
    action: str
    params: dict[str, Any] = Field(default_factory=dict)


class ExternalServiceOutcome(BaseModel):
    """Enumerated outcome branch for an external ``ServiceInterface`` operation."""

    service: str
    operation: str = Field(default="*", description="Operation name, or '*' to match any operation on this service")
    mode: Literal["ok", "error", "timeout"] = "ok"
    result: Any = None
    error_code: str = "EXTERNAL_SERVICE_ERROR"
    error_message: str = ""


class ExternalAgentOutcome(BaseModel):
    """Enumerated outcome branch for an external ``AgentInterface`` skill/WorkItem."""

    agent: str
    skill: str = Field(default="*", description="Skill/operation name, or '*' to match any skill on this agent")
    mode: Literal["accept", "ack", "reject", "timeout"] = Field(
        default="accept",
        description=(
            "'accept': auto-complete WorkItem; 'ack': acknowledge & report progress WITHOUT completing WorkItem "
            "(lets internal Role actions drive WorkItem completion); 'reject': reject WorkItem; 'timeout': no reply."
        ),
    )
    message: str = "已完成"
    payload: dict[str, Any] = Field(default_factory=dict)
    callback_actions: list[SeedStep] = Field(
        default_factory=list,
        description="Optional governed callback actions invoked by this external actor (for legacy organ models)",
    )


class BrainScenario(BaseModel):
    """One enumerated simulation branch combining a business event + external outcome assignments."""

    name: str
    entry_role: str | None = Field(
        default=None,
        description="Entry Role to wake up (defaults to the first declared Role when omitted)",
    )
    prompt: str = Field(description="Opening natural-language business event delivered to entry_role")
    rls_tags: dict[str, str] = Field(default_factory=dict)
    seed_steps: list[SeedStep] = Field(default_factory=list)
    service_outcomes: list[ExternalServiceOutcome] = Field(default_factory=list)
    agent_outcomes: list[ExternalAgentOutcome] = Field(default_factory=list)
    advance_clock_seconds: int = Field(
        default=0,
        ge=0,
        description="Optional seconds to advance Clock after initial dispatch to simulate SLA/timeout handling",
    )
    snapshot_db_path: str | None = Field(
        default=None,
        description="Optional live SQLite brain.sqlite3 path to copy via online sqlite3.backup() for runtime What-If simulation",
    )
    max_rounds: int = Field(default=6, ge=1, le=20)
    max_turns_per_role: int = Field(default=8, ge=1, le=20)


class BrainScenarioReport(BaseModel):
    """Structured diagnostic report for a single Brain Simulation branch."""

    scenario: str
    ok: bool
    error: str | None = None
    snapshot_source: str | None = None
    rounds: list[dict[str, Any]] = Field(default_factory=list)
    external_calls: list[dict[str, Any]] = Field(default_factory=list)
    work_items: list[dict[str, Any]] = Field(default_factory=list)
    entity_snapshots: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    ledger: list[dict[str, Any]] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)


def _read_dotenv_values(path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if not path.is_file():
        return vals
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v:
                vals[k] = v
    except OSError:
        return {}
    return vals


def resolve_simulation_model(
    *,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model_obj: Any | None = None,
) -> Any:
    """Resolve an ``agents.Model`` from explicit args, environment variables, or ``~/.dsh/.env``.

    Never logs or returns secret keys.
    """
    if model_obj is not None:
        return model_obj

    env: dict[str, str] = {}
    # Lowest-to-highest dotenv fallback, overridden by process environment
    for dotenv_path in (
        Path.home() / ".dsh" / ".env",
        Path.home() / ".openontology" / ".env",
        Path.home() / ".gemini" / "config" / "plugins" / "openontology" / ".env",
    ):
        env.update(_read_dotenv_values(dotenv_path))
    env.update({k: v for k, v in os.environ.items() if v})

    # Security: never forward ambient env API keys to an arbitrary caller-supplied base_url
    if base_url and not api_key:
        trusted_bases = {
            b.rstrip("/")
            for b in (
                env.get("OO_SIM_BASE_URL"),
                env.get("DEEPSEEK_BASE_URL"),
                env.get("OPENAI_BASE_URL"),
                "https://api.deepseek.com/v1",
                "https://api.openai.com/v1",
            )
            if b
        }
        if base_url.rstrip("/") not in trusted_bases:
            raise ValueError(
                "Refusing to attach ambient environment API key to untrusted custom base_url; "
                "pass api_key explicitly or configure OO_SIM_BASE_URL in the environment."
            )

    eff_key = (
        api_key
        or env.get("OO_SIM_API_KEY")
        or env.get("DEEPSEEK_API_KEY")
        or env.get("OPENAI_API_KEY")
    )
    if not eff_key:
        raise ValueError(
            "No LLM API key found for brain simulation. Set OO_SIM_API_KEY, DEEPSEEK_API_KEY, "
            "or OPENAI_API_KEY (or pass api_key / model_obj explicitly)."
        )

    using_deepseek = (
        api_key is None
        and not env.get("OO_SIM_API_KEY")
        and bool(env.get("DEEPSEEK_API_KEY"))
    )
    eff_base = (
        base_url
        or env.get("OO_SIM_BASE_URL")
        or (env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1" if using_deepseek else env.get("OPENAI_BASE_URL"))
    )
    eff_model = (
        model
        or env.get("OO_SIM_MODEL")
        or (env.get("DEEPSEEK_MODEL") or "deepseek-chat" if using_deepseek else env.get("OPENAI_MODEL") or "gpt-4o-mini")
    )

    from agents import OpenAIChatCompletionsModel
    from openai import AsyncOpenAI

    client_kw: dict[str, Any] = {"api_key": eff_key}
    if eff_base:
        client_kw["base_url"] = eff_base
    return OpenAIChatCompletionsModel(model=eff_model, openai_client=AsyncOpenAI(**client_kw))


def _match_service_outcome(
    outcomes: Sequence[ExternalServiceOutcome],
    service: str,
    operation: str,
) -> ExternalServiceOutcome:
    exact = next((o for o in outcomes if o.service == service and o.operation == operation), None)
    if exact is not None:
        return exact
    wild = next((o for o in outcomes if o.service == service and o.operation == "*"), None)
    if wild is not None:
        return wild
    return ExternalServiceOutcome(service=service, operation=operation, mode="ok", result={"ok": True, "simulated": True})


def _match_agent_outcome(
    outcomes: Sequence[ExternalAgentOutcome],
    agent: str,
    skill: str,
) -> ExternalAgentOutcome:
    exact = next((o for o in outcomes if o.agent == agent and o.skill == skill), None)
    if exact is not None:
        return exact
    wild = next((o for o in outcomes if o.agent == agent and o.skill == "*"), None)
    if wild is not None:
        return wild
    return ExternalAgentOutcome(agent=agent, skill=skill, mode="accept", message="模拟外部协作者已接受并完成")


def _to_plain_dict(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return dict(obj)


def _copy_sqlite_snapshot(src_path: Path, dst_path: Path) -> None:
    """Copy a live SQLite database cleanly via SQLite online backup API (zero mutation to src)."""
    if not src_path.is_file():
        raise FileNotFoundError(f"Snapshot source SQLite DB not found: {src_path}")
    src_conn = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(dst_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def _is_transient_llm_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    name = type(exc).__name__
    return name in {
        "APIConnectionError",
        "APITimeoutError",
        "RateLimitError",
        "InternalServerError",
        "ServiceUnavailableError",
        "ReadTimeout",
        "ConnectTimeout",
    }


def _classify_step_failure(step: Mapping[str, Any]) -> str:
    """Distinguish real governance/rule rejections from query-argument mistakes."""
    tool = str(step.get("tool") or "")
    res = step.get("result") or {}
    err_code = str(res.get("error") or "").upper() if isinstance(res, Mapping) else ""
    if tool == "oo_query_objects":
        if any(k in err_code for k in ("MASKED", "SIDE_CHANNEL", "PERMISSION", "GOVERNANCE", "RLS", "FORBIDDEN")):
            return "governance"
        return "query_error"
    return "governance"


class BrainSimulator:
    """In-memory or Live-Snapshot Neuro-Symbolic Simulator (OpenAI Agents SDK Roles + Enumerated External World)."""

    def __init__(
        self,
        ontology: Ontology,
        *,
        model: Any,
        snapshot_db_path: str | Path | None = None,
        max_retries: int = 2,
    ) -> None:
        self.ontology = ontology
        self.model = model
        self.snapshot_db_path = str(Path(snapshot_db_path).resolve()) if snapshot_db_path else None
        self.max_retries = max(0, int(max_retries))

    async def _call_with_retry(self, factory: Any) -> Any:
        attempt = 0
        while True:
            try:
                return await factory()
            except Exception as exc:
                if attempt >= self.max_retries or not _is_transient_llm_error(exc):
                    raise
                attempt += 1
                await asyncio.sleep(0.5 * attempt)

    async def run_scenario_async(self, scenario: BrainScenario) -> BrainScenarioReport:
        if not self.ontology.roles:
            return BrainScenarioReport(
                scenario=scenario.name,
                ok=False,
                error="Ontology declares zero internal Roles; BrainSimulator requires at least one Role.",
            )
        entry_role = scenario.entry_role or next(iter(self.ontology.roles.keys()))
        if entry_role not in self.ontology.roles:
            return BrainScenarioReport(
                scenario=scenario.name,
                ok=False,
                error=f"Unknown entry_role {entry_role!r}; declared roles: {sorted(self.ontology.roles.keys())}",
            )

        eff_snap = scenario.snapshot_db_path or self.snapshot_db_path
        tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        db_url = "sqlite:///:memory:"
        snap_source: str | None = None
        if eff_snap:
            src_p = Path(eff_snap).expanduser().resolve()
            tmp_dir = tempfile.TemporaryDirectory(prefix="oo_whatif_")
            copy_p = Path(tmp_dir.name) / "brain_whatif.sqlite3"
            _copy_sqlite_snapshot(src_p, copy_p)
            db_url = f"sqlite:///{copy_p}"
            snap_source = str(src_p)

        runtime = OntologyRuntime(self.ontology, db_url=db_url, auto_dispatch=False)
        rounds_log: list[dict[str, Any]] = []
        external_calls: list[dict[str, Any]] = []
        round_no = 0

        try:
            # 1. Optional deterministic seed steps
            for idx, st in enumerate(scenario.seed_steps):
                actor = Actor(
                    actor_id=st.actor_id,
                    role=st.role,
                    rls_tags=dict(st.rls_tags),
                    unmasked=st.unmasked,
                )
                runtime.osdk(actor).actions.invoke(st.action, **st.params)

            # 2. Bind enumerated ServiceInterfaces
            for sname, sspec in self.ontology.service_interfaces.items():
                impl: dict[str, Any] = {}
                for oname in sspec.operations:

                    def _make_svc_stub(svc_name: str, op_name: str):
                        def _fn(**kwargs: Any) -> Any:
                            out = _match_service_outcome(scenario.service_outcomes, svc_name, op_name)
                            rec = {
                                "kind": "service_interface",
                                "target": svc_name,
                                "operation": op_name,
                                "arguments": dict(kwargs),
                                "mode": out.mode,
                                "result": out.result if out.mode == "ok" else None,
                                "error": out.error_code if out.mode != "ok" else None,
                            }
                            external_calls.append(rec)
                            if out.mode == "error":
                                raise OpenOntologyError(
                                    out.error_message or f"Simulated external error on {svc_name}.{op_name}",
                                    code=out.error_code,
                                )
                            if out.mode == "timeout":
                                raise OpenOntologyError(
                                    out.error_message or f"Simulated timeout on {svc_name}.{op_name}",
                                    code="EXTERNAL_SERVICE_TIMEOUT",
                                )
                            return out.result if out.result is not None else {"ok": True, "simulated": True}

                        return _fn

                    impl[oname] = _make_svc_stub(sname, oname)
                runtime.bind(sname, ServiceAdapter(impl))

            # 3. Bind enumerated AgentInterfaces via unified AgentAdapter
            for aname in self.ontology.agent_interfaces:
                def _make_agent_handler(agent_name: str):
                    def _handle(req: AgentRequest) -> AgentResult:
                        out = _match_agent_outcome(scenario.agent_outcomes, agent_name, req.skill)
                        external_calls.append(
                            {
                                "kind": "agent_interface",
                                "target": agent_name,
                                "skill": req.skill,
                                "request_id": req.request_id,
                                "mode": out.mode,
                                "message": out.message,
                                "payload": dict(out.payload),
                            }
                        )
                        return AgentResult(ok=(out.mode == "accept"), message=out.message, payload=dict(out.payload))

                    return _handle

                # If ANY matching outcome for this agent is timeout, we handle dispatch explicitly in the loop below
                runtime.bind(aname, AgentAdapter(handler=_make_agent_handler(aname)))

            # 4. Bind every internal Role to a real OpenAIAgentsRoleRunner
            runners: dict[str, OpenAIAgentsRoleRunner] = {}
            for rname in self.ontology.roles:
                runner = OpenAIAgentsRoleRunner(
                    model=self.model,
                    default_rls_tags=dict(scenario.rls_tags),
                    max_turns=scenario.max_turns_per_role,
                )
                runners[rname] = runner
                runtime.bind(rname, runner)

            # 5. Queued multi-round event loop (zero nested asyncio.run)
            admin_sdk = runtime.osdk(Actor(actor_id="__brain_sim__", role="admin", unmasked=True))
            # Event tuple: ("role_prompt", role_name, prompt, trigger_desc) | ("role_work_item", role_name, wi_dict)
            queue: list[tuple[Any, ...]] = [("role_prompt", entry_role, scenario.prompt, "initial_prompt")]
            processed_wi_ids: set[str] = set()
            clock_advanced = False

            while queue and round_no < scenario.max_rounds:
                ev = queue.pop(0)
                ev_kind = ev[0]
                round_no += 1

                if ev_kind == "role_prompt":
                    _, rname, rprompt, trig = ev
                    trace = await self._call_with_retry(
                        lambda: runners[rname].run_async(
                            runtime,
                            rname,
                            rprompt,
                            actor_id=f"sim_agent:{rname}",
                            rls_tags=dict(scenario.rls_tags),
                        )
                    )
                    rounds_log.append(
                        {
                            "round": round_no,
                            "participant": rname,
                            "kind": "role_agent",
                            "trigger": trig,
                            "steps": [
                                {
                                    "tool": s.tool_name,
                                    "arguments": dict(s.arguments),
                                    "ok": s.ok,
                                    "result": s.result,
                                }
                                for s in trace.steps
                            ],
                            "final_text": trace.final_text,
                        }
                    )
                elif ev_kind == "role_work_item":
                    _, rname, wi_dict = ev
                    trace = await self._call_with_retry(
                        lambda: runners[rname].handle_work_item_async(runtime, wi_dict)
                    )
                    rounds_log.append(
                        {
                            "round": round_no,
                            "participant": rname,
                            "kind": "role_agent",
                            "trigger": f"work_item:{wi_dict.get('item_id')}",
                            "steps": [
                                {
                                    "tool": s.tool_name,
                                    "arguments": dict(s.arguments),
                                    "ok": s.ok,
                                    "result": s.result,
                                }
                                for s in trace.steps
                            ],
                            "final_text": trace.final_text,
                        }
                    )

                # Scan newly created OPEN WorkItems produced by this round
                open_wis = admin_sdk.work_items.open()
                for wi in open_wis:
                    iid = str(wi["item_id"])
                    if iid in processed_wi_ids:
                        continue
                    processed_wi_ids.add(iid)
                    target = str(wi.get("to_target") or "")
                    from_role = str(wi.get("from_role") or "")
                    op_name = str(wi.get("operation") or "")

                    if target in self.ontology.roles:
                        queue.append(("role_work_item", target, _to_plain_dict(wi)))
                    elif target in self.ontology.agent_interfaces:
                        out = _match_agent_outcome(scenario.agent_outcomes, target, op_name)
                        if out.mode == "timeout":
                            external_calls.append(
                                {
                                    "kind": "agent_interface",
                                    "target": target,
                                    "skill": op_name,
                                    "request_id": iid,
                                    "mode": "timeout",
                                    "message": out.message or "模拟外部协作者超时未响应",
                                    "payload": {},
                                }
                            )
                            rounds_log.append(
                                {
                                    "round": round_no,
                                    "participant": target,
                                    "kind": "external_agent",
                                    "trigger": f"work_item:{iid}",
                                    "steps": [],
                                    "final_text": f"[TIMEOUT] {out.message or '外部协作者超时未响应'}",
                                }
                            )
                            continue

                        # Execute optional legacy organ callback actions before resolving WorkItem
                        cb_records: list[dict[str, Any]] = []
                        for cb in out.callback_actions:
                            cb_actor = Actor(
                                actor_id=cb.actor_id or f"ext:{target}",
                                role=cb.role if cb.role != "admin" else target,
                                rls_tags=dict(cb.rls_tags or scenario.rls_tags),
                                unmasked=cb.unmasked,
                            )
                            try:
                                cb_res = runtime.osdk(cb_actor).actions.invoke(cb.action, **cb.params)
                                cb_records.append(
                                    {
                                        "tool": cb.action,
                                        "arguments": dict(cb.params),
                                        "ok": True,
                                        "result": cb_res.model_dump(mode="json"),
                                    }
                                )
                            except Exception as exc:
                                cb_records.append(
                                    {
                                        "tool": cb.action,
                                        "arguments": dict(cb.params),
                                        "ok": False,
                                        "result": {"error": getattr(exc, "code", type(exc).__name__), "message": str(exc)},
                                    }
                                )

                        # Check if callback already completed/rejected the WorkItem;
                        # in mode='ack', report external progress WITHOUT auto-completing the WorkItem
                        # so internal Role actions (e.g. start_repair -> resolve) drive WorkItem completion.
                        latest_wi = admin_sdk.work_items.get(iid)
                        if out.mode == "ack":
                            external_calls.append(
                                {
                                    "kind": "agent_interface",
                                    "target": target,
                                    "skill": op_name,
                                    "request_id": iid,
                                    "mode": "ack",
                                    "message": out.message,
                                    "payload": dict(out.payload),
                                }
                            )
                        elif latest_wi is not None and latest_wi["status"] == "OPEN":
                            adapter = runtime.get_binding(target)
                            if adapter is not None:
                                adapter.handle_work_item(runtime, _to_plain_dict(latest_wi))
                        else:
                            external_calls.append(
                                {
                                    "kind": "agent_interface",
                                    "target": target,
                                    "skill": op_name,
                                    "request_id": iid,
                                    "mode": out.mode,
                                    "message": out.message,
                                    "payload": dict(out.payload),
                                }
                            )

                        final_wi = admin_sdk.work_items.get(iid)
                        wi_st = str(final_wi["status"]) if final_wi is not None else out.mode.upper()
                        rounds_log.append(
                            {
                                "round": round_no,
                                "participant": target,
                                "kind": "external_agent",
                                "trigger": f"work_item:{iid}",
                                "steps": cb_records,
                                "final_text": f"[{out.mode.upper()}] {out.message}",
                            }
                        )
                        if from_role in self.ontology.roles:
                            followup = (
                                f"外部协作者 {target} 已回复你发起的派单 {iid}（技能：{op_name}）：\n"
                                f"- 结果模式：{out.mode}\n"
                                f"- 当前派单状态：{wi_st}\n"
                                f"- 说明：{out.message}\n"
                                f"- 返回载荷：{json.dumps(out.payload, ensure_ascii=False)}\n"
                                "请用 oo_query_objects 核对当前业务对象状态，并按你的 @sop 决定是否需要执行后续收尾动作（如关单、撤回或补偿）；若已无需再操作请直接总结。"
                            )
                            queue.append(("role_prompt", from_role, followup, f"external_reply:{target}:{iid}"))
                    elif target in self.ontology.service_interfaces:
                        adapter = runtime.get_binding(target)
                        svc_err: str | None = None
                        if adapter is not None:
                            try:
                                adapter.handle_work_item(runtime, _to_plain_dict(wi))
                            except Exception as exc:
                                svc_err = f"{getattr(exc, 'code', type(exc).__name__)}: {exc}"
                        rounds_log.append(
                            {
                                "round": round_no,
                                "participant": target,
                                "kind": "external_service",
                                "trigger": f"work_item:{iid}",
                                "steps": [],
                                "final_text": f"[ERROR] {svc_err}" if svc_err else "[OK] 外部服务调用完成",
                            }
                        )
                        if svc_err and from_role in self.ontology.roles:
                            followup = (
                                f"外部服务 {target}.{op_name}（派单 {iid}）执行失败：{svc_err}。\n"
                                "请按你的 @sop 检查当前状态并采取合规的补偿/取消或人工升级措施。"
                            )
                            queue.append(("role_prompt", from_role, followup, f"external_service_error:{target}:{iid}"))

                # Optional Clock advancement once initial queue drains
                if not queue and scenario.advance_clock_seconds > 0 and not clock_advanced:
                    clock_advanced = True
                    fired = runtime.clock.advance(timedelta(seconds=scenario.advance_clock_seconds))
                    still_open = admin_sdk.work_items.open()
                    rounds_log.append(
                        {
                            "round": round_no,
                            "participant": "Clock",
                            "kind": "clock",
                            "trigger": f"advance:{scenario.advance_clock_seconds}s",
                            "steps": [],
                            "final_text": f"时钟推进 {scenario.advance_clock_seconds} 秒，触发定时任务 {len(fired)} 个，仍未响应派单 {len(still_open)} 条。",
                        }
                    )
                    for wi in still_open:
                        fr = str(wi.get("from_role") or "")
                        if fr in self.ontology.roles:
                            timeout_prompt = (
                                f"时钟已推进 {scenario.advance_clock_seconds} 秒，发往 {wi.get('to_target')} 的派单 "
                                f"{wi.get('item_id')}（{wi.get('summary')}）仍处于 OPEN 超时未响应状态。\n"
                                "请核对业务对象状态，并按你的 @sop 决定是否取消、重派或升级处理。"
                            )
                            queue.append(("role_prompt", fr, timeout_prompt, f"timeout:{wi.get('item_id')}"))

            # 6. Collect final snapshots, WorkItems, ledger & diagnostics
            entity_snapshots: dict[str, list[dict[str, Any]]] = {}
            for ename in sorted(self.ontology.entities.keys()):
                if ename == "WorkItem":
                    continue
                ecls = self.ontology.entities[ename]
                entity_snapshots[ename] = [_to_plain_dict(r) for r in admin_sdk.objects(ecls).limit(100).all()]

            all_wis = [_to_plain_dict(w) for w in admin_sdk.objects(WorkItem).limit(100).all()]
            ledger = runtime.ledger(limit=200)

            role_steps = [
                st
                for r in rounds_log
                if r["kind"] == "role_agent"
                for st in r["steps"]
            ]
            total_calls = len(role_steps)
            governance_rejections = 0
            query_errors = 0
            for st in role_steps:
                if not st["ok"]:
                    if _classify_step_failure(st) == "query_error":
                        query_errors += 1
                    else:
                        governance_rejections += 1
            rejected_calls = governance_rejections + query_errors
            self_corrected = False
            saw_reject = False
            for st in role_steps:
                if not st["ok"]:
                    saw_reject = True
                elif saw_reject and st["ok"]:
                    self_corrected = True
                    break

            open_remaining = [w for w in all_wis if w.get("status") == "OPEN"]
            notes: list[str] = []
            if open_remaining:
                targets = sorted({str(w.get("to_target") or "") for w in open_remaining})
                notes.append(f"仿真结束时仍有 {len(open_remaining)} 条未闭环 OPEN WorkItem（目标：{targets}）")
            if governance_rejections > 0 and self_corrected:
                notes.append(f"Role Agent 触发规则/权限拦截 {governance_rejections} 次，随后成功自我修正")
            elif governance_rejections > 0:
                notes.append(f"Role Agent 触发规则/权限拦截 {governance_rejections} 次且未能恢复，建议检查 @sop 或权限配置")
            if query_errors > 0:
                notes.append(f"Role Agent 出现 {query_errors} 次查询参数错误（非业务规则拦截）")

            return BrainScenarioReport(
                scenario=scenario.name,
                ok=True,
                snapshot_source=snap_source,
                rounds=rounds_log,
                external_calls=external_calls,
                work_items=all_wis,
                entity_snapshots=entity_snapshots,
                ledger=ledger,
                diagnostics={
                    "total_rounds": len(rounds_log),
                    "total_role_tool_calls": total_calls,
                    "governance_rejections": governance_rejections,
                    "query_errors": query_errors,
                    "rejected_tool_calls": rejected_calls,
                    "self_corrected": self_corrected,
                    "open_work_items_remaining": len(open_remaining),
                    "notes": notes,
                },
            )
        except Exception as exc:
            return BrainScenarioReport(
                scenario=scenario.name,
                ok=False,
                snapshot_source=snap_source,
                error=f"{type(exc).__name__}: {exc}",
                rounds=rounds_log,
                external_calls=external_calls,
            )
        finally:
            runtime.close()
            if tmp_dir is not None:
                tmp_dir.cleanup()

    def run_scenario(self, scenario: BrainScenario) -> BrainScenarioReport:
        coro = self.run_scenario_async(scenario)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    async def run_matrix_async(
        self,
        scenarios: Sequence[BrainScenario],
        *,
        max_concurrency: int = 1,
    ) -> dict[str, Any]:
        """Run an enumerated matrix of scenarios (concurrently when ``max_concurrency > 1``)."""
        if max_concurrency <= 1 or len(scenarios) <= 1:
            reports = [await self.run_scenario_async(sc) for sc in scenarios]
        else:
            sem = asyncio.Semaphore(max_concurrency)

            async def _bounded(sc: BrainScenario) -> BrainScenarioReport:
                async with sem:
                    return await self.run_scenario_async(sc)

            reports = list(await asyncio.gather(*(_bounded(sc) for sc in scenarios)))

        return {
            "ontology": self.ontology.name,
            "total": len(reports),
            "passed": sum(1 for r in reports if r.ok),
            "all_ok": all(r.ok for r in reports),
            "reports": [r.model_dump(mode="json") for r in reports],
        }

    def run_matrix(
        self,
        scenarios: Sequence[BrainScenario],
        *,
        max_concurrency: int = 1,
    ) -> dict[str, Any]:
        """Run an enumerated matrix of scenarios, each in a fresh isolated world."""
        coro = self.run_matrix_async(scenarios, max_concurrency=max_concurrency)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
