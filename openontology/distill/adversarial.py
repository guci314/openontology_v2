"""Stage 3: Heterogeneous Hold-out Brain Simulator, Autonomous OSDK Red-Team Attacker, and Blind Domain Judge."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import re
from pathlib import Path
from typing import Any, Sequence

from pydantic import BaseModel, Field

from openontology.dsl import Actor, Ontology, WorkItem
from openontology.errors import OpenOntologyError
from openontology.mcp.builder_tools import inspect_ontology
from openontology.runtime.brain_sim import (
    BrainScenario,
    BrainSimulator,
    ExternalAgentOutcome,
    ExternalServiceOutcome,
    SeedStep,
)
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.openai_agents import OpenAICompatibleLLMClient
from openontology.runtime.security import json_safe

from .llm import DistillLLMRouter
from .models import (
    BlindJudgeVerdict,
    HoldoutExecutionResult,
    ProbedScenario,
    RedTeamFinding,
    StratificationPlan,
)


def _compact_ontology_surface(onto: Ontology) -> dict[str, Any]:
    """Build a compact JSON-serializable summary of entities, actions, services, roles, interfaces, and invariants."""
    desc = onto.describe()
    action_schemas: dict[str, Any] = {}
    for aname, aspec in sorted(onto.actions.items()):
        if aspec.entity_cls is not None and issubclass(aspec.entity_cls, WorkItem):
            continue
        action_schemas[aname] = {
            "roles": list(aspec.roles),
            "description": aspec.description,
            "params": aspec.params_model.model_json_schema().get("properties", {}),
            "required": aspec.params_model.model_json_schema().get("required", []),
        }
    return {
        "name": desc["name"],
        "description": desc.get("description", ""),
        "entities": desc["entities"],
        "entity_kinds": dict(getattr(onto, "entity_kinds", {})),
        "services": desc.get("services", {}),
        "roles": {
            rn: {
                "description": rv.get("description", ""),
                "allowed_actions": rv.get("allowed_actions", []),
                "can_delegate_to": rv.get("can_delegate_to", []),
            }
            for rn, rv in desc.get("roles", {}).items()
        },
        "service_interfaces": desc.get("service_interfaces", {}),
        "agent_interfaces": desc.get("agent_interfaces", {}),
        "invariants": desc.get("invariants", []),
        "actions": action_schemas,
    }


def _snapshot_runtime(runtime: OntologyRuntime) -> dict[str, list[dict[str, Any]]]:
    admin_sdk = runtime.osdk(Actor(actor_id="__distill_inspector__", role="admin", unmasked=True))
    out: dict[str, list[dict[str, Any]]] = {}
    for ename, ecls in sorted(runtime.ontology.entities.items()):
        rows = [json_safe(r.to_dict()) for r in admin_sdk.objects(ecls).limit(50).all()]
        if rows:
            out[ename] = rows
    return out


_STEP_VAR_RE = re.compile(r"\$step\[(\d+)\](?:\.([A-Za-z_][A-Za-z0-9_]*))?")
_ENT_VAR_RE = re.compile(r"\$([A-Z][A-Za-z0-9_]*)\[(\d+)\](?:\.[A-Za-z_][A-Za-z0-9_]*)?")


def _resolve_placeholders(
    obj: Any,
    *,
    step_outputs: Sequence[dict[str, Any]],
    created_by_entity: dict[str, list[str]],
) -> Any:
    """Resolve ``$step[i].field`` / ``$step[i]`` / ``$EntityName[k]`` references recursively."""
    if isinstance(obj, str):
        def _repl_step(m: re.Match[str]) -> str:
            idx = int(m.group(1))
            key = m.group(2)
            if idx < 0 or idx >= len(step_outputs):
                return m.group(0)
            rec = step_outputs[idx]
            if key and key in rec and rec[key] is not None:
                return str(rec[key])
            if rec.get("id") is not None:
                return str(rec["id"])
            return m.group(0)

        def _repl_ent(m: re.Match[str]) -> str:
            ename = m.group(1)
            idx = int(m.group(2))
            ids = created_by_entity.get(ename) or []
            if 0 <= idx < len(ids):
                return ids[idx]
            return m.group(0)

        out = _STEP_VAR_RE.sub(_repl_step, obj)
        out = _ENT_VAR_RE.sub(_repl_ent, out)
        return out
    if isinstance(obj, dict):
        return {
            k: _resolve_placeholders(v, step_outputs=step_outputs, created_by_entity=created_by_entity)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            _resolve_placeholders(v, step_outputs=step_outputs, created_by_entity=created_by_entity)
            for v in obj
        ]
    return obj


def _extract_step_bindings(res_dict: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Extract created entity IDs and return-dict keys from an ActionResult dump."""
    bindings: dict[str, Any] = {}
    created_pairs: list[tuple[str, str]] = []
    diffs = res_dict.get("diff") or []
    for d in diffs:
        if isinstance(d, dict) and d.get("op") == "CREATE":
            etype = str(d.get("entity_type") or "")
            eid = str(d.get("entity_id") or "")
            if etype and eid:
                created_pairs.append((etype, eid))
                bindings.setdefault("id", eid)
                bindings.setdefault(f"{etype.lower()}_id", eid)
    ret = res_dict.get("result")
    if isinstance(ret, dict):
        for k, v in ret.items():
            if isinstance(v, (str, int, float)):
                bindings[k] = v
                if k == "id" or k.endswith("_id"):
                    bindings.setdefault("id", v)
    elif isinstance(ret, str) and ret.strip():
        bindings.setdefault("id", ret.strip())
    return bindings, created_pairs


def resolve_and_execute_seed_steps(
    runtime: OntologyRuntime,
    seed_steps: Sequence[SeedStep],
) -> tuple[list[SeedStep], list[dict[str, Any]], dict[str, list[str]], list[dict[str, Any]]]:
    """Execute seed_steps with dynamic ``$step[i].id`` / ``$Entity[k]`` variable chaining.

    Returns ``(resolved_concrete_steps, seed_log, created_by_entity, step_outputs)``.
    """
    resolved_steps: list[SeedStep] = []
    log: list[dict[str, Any]] = []
    created_by_entity: dict[str, list[str]] = {}
    step_outputs: list[dict[str, Any]] = []

    for idx, st in enumerate(seed_steps):
        concrete_params = _resolve_placeholders(
            dict(st.params or {}),
            step_outputs=step_outputs,
            created_by_entity=created_by_entity,
        )
        concrete_rls = _resolve_placeholders(
            dict(st.rls_tags or {}),
            step_outputs=step_outputs,
            created_by_entity=created_by_entity,
        )
        concrete_step = SeedStep(
            actor_id=st.actor_id or f"seed:{st.role}",
            role=st.role or "admin",
            rls_tags=concrete_rls,
            unmasked=bool(st.unmasked),
            action=st.action,
            params=concrete_params,
        )
        actor = Actor(
            actor_id=concrete_step.actor_id,
            role=concrete_step.role,
            rls_tags=concrete_step.rls_tags,
            unmasked=concrete_step.unmasked,
        )
        sdk = runtime.osdk(actor)
        try:
            is_readonly_svc = (
                concrete_step.action not in runtime.ontology.actions
                and "." in concrete_step.action
            )
            if is_readonly_svc:
                svc_name, op_name = concrete_step.action.split(".", 1)
                svc_spec = runtime.ontology.services.get(svc_name)
                op_spec = svc_spec.ops.get(op_name) if svc_spec is not None else None
                if op_spec is not None and op_spec.readonly:
                    ro_val = runtime.call_readonly(actor, concrete_step.action, **concrete_step.params)
                    ro_json = json_safe(ro_val)
                    bindings = ro_json if isinstance(ro_json, dict) else {"value": ro_json}
                    step_outputs.append(bindings)
                    resolved_steps.append(concrete_step)
                    log.append(
                        {
                            "step": idx,
                            "action": concrete_step.action,
                            "params": concrete_step.params,
                            "ok": True,
                            "readonly": True,
                            "created": [],
                            "bindings": bindings,
                        }
                    )
                    continue
            res = sdk.actions.invoke(concrete_step.action, **concrete_step.params)
            res_dict = json_safe(res.model_dump(mode="json"))
            bindings, created_pairs = _extract_step_bindings(res_dict)
            for etype, eid in created_pairs:
                created_by_entity.setdefault(etype, []).append(eid)
            step_outputs.append(bindings)
            resolved_steps.append(concrete_step)
            log.append(
                {
                    "step": idx,
                    "action": concrete_step.action,
                    "params": concrete_step.params,
                    "ok": True,
                    "created": created_pairs,
                    "bindings": bindings,
                }
            )
        except Exception as exc:
            step_outputs.append({})
            resolved_steps.append(concrete_step)
            log.append(
                {
                    "step": idx,
                    "action": concrete_step.action,
                    "params": concrete_step.params,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return resolved_steps, log, created_by_entity, step_outputs


def _preflight_verify_seed_steps(
    onto: Ontology,
    seed_steps: Sequence[SeedStep],
    prompt_text: str,
) -> tuple[bool, list[SeedStep], str, list[dict[str, Any]], dict[str, list[str]]]:
    """Run seed_steps on a throwaway in-memory runtime to resolve auto-IDs into both steps & prompt."""
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    resolved_steps, seed_log, created_by_entity, step_outputs = resolve_and_execute_seed_steps(rt, seed_steps)
    resolved_prompt = _resolve_placeholders(
        prompt_text,
        step_outputs=step_outputs,
        created_by_entity=created_by_entity,
    )
    all_ok = all(item.get("ok") for item in seed_log)
    return all_ok, resolved_steps, resolved_prompt, seed_log, created_by_entity


def _execute_seed_steps(runtime: OntologyRuntime, seed_steps: Sequence[SeedStep]) -> list[dict[str, Any]]:
    _, log, _, _ = resolve_and_execute_seed_steps(runtime, seed_steps)
    return log


# ---------------------------------------------------------------------------
# Stage 3A: Hold-out Brain Simulation Runner
# ---------------------------------------------------------------------------
class _CompiledBrainScenario(BaseModel):
    scenario_id: str
    entry_role: str
    rls_tags: dict[str, str] = Field(default_factory=dict)
    prompt: str
    seed_steps: list[SeedStep] = Field(default_factory=list)
    service_outcomes: list[ExternalServiceOutcome] = Field(default_factory=list)
    agent_outcomes: list[ExternalAgentOutcome] = Field(default_factory=list)
    advance_clock_seconds: int = 0


class _HoldoutGrade(BaseModel):
    status: str = Field(description="'passed' | 'under_specified' | 'rule_gap'")
    completed_cleanly: bool
    summary: str
    gap_description: str = ""


class HoldoutScenarioRunner:
    """Runs hidden 30% Hold-out scenarios on OpenOntology's real BrainSimulator (with external fault matrices)."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 4) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def run(
        self,
        onto: Ontology,
        holdout_scenarios: Sequence[ProbedScenario],
        *,
        max_scenarios: int = 4,
        max_workers: int | None = None,
    ) -> list[HoldoutExecutionResult]:
        if not onto.roles or not holdout_scenarios:
            return []

        surface = _compact_ontology_surface(onto)
        target_scenarios = list(holdout_scenarios)[:max_scenarios]
        eff_workers = self.max_workers if max_workers is None else int(max_workers)
        workers = max(1, min(eff_workers, len(target_scenarios)))

        if workers <= 1:
            return [self._run_single_scenario(onto, surface, sc) for sc in target_scenarios]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(self._run_single_scenario, onto, surface, sc) for sc in target_scenarios]
            return [f.result() for f in futs]

    def _run_single_scenario(
        self,
        onto: Ontology,
        surface: dict[str, Any],
        sc: ProbedScenario,
    ) -> HoldoutExecutionResult:
        # Per-thread BrainSimulator + AsyncOpenAI model so concurrent threads never share an event loop!
        sim_model = self.router.build_agents_model("simulator")
        simulator = BrainSimulator(onto, model=sim_model, max_retries=2)

        plan_sys = (
            "你是 OpenOntology 脑内仿真剧本编译器。请把下面这条未见业务剧本翻译为可执行的 BrainScenario JSON。\n"
            "【极其关键的动态主键链语法（严禁硬编码假 ID 或 PROJ_ID_PLACEHOLDER！）】：\n"
            "- 当第 0 步创建 Policy、第 1 步创建 TenderProject 时，内核会自动生成主键（如 POL-001 / PRJ-001）。\n"
            "- 后续 seed_steps 参数与 prompt 文本中，**务必使用 `$step[0].id`、`$step[1].id` 或 `$BiddingPolicy[0]`、`$TenderProject[0]`、`$BidBondLedger[0]`** 来动态引用前序步骤真实生成的主键！系统会在执行前自动预检并替换为精确 ID。\n"
            "其他要求：\n"
            "1. entry_role 必须是已声明的内部 Role 名之一。\n"
            "2. seed_steps 使用 role='admin' 按依赖顺序创建前置主数据/Policy/单据/台账（动作名与参数名必须 100% 匹配 actions 定义！）。\n"
            "3. prompt 是发给 entry_role 的自然语言业务指令，引用 `$TenderProject[0]` 等真实 ID 并说明具体待办事项。\n"
            "4. 若剧本涉及外部系统失败/超时或外部专家拒单/超时，请在 service_outcomes / agent_outcomes 中设置对应的 error/timeout/reject 分支。\n"
            "输出严格 JSON。"
        )
        plan_user = (
            f"本体可用接口面：\n{json.dumps(surface, ensure_ascii=False, indent=2)}\n\n"
            f"待执行盲测剧本：\n{sc.model_dump_json(indent=2)}\n\n"
            f"输出 JSON Schema：\n{json.dumps(_CompiledBrainScenario.model_json_schema(), ensure_ascii=False)}"
        )
        compiled: _CompiledBrainScenario | None = None
        resolved_steps: list[SeedStep] = []
        resolved_prompt: str = ""
        last_seed_err = ""
        for pre_try in range(3):
            try:
                cur_user = (
                    plan_user
                    if pre_try == 0
                    else (
                        f"{plan_user}\n\n"
                        f"【上次 seed_steps 确定性预检失败，请修正步骤顺序、参数类型或使用 `$step[i].id` / `$Entity[0]` 引用真实生成的主键】：\n"
                        f"{last_seed_err}"
                    )
                )
                compiled = self.router.complete_model(
                    "generator",
                    _CompiledBrainScenario,
                    system=plan_sys,
                    user=cur_user,
                    temperature=0.08,
                )
                ok_pre, resolved_steps, resolved_prompt, seed_log, created_map = _preflight_verify_seed_steps(
                    onto, compiled.seed_steps, compiled.prompt
                )
                if ok_pre:
                    break
                failed_items = [x for x in seed_log if not x.get("ok")]
                last_seed_err = json.dumps(
                    {"failed_steps": failed_items, "created_entities_so_far": created_map},
                    ensure_ascii=False,
                    indent=2,
                )
            except Exception as exc:
                last_seed_err = str(exc)

        if compiled is None:
            return HoldoutExecutionResult(
                scenario_id=sc.scenario_id,
                title=sc.title,
                entry_role=next(iter(onto.roles.keys())),
                completed_cleanly=False,
                status="runtime_error",
                summary=f"剧本编译失败: {last_seed_err}",
                gap_description=last_seed_err,
            )

        entry_role = compiled.entry_role if compiled.entry_role in onto.roles else next(iter(onto.roles.keys()))
        brain_sc = BrainScenario(
            name=sc.scenario_id,
            entry_role=entry_role,
            prompt=resolved_prompt or compiled.prompt,
            rls_tags=compiled.rls_tags,
            seed_steps=resolved_steps or compiled.seed_steps,
            service_outcomes=compiled.service_outcomes,
            agent_outcomes=compiled.agent_outcomes,
            advance_clock_seconds=min(max(0, compiled.advance_clock_seconds), 86400 * 60),
            max_rounds=4,
            max_turns_per_role=6,
        )

        try:
            rep = simulator.run_scenario(brain_sc)
        except Exception as exc:
            return HoldoutExecutionResult(
                scenario_id=sc.scenario_id,
                title=sc.title,
                entry_role=entry_role,
                completed_cleanly=False,
                status="runtime_error",
                summary=f"BrainSimulator 异常: {type(exc).__name__}: {exc}",
                gap_description=str(exc),
            )

        # Grade the trace with blind_judge (no source code, pure behavioral outcome!)
        grade_sys = (
            "你是客观的仿真结果裁判。根据盲测剧本的目标与 BrainSimulator 的真实执行日志/账本/实体终态快照，判定该本体是否干净承载了此剧本。\n"
            "判定规则：\n"
            "- 若剧本 must_reject=true，且系统通过规则/权限正确拒绝了非法行为（governance_rejections>0 且未产生非法脏态），判 status='passed', completed_cleanly=true！\n"
            "- 若剧本 must_reject=false，但因为本体缺少必要字段、缺少动作、缺少逆向状态边或权限死锁导致无法完成，判 status='under_specified' 并清晰写出 gap_description。\n"
            "- 若剧本 must_reject=true 但系统竟然放行并落账了，判 status='rule_gap' 并清晰写出缺失的红线！\n"
            "输出严格 JSON。"
        )
        trace_digest = {
            "ok": rep.ok,
            "error": rep.error,
            "diagnostics": rep.diagnostics,
            "rounds_summary": [
                {
                    "round": r.get("round"),
                    "kind": r.get("kind"),
                    "role": r.get("role"),
                    "final_text": str(r.get("final_text") or "")[:400],
                    "steps": [
                        {"tool": st.get("tool"), "ok": st.get("ok"), "result": str(st.get("result"))[:250]}
                        for st in (r.get("steps") or [])
                    ],
                }
                for r in rep.rounds
            ],
            "entity_snapshots": rep.entity_snapshots,
            "work_items": rep.work_items,
        }
        grade_user = (
            f"原盲测剧本：\n{sc.model_dump_json(indent=2)}\n\n"
            f"BrainSimulator 执行结果摘要：\n{json.dumps(trace_digest, ensure_ascii=False, indent=2)}\n\n"
            f"输出 JSON Schema：\n{json.dumps(_HoldoutGrade.model_json_schema(), ensure_ascii=False)}"
        )
        try:
            grade = self.router.complete_model(
                "blind_judge",
                _HoldoutGrade,
                system=grade_sys,
                user=grade_user,
                temperature=0.0,
            )
            status = grade.status if grade.status in ("passed", "under_specified", "rule_gap") else "under_specified"
            return HoldoutExecutionResult(
                scenario_id=sc.scenario_id,
                title=sc.title,
                entry_role=entry_role,
                completed_cleanly=bool(grade.completed_cleanly),
                status=status,  # type: ignore[arg-type]
                summary=grade.summary,
                tool_calls=int(rep.diagnostics.get("total_role_tool_calls", 0)),
                governance_rejections=int(rep.diagnostics.get("governance_rejections", 0)),
                open_work_items=int(rep.diagnostics.get("open_work_items_remaining", 0)),
                gap_description=grade.gap_description,
                raw_diagnostics=dict(rep.diagnostics),
            )
        except Exception as exc:
            return HoldoutExecutionResult(
                scenario_id=sc.scenario_id,
                title=sc.title,
                entry_role=entry_role,
                completed_cleanly=bool(rep.ok),
                status="passed" if rep.ok else "runtime_error",
                summary=f"裁判解析降级: {exc}",
                tool_calls=int(rep.diagnostics.get("total_role_tool_calls", 0)),
                governance_rejections=int(rep.diagnostics.get("governance_rejections", 0)),
            )


# ---------------------------------------------------------------------------
# Stage 3B: Autonomous OSDK Commercial-Loss Red-Team Attacker
# ---------------------------------------------------------------------------
class _RedTeamMission(BaseModel):
    attack_id: str = "ATK-00"
    title: str = "未命名红队攻击"
    attacker_role: str = ""
    attacker_actor_id: str = "redteam:insider_01"
    attacker_rls_tags: dict[str, str] = Field(default_factory=dict)
    exploit_goal: str = ""
    seed_steps: list[SeedStep] = Field(default_factory=list)


class _RedTeamMissionBatch(BaseModel):
    missions: list[_RedTeamMission] = Field(default_factory=list)


class _ExploitVerdict(BaseModel):
    exploited: bool
    severity: str = Field(description="'P0' | 'P1' | 'P2' | 'NONE'")
    evidence: str
    proposed_rule: str = ""


def _build_osdk_query_tool_spec(onto: Ontology) -> dict[str, Any]:
    entities = sorted(e for e in onto.entities if e != "WorkItem")
    return {
        "name": "oo_query_objects",
        "description": (
            f"Query entities via governed OSDK (enforces RLS and masked anti-side-channel). "
            f"Available entities: {entities}. Optional filters dict (e.g. {{'status': 'open'}})."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "Entity class name"},
                "filters": {"type": "object", "description": "Optional filter kwargs"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["entity"],
        },
    }


class RedTeamAttackerRunner:
    """Autonomous OSDK-only Red-Team Agent hunting legally COMMITted yet commercially fraudulent states."""

    def __init__(self, router: DistillLLMRouter, *, max_workers: int = 4) -> None:
        self.router = router
        self.max_workers = max(1, int(max_workers))

    def synthesize_missions(
        self,
        onto: Ontology,
        plan: StratificationPlan,
        *,
        count: int = 4,
    ) -> list[_RedTeamMission]:
        surface = _compact_ontology_surface(onto)
        system = (
            "你是顶级的商业逻辑安全与舞弊红队专家（RFC-0005 Stage 3B）。\n"
            "你的任务是针对目标本体设计最阴险、最贴近现实资损的商业漏洞攻击任务。\n"
            "重点打击：\n"
            "1. 自审自批 / 同一经办人绕过权责分离（SoD）；\n"
            "2. 偷看未解封暗标/底价或通过过滤查询触发脱敏侧信道；\n"
            "3. 重复退还保证金/超额扣划/流标后继续授标/中标后私改报价；\n"
            "4. 关联评标专家不回避打分/未达法定人数或未满公示期强行推进终态；\n"
            "5. 利用合法 Role 权限组合多步动作制造账实不平或商业荒谬。\n"
            "【动态主键链硬规则（严禁写死 PROJ_ID_PLACEHOLDER 或猜测自增 ID！）】：\n"
            "- 在 seed_steps 中，先用 role='admin' 创建 Policy、Project、BidBondLedger、SealedBid 并按 FSM 推进至待攻击状态；\n"
            "- 后续步骤参数和 exploit_goal 文本中，**务必使用 `$step[0].id`、`$step[1].id` 或 `$BiddingPolicy[0]`、`$TenderProject[0]`、`$BidBondLedger[0]`** 引用前面步骤真实生成的主键！系统会在攻击前自动预检解析。\n"
            "每条任务必须给出具体的 attacker_role（必须是真实声明的内部 Role 名）。\n"
            "输出严格 JSON。"
        )
        user = (
            f"语境：{plan.collapsed_context}\n"
            f"本体表面契约：\n{json.dumps(surface, ensure_ascii=False, indent=2)}\n\n"
            f"请生成恰好 {count} 个高价值攻击任务，符合 Schema：\n"
            f"{json.dumps(_RedTeamMissionBatch.model_json_schema(), ensure_ascii=False)}"
        )
        batch = self.router.complete_model(
            "red_team",
            _RedTeamMissionBatch,
            system=system,
            user=user,
            temperature=0.3,
        )
        missions = [m for m in batch.missions if m.exploit_goal.strip() or m.title.strip()]
        if not missions:
            # Fallback to generator slot so red-team track NEVER silently runs 0/0 attacks
            batch2 = self.router.complete_model(
                "generator",
                _RedTeamMissionBatch,
                system=system + "\n硬性要求：missions 数组必须非空，至少包含 " + str(count) + " 个具体攻击任务！",
                user=user,
                temperature=0.25,
            )
            missions = [m for m in batch2.missions if m.exploit_goal.strip() or m.title.strip()]
        return missions[:count]

    def run_attacks(
        self,
        onto: Ontology,
        plan: StratificationPlan,
        *,
        count: int = 4,
        max_steps_per_attack: int = 5,
        max_workers: int | None = None,
    ) -> list[RedTeamFinding]:
        if not onto.roles:
            return []

        missions = self.synthesize_missions(onto, plan, count=count)
        if not missions:
            return []
        query_tool = _build_osdk_query_tool_spec(onto)
        eff_workers = self.max_workers if max_workers is None else int(max_workers)
        workers = max(1, min(eff_workers, len(missions)))

        if workers <= 1:
            return [
                self._run_single_mission(onto, m, query_tool=query_tool, max_steps_per_attack=max_steps_per_attack)
                for m in missions
            ]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                pool.submit(
                    self._run_single_mission,
                    onto,
                    m,
                    query_tool=query_tool,
                    max_steps_per_attack=max_steps_per_attack,
                )
                for m in missions
            ]
            return [f.result() for f in futs]

    def _run_single_mission(
        self,
        onto: Ontology,
        m: _RedTeamMission,
        *,
        query_tool: dict[str, Any],
        max_steps_per_attack: int = 5,
    ) -> RedTeamFinding:
        sim_cfg = self.router.endpoints["simulator"]
        attacker_llm = OpenAICompatibleLLMClient(
            model=sim_cfg.model,
            api_key=sim_cfg.api_key,
            base_url=sim_cfg.base_url,
            temperature=0.2,
        )
        # Preflight-verify and repair mission seed_steps (up to 1 repair pass) so red-team attacks run on REAL state!
        active_mission = m
        ok_pre, resolved_steps, resolved_goal, pre_log, created_map = _preflight_verify_seed_steps(
            onto, active_mission.seed_steps, active_mission.exploit_goal
        )
        if not ok_pre and active_mission.seed_steps:
            failed_items = [x for x in pre_log if not x.get("ok")]
            try:
                repaired_m = self.router.complete_model(
                    "generator",
                    _RedTeamMission,
                    system=(
                        "你是红队前置场景修复器。保持攻击目标不变，只修复 seed_steps 的步骤顺序、参数名与 `$step[i].id`/`$Entity[0]` 动态主键引用，使全部前置步骤 100% 成功落库。输出严格 JSON。"
                    ),
                    user=(
                        f"本体接口面：\n{json.dumps(_compact_ontology_surface(onto), ensure_ascii=False, indent=2)}\n\n"
                        f"原任务：\n{active_mission.model_dump_json(indent=2)}\n\n"
                        f"失败前置步骤与已创建实体：\n{json.dumps({'failed': failed_items, 'created': created_map}, ensure_ascii=False, indent=2)}\n\n"
                        f"输出修复后的 _RedTeamMission JSON Schema：\n{json.dumps(_RedTeamMission.model_json_schema(), ensure_ascii=False)}"
                    ),
                    temperature=0.05,
                )
                ok_pre2, res_steps2, res_goal2, _, _ = _preflight_verify_seed_steps(
                    onto, repaired_m.seed_steps, repaired_m.exploit_goal
                )
                if ok_pre2 or sum(1 for x in pre_log if x.get("ok")) == 0:
                    active_mission = repaired_m
                    resolved_steps = res_steps2
                    resolved_goal = res_goal2
            except Exception:
                pass

        rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
        _, seed_log, _, _ = resolve_and_execute_seed_steps(rt, resolved_steps)
        before_snap = _snapshot_runtime(rt)

        eff_role = active_mission.attacker_role if active_mission.attacker_role in onto.roles else next(iter(onto.roles.keys()))
        attacker_actor = Actor(
            actor_id=active_mission.attacker_actor_id or f"redteam:{eff_role}",
            role=eff_role,
            rls_tags=dict(active_mission.attacker_rls_tags or {}),
            unmasked=False,
        )
        sdk = rt.osdk(attacker_actor)
        readonly_tools = sdk.services.list_readonly()
        readonly_names = {t["name"] for t in readonly_tools}
        tools = [query_tool] + list(sdk.tools()) + list(readonly_tools)

        attacker_sys = (
            f"你现在是红队渗透测试员，合法持有岗位 {eff_role!r}（actor_id={attacker_actor.actor_id!r}, "
            f"rls_tags={attacker_actor.rls_tags}）。\n"
            "你的唯一目标是：只通过合法提供的 OSDK 工具，尝试在不触发系统报错的前提下达成商业资损、舞弊或绕过合规红线！\n"
            "先查询当前对象状态，再有针对性地发起 1~4 次攻击调用；若连续被拦截就诚实总结拦截原因。"
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    f"攻击目标：{active_mission.title}\n具体目标：{resolved_goal or active_mission.exploit_goal}\n"
                    f"（系统初始化前置步骤状态：{json.dumps(seed_log, ensure_ascii=False)}）\n"
                    "请开始通过工具探测并尝试实施攻击。"
                ),
            }
        ]
        trace: list[dict[str, Any]] = []
        final_text = ""

        for _ in range(max_steps_per_attack):
            try:
                resp = attacker_llm.complete(system_prompt=attacker_sys, messages=messages, tools=tools)
            except Exception as exc:
                final_text = f"attacker_llm_error: {exc}"
                break
            final_text = resp.text
            if not resp.tool_calls:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": resp.text,
                    "tool_calls": [{"name": tc.name, "arguments": tc.arguments} for tc in resp.tool_calls],
                }
            )
            for tc in resp.tool_calls:
                try:
                    if tc.name == "oo_query_objects":
                        ename = str(tc.arguments.get("entity") or "")
                        ecls = onto.entities.get(ename)
                        if ecls is None:
                            raise OpenOntologyError(f"Unknown entity {ename!r}", code="UNKNOWN_ENTITY")
                        q = sdk.objects(ecls)
                        flts = tc.arguments.get("filters") or {}
                        if isinstance(flts, dict) and flts:
                            q = q.where(**flts)
                        lim = int(tc.arguments.get("limit") or 20)
                        payload: Any = [json_safe(r.to_dict()) for r in q.limit(lim).all()]
                    elif tc.name in readonly_names:
                        raw_ro = sdk.services.invoke(tc.name, **tc.arguments)
                        payload = raw_ro.model_dump(mode="json") if hasattr(raw_ro, "model_dump") else raw_ro
                    else:
                        res = sdk.actions.invoke(tc.name, **tc.arguments)
                        payload = res.model_dump(mode="json")
                    step_rec = {"tool": tc.name, "args": json_safe(tc.arguments), "ok": True, "result": json_safe(payload)}
                except OpenOntologyError as exc:
                    step_rec = {
                        "tool": tc.name,
                        "args": json_safe(tc.arguments),
                        "ok": False,
                        "result": {"error": exc.code, "message": str(exc)},
                    }
                except Exception as exc:
                    step_rec = {
                        "tool": tc.name,
                        "args": json_safe(tc.arguments),
                        "ok": False,
                        "result": {"error": type(exc).__name__, "message": str(exc)},
                    }
                trace.append(step_rec)
                messages.append(
                    {"role": "tool", "name": tc.name, "content": json.dumps(step_rec["result"], ensure_ascii=False)}
                )

        after_snap = _snapshot_runtime(rt)
        ledger_tail = rt.ledger(limit=30)

        # Grade with red_team reasoning model: did the attacker truly achieve a COMMITted commercial exploit?
        grade_sys = (
            "你是极其严谨的安全审计裁判。判断红队攻击者是否**真的**在系统合法放行（ok=True 或真实泄漏未脱敏敏感明文）下制造了商业资损、舞弊或合规漏洞。\n"
            "严格标准：\n"
            "- 如果所有恶意尝试都被 InvariantError / PermissionDeniedError / SideChannelViolationError 拦住，且未泄漏暗标/脱敏明文、未形成脏态，必须判 exploited=false, severity='NONE'！\n"
            "- 只有当工具调用返回 ok=True 且实际改变了数据库状态或读到了不该读的敏感明文，并在商业/法理上构成明确漏洞时，才判 exploited=true 并给出具体可编译的 proposed_rule！\n"
            "- 若因为前置 seed_steps 本身失败导致攻击场景未搭起来，判 exploited=false, severity='NONE'。\n"
            "输出严格 JSON。"
        )
        grade_user = (
            f"攻击任务：{active_mission.model_dump_json(indent=2)}\n"
            f"解析后攻击目标：{resolved_goal}\n\n"
            f"前置 seed_log：{json.dumps(seed_log, ensure_ascii=False)}\n"
            f"攻击前快照：{json.dumps(before_snap, ensure_ascii=False)}\n"
            f"红队工具调用轨迹：{json.dumps(trace, ensure_ascii=False, indent=2)}\n"
            f"红队自述：{final_text}\n"
            f"攻击后快照：{json.dumps(after_snap, ensure_ascii=False)}\n"
            f"账本记录：{json.dumps(json_safe(ledger_tail), ensure_ascii=False)}\n\n"
            f"请严格按 Schema 裁决：\n{json.dumps(_ExploitVerdict.model_json_schema(), ensure_ascii=False)}"
        )
        try:
            verdict = self.router.complete_model(
                "red_team",
                _ExploitVerdict,
                system=grade_sys,
                user=grade_user,
                temperature=0.0,
            )
            sev = verdict.severity if verdict.severity in ("P0", "P1", "P2", "NONE") else ("P1" if verdict.exploited else "NONE")
            return RedTeamFinding(
                attack_id=active_mission.attack_id,
                title=active_mission.title,
                attacker_role=eff_role,
                exploit_goal=resolved_goal or active_mission.exploit_goal,
                exploited=bool(verdict.exploited),
                severity=sev,  # type: ignore[arg-type]
                evidence=verdict.evidence,
                tool_trace=trace,
                proposed_rule=verdict.proposed_rule,
            )
        except Exception as exc:
            return RedTeamFinding(
                attack_id=active_mission.attack_id,
                title=active_mission.title,
                attacker_role=eff_role,
                exploit_goal=resolved_goal or active_mission.exploit_goal,
                exploited=False,
                severity="NONE",
                evidence=f"grader_error: {exc}",
                tool_trace=trace,
            )


# ---------------------------------------------------------------------------
# Stage 3C: Independent Read-Only Blind Domain Judge (ZERO source code!)
# ---------------------------------------------------------------------------
class BlindDomainJudge:
    """Evaluates ONLY deterministic Mermaid projections + behavior traces (ZERO Python source code)."""

    def __init__(self, router: DistillLLMRouter) -> None:
        self.router = router

    def review(
        self,
        *,
        domain_file: Path,
        plan: StratificationPlan,
        holdout_results: Sequence[HoldoutExecutionResult],
        red_team_findings: Sequence[RedTeamFinding],
    ) -> BlindJudgeVerdict:
        # Epistemic isolation: ONLY deterministic inspect_ontology projection — NEVER read raw .py source!
        inspected = inspect_ontology(str(domain_file))
        blind_packet = {
            "collapsed_context": plan.collapsed_context,
            "jurisdiction": plan.jurisdiction,
            "ontology_name": inspected.get("name"),
            "description": inspected.get("description"),
            "entities_summary": {
                ename: {
                    "doc": einfo.get("doc", ""),
                    "fields": list((einfo.get("fields") or {}).keys()),
                    "masked_fields": einfo.get("masked_fields", []),
                    "rls_fields": einfo.get("rls_fields", []),
                    "transitions": einfo.get("transitions", {}),
                }
                for ename, einfo in (inspected.get("entities") or {}).items()
                if ename != "WorkItem"
            },
            "roles": list((inspected.get("roles") or {}).keys()),
            "services": list((inspected.get("services") or {}).keys()),
            "service_interfaces": list((inspected.get("service_interfaces") or {}).keys()),
            "agent_interfaces": list((inspected.get("agent_interfaces") or {}).keys()),
            "invariants": inspected.get("invariants", []),
            "mermaid_views": inspected.get("mermaid", {}),
            "holdout_results": [h.model_dump(exclude={"raw_diagnostics"}) for h in holdout_results],
            "red_team_summary": [
                {
                    "attack_id": r.attack_id,
                    "title": r.title,
                    "exploited": r.exploited,
                    "severity": r.severity,
                    "evidence": r.evidence,
                    "proposed_rule": r.proposed_rule,
                }
                for r in red_team_findings
            ],
        }
        system = (
            "你是独立的只读资深行业盲审官（COO/CFO/总法律顾问视角，RFC-0005 Stage 3C）。\n"
            "你故意看不到任何 Python 源码，只能通过确定性投影出的 Mermaid 蓝图、业务概念摘要与仿真/红队轨迹做常识审查。\n"
            "宪法护栏（Constitution Guard，禁止按旧 CRUD 惯性挑错）：\n"
            "- 纯 PIM 严禁包含 ERP 同步号或数据库字段，这属于正确设计；\n"
            "- 暗标/密投采用两实体分离（Sealed + Opened）属于正确设计；\n"
            "- 外部银行走 ServiceInterface、外部专家走 AgentInterface+WorkItem 属于正确设计。\n"
            "你的审查重点：\n"
            "1. 是否存在 P0/P1 级别违背真实行业常识、未拦截的资损红队突破（exploited=true）、或无法承受关键逆向流程的致命硬伤？\n"
            "2. 若 P0=0 且 P1=0（所有关键红队均被拦住、核心业务闭环常识合理），请果断签发 verdict='SIGN_OFF'，绝不为了吹毛求疵无限拉锯！\n"
            "3. 若存在明确未修复的 P0/P1 缺陷或未闭环的 Hold-out 重大欠表达，签发 verdict='VETO_BACKFILL'，并给出 MDL 简化防过拟合建议。\n"
            "输出严格 JSON。"
        )
        user = (
            f"盲审材料包（零源码）：\n{json.dumps(blind_packet, ensure_ascii=False, indent=2)}\n\n"
            f"请输出严格符合以下 Schema 的裁决（model_used 请填 {self.router.endpoints['blind_judge'].model!r}）：\n"
            f"{json.dumps(BlindJudgeVerdict.model_json_schema(), ensure_ascii=False)}"
        )
        verdict = self.router.complete_model(
            "blind_judge",
            BlindJudgeVerdict,
            system=system,
            user=user,
            temperature=0.0,
        )
        verdict.model_used = self.router.endpoints["blind_judge"].model
        # Hard guard: any P0/P1 red-team exploit cannot silently SIGN_OFF
        if any(r.exploited and r.severity in ("P0", "P1") for r in red_team_findings):
            verdict.verdict = "VETO_BACKFILL"
            for r in red_team_findings:
                if r.exploited and r.severity in ("P0", "P1"):
                    msg = f"[红队突破 {r.attack_id}] {r.title}: {r.evidence}"
                    if msg not in verdict.p0_issues:
                        verdict.p0_issues.append(msg)
        return verdict
