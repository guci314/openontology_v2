"""Deterministic offline unit tests for openontology.distill components (zero LLM calls)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openontology.distill.adversarial import (
    BlindDomainJudge,
    _preflight_verify_seed_steps,
    resolve_and_execute_seed_steps,
)
from openontology.distill.compiler import (
    _CodeEdit,
    apply_code_edits,
    evaluate_pim_gates,
    scan_anti_eav_and_complexity,
)
from openontology.runtime.brain_sim import SeedStep
from openontology.distill.llm import extract_json_payload, extract_python_code
from openontology.distill.extensibility import ExtensibilityStressTester
from openontology.distill.models import (
    BlindJudgeVerdict,
    ClassifiedRule,
    EnterpriseStyleProfile,
    HoldoutExecutionResult,
    IndustrySpec,
    ProbedScenario,
    RedTeamFinding,
    RuleCandidate,
    SealedExamManifest,
    StratificationPlan,
)
from openontology.distill.pipeline import OntologyDistillationPipeline
from openontology.distill.probes import FourChannelProber, TriPartitionClassifier


def test_extract_json_and_python_helpers() -> None:
    raw_json = 'Here is output:\n```json\n{"a": 1, "b": ["x"]}\n```\nThanks.'
    assert extract_json_payload(raw_json) == {"a": 1, "b": ["x"]}

    raw_py = "Brief note\n```python\nx = 1\n```\nFinal:\n```python\ndef f():\n    return 42\n```"
    assert "return 42" in extract_python_code(raw_py)

    # Truncated response with unclosed ```python fence must strip fence cleanly
    truncated_py = "```python\nx = 1\ndef partial():\n    return"
    extracted = extract_python_code(truncated_py)
    assert not extracted.startswith("```")
    assert "x = 1" in extracted


def test_anti_eav_scanner_handles_syntax_error_without_crashing(tmp_path: Path) -> None:
    broken = tmp_path / "broken.py"
    broken.write_text("def incomplete(:\n", encoding="utf-8")
    eav, _ = scan_anti_eav_and_complexity(broken)
    assert any("SyntaxError" in item for item in eav)


def test_anti_eav_scanner_catches_inner_platform_patterns(tmp_path: Path) -> None:
    bad_file = tmp_path / "bad_eav.py"
    bad_file.write_text(
        "class DynamicEntityDef:\n    pass\n"
        "def run(code):\n    return eval(code)\n"
        "Dyn = type('Dyn', (object,), {})\n",
        encoding="utf-8",
    )
    eav, _ = scan_anti_eav_and_complexity(bad_file)
    assert len(eav) == 3


def test_evaluate_pim_gates_enforces_m0_operational_readiness(tmp_path: Path) -> None:
    """Ratchet: WorkItem missing to_target/summary, bare @sop, and wall-clock default_factory are blocked."""
    bad_m0 = tmp_path / "bad_m0_domain.py"
    bad_m0.write_text(
        '''from __future__ import annotations
from datetime import datetime, timezone
from typing import ClassVar
from openontology import (
    AgentInterface, Entity, Ontology, Role, Service, TxContext, Value, WorkItem,
    field, op, skill, sop,
)

onto = Ontology("bad_m0_demo")

class ReviewerOrgan(AgentInterface):
    """复核终端"""
    @skill()
    def review(self, summary: str) -> dict:
        """复核"""
        ...

onto.use(ReviewerOrgan, trust="organ")

class ReviewReceipt(Value):
    approved: bool = field(default=True, description="是否通过")

@onto.entity(kind="document")
class CaseDoc(Entity):
    id: str = field(primary_key=True, auto_generate=True, id_prefix="C-")
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc), description="创建时间")
    status: str = field(default="OPEN", choices=("OPEN", "CLOSED"), choice_labels={"OPEN": "待办", "CLOSED": "已结"})
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"OPEN": ("CLOSED",), "CLOSED": ()}
    __state_labels__: ClassVar[dict[str, str]] = {"OPEN": "待办", "CLOSED": "已结"}

@onto.entity
class ReviewTask(WorkItem):
    __result_model__ = ReviewReceipt
    case_id: str = field(description="案件")

@onto.role
class OpsRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("CaseSvc.open_case", "CaseSvc.close_case")

    @sop
    def guide(self) -> str:
        return "处理"

@onto.service
class CaseSvc(Service):
    @op(readonly=False, roles=("OpsRole",))
    def open_case(self, tx: TxContext) -> dict:
        c = CaseDoc()
        tx.add(c)
        tx.add(ReviewTask(item_id=tx.generate_id(ReviewTask), case_id=c.id))
        return {"id": c.id}

    @op(readonly=False, roles=("OpsRole",))
    def close_case(self, tx: TxContext, *, case_id: str) -> dict:
        c = tx.require(CaseDoc, case_id)
        c.status = "CLOSED"
        return {"status": c.status}
''',
        encoding="utf-8",
    )
    snap = evaluate_pim_gates(bad_m0, strict_warnings=True, run_falsifier=False)
    gates = {v["gate"] for v in snap.pim_violations}
    assert not snap.passed
    assert "Gate_Distill_WorkItem_Routing" in gates
    assert "Gate_Distill_SOP_Readability" in gates
    assert "Gate_Distill_WallClock_DefaultFactory" in gates


def test_evaluate_pim_gates_blocks_sync_pollution_in_strict_distill_mode(tmp_path: Path) -> None:
    polluted = tmp_path / "polluted_domain.py"
    polluted.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, action, field, sop

onto = Ontology("polluted_demo")

@onto.entity(kind="document")
class Ticket(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("closed",), "closed": ()}
    ticket_id: str = field(primary_key=True)
    external_doc_no: str = ""
    status: str = "open"

    @action(roles=("OpsRole",))
    def close(self, tx: TxContext) -> None:
        self.status = "closed"

@onto.role
class OpsRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("Ticket.close",)

    @sop
    def guide(self) -> str:
        return "处理工单"
''',
        encoding="utf-8",
    )
    snap = evaluate_pim_gates(polluted, strict_warnings=True, run_falsifier=False)
    assert not snap.passed
    assert any(v["gate"] == "Gate3_PIM_Sync_Pollution_Advisory" for v in snap.pim_violations)


def test_evaluate_pim_gates_catches_missing_creation_action(tmp_path: Path) -> None:
    uncreatable = tmp_path / "uncreatable_domain.py"
    uncreatable.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, action, field, sop

onto = Ontology("uncreatable_demo")

@onto.entity(kind="document")
class Ticket(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("closed",), "closed": ()}
    ticket_id: str = field(primary_key=True)
    status: str = "open"

    @action(roles=("OpsRole",))
    def close(self, tx: TxContext) -> None:
        self.status = "closed"

@onto.role
class OpsRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("Ticket.close",)

    @sop
    def guide(self) -> str:
        return "处理工单"
''',
        encoding="utf-8",
    )
    snap = evaluate_pim_gates(uncreatable, strict_warnings=True, run_falsifier=True)
    assert not snap.passed
    assert any(v["gate"] == "Gate_Distill_Creation_Reachability" for v in snap.pim_violations)
    assert any(v["gate"] == "Gate_Distill_Zero_BFS_Progress" for v in snap.pim_violations)


def test_four_channel_prober_stratified_train_holdout_split() -> None:
    class _FakeRouter:
        def complete_model(self, slot: str, schema: Any, **kwargs: Any) -> Any:
            return schema.model_validate(
                {
                    "scenarios": [
                        {
                            "scenario_id": f"s_{i}",
                            "channel": "conservation",
                            "title": f"Scenario {i}",
                            "persona": "Auditor",
                            "narrative": "Detail",
                            "expected_outcome": "OK",
                        }
                        for i in range(3)
                    ],
                    "rule_candidates": [
                        {"rule_id": "r_1", "statement": "Balance >= 0", "source_channel": "conservation"}
                    ],
                }
            )

    prober = FourChannelProber(_FakeRouter())  # type: ignore[arg-type]
    spec = IndustrySpec(slug="demo", industry_name="演示行业", description="测试")
    plan = StratificationPlan(
        slug="demo",
        collapsed_context="CN B2B",
        jurisdiction="CN",
        operating_model="B2B",
        primary_domain_focus="核心域",
    )
    train, holdout, rules = prober.probe_all(spec, plan, per_channel_count=3)
    assert len(train) == 8  # 4 channels * 2 train
    assert len(holdout) == 4  # 4 channels * 1 holdout (strictly stratified across all 4 channels)
    assert len({s.channel for s in holdout}) == 4
    assert len(rules) == 4


def test_blind_judge_hard_veto_on_p0_red_team_exploit(tmp_path: Path) -> None:
    clean = tmp_path / "clean_domain.py"
    clean.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, TxContext, action, field, sop

onto = Ontology("clean_demo")

@onto.entity(kind="document")
class Case(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("closed",), "closed": ()}
    case_id: str = field(primary_key=True)
    status: str = "open"

    @action(roles=("CaseRole",))
    def close(self, tx: TxContext) -> None:
        self.status = "closed"

@onto.role
class CaseRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("Case.close",)

    @sop
    def guide(self) -> str:
        return "处理案件"
''',
        encoding="utf-8",
    )

    class _LenientJudgeRouter:
        class _Ep:
            model = "fake-judge"

        endpoints = {"blind_judge": _Ep()}

        def complete_model(self, slot: str, schema: Any, **kwargs: Any) -> Any:
            # Even if judge tries to SIGN_OFF, hard guard MUST override to VETO_BACKFILL when P0 exploit exists!
            return BlindJudgeVerdict(verdict="SIGN_OFF", model_used="fake-judge", rationale="looks fine")

    judge = BlindDomainJudge(_LenientJudgeRouter())  # type: ignore[arg-type]
    plan = StratificationPlan(
        slug="clean_demo",
        collapsed_context="CN",
        jurisdiction="CN",
        operating_model="G2B",
        primary_domain_focus="core",
    )
    verdict = judge.review(
        domain_file=clean,
        plan=plan,
        holdout_results=[],
        red_team_findings=[
            RedTeamFinding(
                attack_id="ATK-1",
                title="自审自批",
                attacker_role="CaseRole",
                exploit_goal="绕过复核",
                exploited=True,
                severity="P0",
                evidence="单人直接审批通过",
                proposed_rule="制单与复核必须为不同 actor_id",
            )
        ],
    )
    assert verdict.verdict == "VETO_BACKFILL"
    assert any("ATK-1" in issue for issue in verdict.p0_issues)


def test_apply_code_edits_incremental_and_atomic_rollback() -> None:
    src = "a = 1\nb = 2  \nc = 3\n"
    updated, errs = apply_code_edits(
        src,
        [
            _CodeEdit(target="b = 2", replacement="b = 20"),
            _CodeEdit(target="c = 3", replacement="c = 30\nd = 40"),
        ],
    )
    assert errs == []
    assert "b = 20" in updated and "d = 40" in updated

    # Missing target must return errors and leave original source untouched
    unchanged, errs2 = apply_code_edits(
        src,
        [
            _CodeEdit(target="a = 1", replacement="a = 99"),
            _CodeEdit(target="non_existent_line", replacement="x = 0"),
        ],
    )
    assert len(errs2) == 1
    assert unchanged == src


def test_seed_steps_preflight_variable_chaining() -> None:
    from typing import ClassVar
    from openontology import Entity, Ontology, Ref, Service, TxContext, field, op

    onto = Ontology("seed_chain_demo")

    @onto.entity(kind="master")
    class Policy(Entity):
        policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-")
        min_count: int = 3

    @onto.entity(kind="document")
    class Project(Entity):
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"draft": ("open",), "open": ()}
        proj_id: str = field(primary_key=True, auto_generate=True, id_prefix="PRJ-")
        policy_id: Ref[Policy]
        status: str = "draft"

    @onto.service
    class DemoSvc(Service):
        @op(readonly=False, roles=("admin",))
        def create_policy(self, tx: TxContext, *, min_count: int = 3) -> dict[str, str]:
            pid = tx.generate_id(Policy)
            tx.add(Policy(policy_id=pid, min_count=min_count))
            return {"policy_id": pid}

        @op(readonly=False, roles=("admin",))
        def create_project(self, tx: TxContext, *, policy_id: str) -> dict[str, str]:
            tx.require(Policy, policy_id)
            prid = tx.generate_id(Project)
            tx.add(Project(proj_id=prid, policy_id=policy_id, status="draft"))
            return {"proj_id": prid}

        @op(readonly=False, roles=("admin",))
        def open_project(self, tx: TxContext, *, proj_id: str) -> dict[str, str]:
            p = tx.require(Project, proj_id)
            p.status = "open"
            return {"status": p.status}

    steps = [
        SeedStep(action="DemoSvc.create_policy", params={"min_count": 3}),
        SeedStep(action="DemoSvc.create_project", params={"policy_id": "$step[0].id"}),
        SeedStep(action="DemoSvc.open_project", params={"proj_id": "$Project[0].id"}),
    ]
    ok, resolved_steps, resolved_prompt, seed_log, created = _preflight_verify_seed_steps(
        onto, steps, "请处理项目 $Project[0]（绑定政策 $Policy[0].policy_id）"
    )
    assert ok, seed_log
    assert created["Policy"] == ["POL-001"]
    assert created["Project"] == ["PRJ-001"]
    assert resolved_steps[1].params["policy_id"] == "POL-001"
    assert resolved_steps[2].params["proj_id"] == "PRJ-001"
    assert resolved_prompt == "请处理项目 PRJ-001（绑定政策 POL-001）"


def test_q0_classifier_auto_downgrades_unsubstantiated_hard_rule() -> None:
    class _FakeClassifierRouter:
        def complete_model(self, slot: str, schema: Any, **kwargs: Any) -> Any:
            return schema.model_validate(
                {
                    "classified_rules": [
                        {
                            "rule_id": "R1",
                            "statement": "中国专票必须填报纳税人识别号",
                            "target_layer": "L2_jurisdiction",
                            "category": "hard_symbolic",
                            "q1_universal_conservation_or_law": True,
                            "q2_parameter_only_variation": False,
                            "q3_open_textured_discretion": False,
                            "target_primitive": "@invariant",
                            "evidence_ref": "增值税暂行条例第21条",
                        },
                        {
                            "rule_id": "R2",
                            "statement": "无出处的强行硬规则",
                            "target_layer": "L1_industry",
                            "category": "hard_symbolic",
                            "q1_universal_conservation_or_law": True,
                            "q2_parameter_only_variation": False,
                            "q3_open_textured_discretion": False,
                            "target_primitive": "@invariant",
                            "evidence_ref": "",
                        },
                    ]
                }
            )

    clf = TriPartitionClassifier(_FakeClassifierRouter())  # type: ignore[arg-type]
    plan = StratificationPlan(
        slug="vat_demo",
        collapsed_context="CN B2B",
        jurisdiction="CN",
        operating_model="B2B",
        primary_domain_focus="invoicing",
    )
    out = clf.classify(
        plan,
        [
            RuleCandidate(rule_id="R1", statement="s1", source_channel="regulatory_anchor"),
            RuleCandidate(rule_id="R2", statement="s2", source_channel="conservation"),
        ],
    )
    assert out[0].target_layer == "L2_jurisdiction"
    assert out[0].category == "hard_symbolic"
    assert out[0].evidence_ref == "增值税暂行条例第21条"
    # Unsubstantiated hard rule MUST auto-downgrade to policy_entity (zero-human guardrail)
    assert out[1].category == "policy_entity"
    assert "自动降级" in out[1].justification


def test_sealed_exam_never_leaks_into_compiler_and_gates_read_stage4_only(tmp_path: Path) -> None:
    """RFC-0005 Review P0-2 mandatory acceptance test: physical 3-way data isolation + 90% strict bar."""
    import hashlib
    import json

    canary = "CANARY_SEALED_EXAM_SECRET_9911"
    compiler_seen_texts: list[str] = []

    minimal_pim = '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, Service, TxContext, action, field, op, sop

demo_iso = Ontology("demo_iso", description="隔离测试本体")

@demo_iso.entity(kind="document")
class Case(Entity):
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"open": ("closed",), "closed": ()}
    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="C-")
    status: str = "open"

    @action(roles=("OpsRole", "admin"))
    def close(self, tx: TxContext) -> None:
        self.status = "closed"

@demo_iso.service
class CaseSvc(Service):
    """核心服务"""
    @op(readonly=False, roles=("OpsRole", "admin"))
    def create_case(self, tx: TxContext) -> dict[str, str]:
        c = Case(case_id=tx.generate_id(Case), status="open")
        tx.add(c)
        return {"case_id": c.case_id}

@demo_iso.role
class OpsRole(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("Case.close", "CaseSvc.create_case")
    @sop(trigger="案件经办操作指引")
    def guide(self) -> str:
        """负责新建案件记录并在复核完成后执行结案关闭。"""
        return "处理案件"
'''

    class _DummyEp:
        def __init__(self, model: str) -> None:
            self.model = model
            self.base_url = "https://mock.local/v1"

    class _FakeRouter:
        endpoints = {
            "generator": _DummyEp("mock-gen"),
            "simulator": _DummyEp("mock-sim"),
            "red_team": _DummyEp("mock-red"),
            "blind_judge": _DummyEp("mock-judge"),
        }
        usage_totals = {"prompt_tokens": 100, "completion_tokens": 50, "calls": 3}

        def model_summary(self) -> dict[str, str]:
            return {k: v.model for k, v in self.endpoints.items()}

    pipe = OntologyDistillationPipeline(
        router=_FakeRouter(),  # type: ignore[arg-type]
        max_rounds=2,
        exam_profile="release",
        on_progress=lambda _m: None,
    )

    plan = StratificationPlan(
        slug="demo_iso",
        collapsed_context="CN G2B",
        jurisdiction="CN",
        operating_model="G2B",
        primary_domain_focus="core",
    )
    train_s = [
        ProbedScenario(
            scenario_id="tr_1", channel="conservation", title="Train 1", persona="Ops",
            narrative="normal train", expected_outcome="ok", split="train",
        )
    ]
    dev_s = [
        ProbedScenario(
            scenario_id="dv_1", channel="conservation", title="Dev 1", persona="Ops",
            narrative="tuning dev", expected_outcome="ok", split="dev",
        )
    ]
    sealed_scenarios = [
        ProbedScenario(
            scenario_id=f"exam_{i:02d}", channel="conservation", title=f"Sealed {i}",
            persona="Auditor", narrative=f"secret {canary} #{i}", expected_outcome="ok", split="sealed_exam",
        )
        for i in range(1, 5)
    ]
    sealed_sha = hashlib.sha256(
        json.dumps([s.model_dump() for s in sealed_scenarios], ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    sealed_manifest = SealedExamManifest(
        exam_id="EXAM-ISO", exam_profile="release", author_model="mock-judge",
        exam_sha256=sealed_sha, scenarios=sealed_scenarios,
    )

    pipe.stratifier.stratify = lambda _spec: plan  # type: ignore[method-assign]
    pipe.prober.probe_all = lambda _spec, _plan, per_channel_count=3: (  # type: ignore[method-assign]
        train_s, dev_s, [RuleCandidate(rule_id="R1", statement="r1", source_channel="conservation")]
    )
    pipe.prober.generate_sealed_exam = lambda _spec, _plan, exam_profile="quick": sealed_manifest  # type: ignore[method-assign]
    pipe.classifier.classify = lambda _plan, cands: [  # type: ignore[method-assign]
        ClassifiedRule(
            rule_id=c.rule_id, statement=c.statement, target_layer="L1_industry",
            category="hard_symbolic", q1_universal_conservation_or_law=True,
            q2_parameter_only_variation=False, q3_open_textured_discretion=False,
            target_primitive="@invariant", evidence_ref="conservation_law",
        )
        for c in cands
    ]

    from openontology.distill.compiler import evaluate_pim_gates as _eval_gates

    def _rec_compile(spec, pl, tr, rules, output_file, max_heal_attempts=6):
        compiler_seen_texts.append(json.dumps([s.model_dump() for s in tr], ensure_ascii=False))
        output_file.write_text(minimal_pim, encoding="utf-8")
        return _eval_gates(output_file, strict_warnings=True, run_falsifier=True)

    def _rec_patch(**kwargs):
        compiler_seen_texts.append(json.dumps(kwargs.get("holdout_gaps") or [], ensure_ascii=False))
        compiler_seen_texts.append(json.dumps(kwargs.get("blind_judge_notes") or [], ensure_ascii=False))
        return _eval_gates(kwargs["domain_file"], strict_warnings=True, run_falsifier=True)

    pipe.compiler.compile_initial = _rec_compile  # type: ignore[method-assign]
    pipe.compiler.patch_and_compress = _rec_patch  # type: ignore[method-assign]

    # Stage 3 dev fails (0%), Stage 4 sealed exam passes 3/4 (75% -> MUST FAIL strict 90% bar!)
    def _fake_holdout_run(_onto, scens, max_scenarios=4):
        out = []
        for idx, sc in enumerate(scens):
            if sc.split == "dev":
                out.append(
                    HoldoutExecutionResult(
                        scenario_id=sc.scenario_id, title=sc.title, entry_role="OpsRole",
                        completed_cleanly=False, status="under_specified", summary="dev gap", gap_description="dev gap",
                    )
                )
            else:
                ok_flag = idx < 3  # 3/4 = 75% (< 90% strict bar!)
                out.append(
                    HoldoutExecutionResult(
                        scenario_id=sc.scenario_id, title=sc.title, entry_role="OpsRole",
                        completed_cleanly=ok_flag, status="passed" if ok_flag else "under_specified",
                        summary="exam run",
                    )
                )
        return out

    red_call_count = {"n": 0}

    def _fake_red(_onto, _plan, count=4):
        red_call_count["n"] += 1
        # Stage 3 tuning red-team has an exploit, Stage 4 sealed red-team is 100% defended!
        is_stage4 = red_call_count["n"] >= 3
        return [
            RedTeamFinding(
                attack_id=f"ATK-{red_call_count['n']}", title="t", attacker_role="OpsRole",
                exploit_goal="g", exploited=not is_stage4, severity="NONE" if is_stage4 else "P1",
                evidence="ev", proposed_rule="" if is_stage4 else "fix it",
            )
        ]

    pipe.holdout_runner.run = _fake_holdout_run  # type: ignore[method-assign]
    pipe.red_team_runner.run_attacks = _fake_red  # type: ignore[method-assign]
    pipe.blind_judge.review = lambda **kw: BlindJudgeVerdict(  # type: ignore[method-assign]
        verdict="VETO_BACKFILL", model_used="mock-judge", p1_issues=["needs polish"]
    )
    pipe.ext_tester.run = lambda **kw: (  # type: ignore[method-assign]
        [EnterpriseStyleProfile(style_id="s1", name="Style1", description="d")],
        [
            # Real verified Gate 5 result
            __import__("openontology.distill.models", fromlist=["ExtensibilityCheckResult"]).ExtensibilityCheckResult(
                style_id="s1", name="Style1", passed=True, child_pim_gates_ok=True,
                child_tests_ok=True, seed_steps_executed=2, scenario_verified=True,
                policy_overrides_applied={"threshold": 100}, base_source_untouched=True,
            )
        ],
    )

    cert = pipe.run(
        IndustrySpec(slug="demo_iso", industry_name="隔离测试", description="desc"),
        tmp_path / "out_iso",
    )

    # 1. Sealed exam canary MUST NEVER appear in any compiler or patcher input!
    assert all(canary not in txt for txt in compiler_seen_texts), "Sealed exam leaked into compiler!"
    # 2. Certificate sealed exam SHA-256 matches Stage 1 manifest exactly
    assert cert.sealed_exam_sha256 == sealed_sha
    assert cert.sealed_exam_author_model == "mock-judge"
    # 3. Dev rate (0%) and Gate 2 sealed exam rate (75%) are cleanly separated, and 75% FAILS strict 90% bar!
    assert cert.dev_tuning_pass_rate == 0.0
    assert cert.gate2_holdout_pass_rate == 0.75
    assert cert.gate2_passed is False
    # 4. Gate 3 reads ONLY Stage 4 sealed red-team (100%), NOT Stage 3 tuning red-team!
    assert cert.gate3_red_team_defense_rate == 1.0
    assert cert.gate3_passed is True
    # 5. Unconverged release auto-downgrades to BETA_UNCONVERGED (zero human wait!)
    assert cert.release_tier == "BETA_UNCONVERGED"


def test_gate5_extensibility_requires_real_seed_and_acceptance_execution(tmp_path: Path) -> None:
    """RFC-0005 Review P0-3: Gate 5 must actually load POLICY_SEED_OVERRIDES & run ACCEPTANCE_STEPS."""
    base_file = tmp_path / "base_demo_domain.py"
    base_file.write_text(
        '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, InvariantError, Ontology, ReadContext, Service, TxContext, field, op

base_demo = Ontology("base_demo", description="测试母体")

@base_demo.entity(kind="master")
class Policy(Entity):
    policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-")
    min_limit: int = 3

@base_demo.service
class BaseSvc(Service):
    """基础服务"""
    @op(readonly=False, roles=("admin",))
    def create_policy(self, tx: TxContext, *, min_limit: int = 3) -> dict[str, str]:
        if min_limit < 1:
            raise InvariantError("min_limit >= 1", code="BAD_LIMIT")
        pid = tx.generate_id(Policy)
        tx.add(Policy(policy_id=pid, min_limit=min_limit))
        return {"policy_id": pid}
''',
        encoding="utf-8",
    )

    child_with_real_steps = '''```python
from __future__ import annotations
from openontology import InvariantError, Ontology, ReadContext, Service, op
from base_demo_domain import Policy, base_demo

child_onto = Ontology("base_demo_strict", extends=(base_demo,), description="强内控子本体")

@child_onto.invariant
def inv_strict_floor(ctx: ReadContext) -> None:
    for p in ctx.query(Policy):
        if p.min_limit < 5:
            raise InvariantError("强内控版本下限不得低于 5", code="STRICT_FLOOR")

POLICY_SEED_OVERRIDES = {"min_limit": 5}
ACCEPTANCE_STEPS = [
    {"action": "BaseSvc.create_policy", "role": "admin", "params": {"min_limit": 3}, "expect_error": True},
    {"action": "BaseSvc.create_policy", "role": "admin", "params": {"min_limit": 6}, "expect_error": False},
]
```'''

    class _FakeExtRouter:
        def complete_model(self, slot: str, schema: Any, **kwargs: Any) -> Any:
            return schema.model_validate(
                {
                    "profiles": [
                        {
                            "style_id": "strict",
                            "name": "强内控版",
                            "description": "要求下限 >= 5",
                            "policy_overrides": {"min_limit": 5},
                        }
                    ]
                }
            )

        def complete_text(self, slot: str, **kwargs: Any) -> str:
            return child_with_real_steps

    tester = ExtensibilityStressTester(_FakeExtRouter())  # type: ignore[arg-type]
    plan = StratificationPlan(
        slug="base_demo", collapsed_context="CN", jurisdiction="CN",
        operating_model="B2B", primary_domain_focus="core",
    )
    _, results = tester.run(
        base_domain_file=base_file,
        spec=IndustrySpec(slug="base_demo", industry_name="测试母体", description="desc"),
        plan=plan,
    )
    assert len(results) == 1
    assert results[0].passed is True
    assert results[0].base_source_untouched is True
    assert results[0].scenario_verified is True
    assert results[0].seed_steps_executed == 2
    assert results[0].policy_overrides_applied == {"min_limit": 5}


def test_four_channel_prober_parallel_speedup_and_deterministic_order() -> None:
    """Stage 1A parallel 4-channel probing delivers real wall-clock speedup and preserves channel order."""
    import time

    class _SlowRouter:
        def complete_model(self, slot: str, schema: Any, **kwargs: Any) -> Any:
            time.sleep(0.12)
            return schema.model_validate(
                {
                    "scenarios": [
                        {
                            "scenario_id": f"s_{i}",
                            "channel": "conservation",
                            "title": f"S{i}",
                            "persona": "Ops",
                            "narrative": "Detail",
                            "expected_outcome": "OK",
                        }
                        for i in range(3)
                    ],
                    "rule_candidates": [
                        {"rule_id": "r_1", "statement": "Inv", "source_channel": "conservation"}
                    ],
                }
            )

    prober = FourChannelProber(_SlowRouter())  # type: ignore[arg-type]
    spec = IndustrySpec(slug="speed_demo", industry_name="提速演示", description="测试")
    plan = StratificationPlan(
        slug="speed_demo",
        collapsed_context="CN",
        jurisdiction="CN",
        operating_model="B2B",
        primary_domain_focus="核心域",
    )

    t0 = time.perf_counter()
    tr1, dv1, r1 = prober.probe_all(spec, plan, per_channel_count=3, max_workers=1)
    dt_serial = time.perf_counter() - t0

    t1 = time.perf_counter()
    tr4, dv4, r4 = prober.probe_all(spec, plan, per_channel_count=3, max_workers=4)
    dt_parallel = time.perf_counter() - t1

    assert [s.channel for s in dv1] == ["conservation", "fraud_abuse", "temporal_partial", "regulatory_anchor"]
    assert [s.channel for s in dv4] == [s.channel for s in dv1]
    assert len(tr4) == len(tr1) == 8
    assert len(r4) == len(r1) == 4
    assert dt_parallel < dt_serial * 0.55, f"Expected >=1.8x speedup, got serial={dt_serial:.3f}s vs parallel={dt_parallel:.3f}s"


def test_orm_compiler_and_runtime_thread_safety_under_parallel_init() -> None:
    """Concurrent OntologyRuntime init across 8 threads must not race inside SQLAlchemy _RUNTIME_REGISTRY."""
    from concurrent.futures import ThreadPoolExecutor
    from openontology import Actor, Entity, Ontology, Role, Service, TxContext, field, op
    from openontology.runtime.engine import OntologyRuntime

    onto = Ontology("thread_safe_orm_demo")

    @onto.entity(kind="document")
    class OrderDoc(Entity):
        order_id: str = field(primary_key=True, auto_generate=True, id_prefix="ORD-")
        amount: int = field(default=10)

    @onto.role
    class Clerk(Role):
        allowed_actions = ("OrderSvc.create",)

    @onto.service
    class OrderSvc(Service):
        @op(readonly=False, roles=("Clerk", "admin"))
        def create(self, tx: TxContext, *, amount: int) -> dict:
            oid = tx.generate_id(OrderDoc)
            tx.add(OrderDoc(order_id=oid, amount=amount))
            return {"order_id": oid, "amount": amount}

    def _worker(idx: int) -> int:
        rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
        try:
            sdk = rt.osdk(Actor(actor_id=f"u:{idx}", role="Clerk"))
            res = sdk.actions.invoke("OrderSvc.create", amount=idx + 1)
            return int(res.return_value["amount"])
        finally:
            rt.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        outs = list(pool.map(_worker, range(8)))
    assert outs == [1, 2, 3, 4, 5, 6, 7, 8]


def test_stage_a_pipeline_parallel_stages_speedup(tmp_path: Path) -> None:
    """Pipeline max_workers=4 parallelizes Stage 1A+1B, Stage 3A+3B, and Stage 4A+4B cleanly."""
    import time

    valid_domain_code = '''from __future__ import annotations
from typing import ClassVar
from openontology import Entity, Ontology, Role, Service, TxContext, field, op, sop

demo_fast = Ontology("demo_fast", description="并发测试域")

@demo_fast.entity(kind="document")
class Case(Entity):
    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="C-")
    status: str = field(default="OPEN", choices=("OPEN", "DONE"), choice_labels={"OPEN": "待办", "DONE": "已结"})
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"OPEN": ("DONE",), "DONE": ()}
    __state_labels__: ClassVar[dict[str, str]] = {"OPEN": "待办", "DONE": "已结"}

@demo_fast.role
class Officer(Role):
    allowed_actions: ClassVar[tuple[str, ...]] = ("CaseSvc.open_case", "CaseSvc.finish_case")

    @sop(trigger="受理并办结案件")
    def guide(self) -> str:
        """1. 核验材料后先立案登记；2. 完成实质审查后推进办结归档。"""
        return "先立案后结案"

@demo_fast.service
class CaseSvc(Service):
    @op(readonly=False, roles=("Officer", "admin"))
    def open_case(self, tx: TxContext) -> dict:
        cid = tx.generate_id(Case)
        tx.add(Case(case_id=cid))
        return {"case_id": cid}

    @op(readonly=False, roles=("Officer", "admin"))
    def finish_case(self, tx: TxContext, *, case_id: str) -> dict:
        c = tx.require(Case, case_id)
        c.status = "DONE"
        return {"case_id": c.case_id, "status": c.status}
'''

    class _DummyRouter:
        usage_totals = {"prompt_tokens": 100, "completion_tokens": 50, "calls": 1}
        endpoints = {
            "generator": type("E", (), {"model": "mock-fast"})(),
            "simulator": type("E", (), {"model": "mock-fast"})(),
            "red_team": type("E", (), {"model": "mock-pro"})(),
            "blind_judge": type("E", (), {"model": "mock-pro"})(),
        }

        def model_summary(self) -> dict[str, str]:
            return {k: v.model for k, v in self.endpoints.items()}

    def _run_with_workers(workers: int, out_dir: Path) -> tuple[float, Any]:
        pipe = OntologyDistillationPipeline(
            router=_DummyRouter(),  # type: ignore[arg-type]
            max_rounds=1,
            max_workers=workers,
            on_progress=lambda _: None,
        )
        plan = StratificationPlan(
            slug="demo_fast", collapsed_context="CN", jurisdiction="CN",
            operating_model="B2B", primary_domain_focus="core",
        )
        sc_dev = [ProbedScenario(scenario_id="d1", channel="conservation", split="dev", title="D1", persona="P", narrative="N", expected_outcome="O")]
        sc_tr = [ProbedScenario(scenario_id="t1", channel="conservation", split="train", title="T1", persona="P", narrative="N", expected_outcome="O")]
        sc_ex = [ProbedScenario(scenario_id="e1", channel="conservation", split="sealed_exam", title="E1", persona="P", narrative="N", expected_outcome="O")]
        import hashlib, json as _json
        sha = hashlib.sha256(_json.dumps([s.model_dump() for s in sc_ex], ensure_ascii=False, sort_keys=True).encode()).hexdigest()

        pipe.stratifier.stratify = lambda spec: plan  # type: ignore[method-assign]
        def _p_all(spec, pl, *, per_channel_count=3, max_workers=4):
            time.sleep(0.10)
            return sc_tr, sc_dev, [RuleCandidate(rule_id="R1", statement="s", source_channel="conservation")]
        def _gen_ex(spec, pl, *, exam_profile="quick", exam_id="EXAM-01"):
            time.sleep(0.10)
            return SealedExamManifest(exam_id=exam_id, exam_profile=exam_profile, author_model="mock-pro", exam_sha256=sha, scenarios=sc_ex)
        pipe.prober.probe_all = _p_all  # type: ignore[method-assign]
        pipe.prober.generate_sealed_exam = _gen_ex  # type: ignore[method-assign]
        pipe.classifier.classify = lambda pl, cands: [  # type: ignore[method-assign]
            ClassifiedRule(
                rule_id="R1",
                statement="s",
                q1_universal_conservation_or_law=True,
                q2_parameter_only_variation=False,
                q3_open_textured_discretion=False,
                category="hard_symbolic",
                target_primitive="invariant",
                evidence_ref="law",
            )
        ]
        def _comp(spec, pl, tr, cr, dom_file, max_heal_attempts=6):
            dom_file.write_text(valid_domain_code, encoding="utf-8")
            return evaluate_pim_gates(dom_file, strict_warnings=True, run_falsifier=False)
        pipe.compiler.compile_initial = _comp  # type: ignore[method-assign]
        def _hold(onto, scs, *, max_scenarios=4, max_workers=4):
            time.sleep(0.10)
            return [HoldoutExecutionResult(scenario_id=s.scenario_id, title=s.title, entry_role="Officer", completed_cleanly=True, status="passed", summary="ok") for s in scs]
        def _red(onto, pl, *, count=4, max_steps_per_attack=5, max_workers=4):
            time.sleep(0.10)
            return [RedTeamFinding(attack_id="A1", title="A1", attacker_role="Officer", exploit_goal="g", exploited=False, severity="NONE", evidence="blocked")]
        pipe.holdout_runner.run = _hold  # type: ignore[method-assign]
        pipe.red_team_runner.run_attacks = _red  # type: ignore[method-assign]
        pipe.blind_judge.review = lambda **kw: BlindJudgeVerdict(verdict="SIGN_OFF", rationale="ok", model_used="mock-pro")  # type: ignore[method-assign]
        pipe.ext_tester.run = lambda **kw: (  # type: ignore[method-assign]
            [EnterpriseStyleProfile(style_id="s1", name="n1", description="d1")],
            [
                __import__("openontology.distill.models", fromlist=["ExtensibilityCheckResult"]).ExtensibilityCheckResult(
                    style_id="s1", name="n1", passed=True, child_pim_gates_ok=True, child_tests_ok=True, seed_steps_executed=2, scenario_verified=True, base_source_untouched=True
                )
            ],
        )

        t0 = time.perf_counter()
        cert = pipe.run(IndustrySpec(slug="demo_fast", industry_name="快测", description="desc"), out_dir)
        return time.perf_counter() - t0, cert

    dt1, c1 = _run_with_workers(1, tmp_path / "w1")
    dt4, c4 = _run_with_workers(4, tmp_path / "w4")
    assert c1.overall_passed and c4.overall_passed
    assert c1.sealed_exam_sha256 == c4.sealed_exam_sha256
    assert dt4 < dt1 - 0.18, f"Expected parallel Stage 1/3/4 savings >=0.18s, got w1={dt1:.3f}s vs w4={dt4:.3f}s"


def test_distill_router_max_concurrency_semaphore_caps_inflight_calls() -> None:
    """DistillLLMRouter.max_concurrency hard-caps simultaneous in-flight LLM requests across worker threads."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    from openontology.distill.llm import DistillLLMRouter, ModelEndpointConfig

    ep = ModelEndpointConfig(model="mock-chat", base_url="https://mock.local/v1", api_key="sk-test")
    router = DistillLLMRouter(
        endpoints={"generator": ep, "simulator": ep, "red_team": ep, "blind_judge": ep},
        max_concurrency=2,
    )
    active = 0
    peak = 0
    mu = threading.Lock()

    class _FakeCompletions:
        def create(self, **kwargs: Any) -> Any:
            nonlocal active, peak
            with mu:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.05)
                msg = type("Msg", (), {"content": "ok"})()
                choice = type("Choice", (), {"message": msg})()
                usage = type("Usage", (), {"prompt_tokens": 10, "completion_tokens": 5})()
                return type("Resp", (), {"choices": [choice], "usage": usage})()
            finally:
                with mu:
                    active -= 1

    fake_client = type("Client", (), {"chat": type("Chat", (), {"completions": _FakeCompletions()})()})()
    router._sync_clients["generator"] = fake_client  # type: ignore[assignment]

    with ThreadPoolExecutor(max_workers=8) as pool:
        outs = list(pool.map(lambda i: router.complete_text("generator", system="s", user=f"u{i}"), range(8)))

    assert outs == ["ok"] * 8
    assert peak <= 2, f"Expected peak in-flight <= 2, observed {peak}"
    assert router.usage_totals["calls"] == 8
    assert router.usage_totals["prompt_tokens"] == 80


def test_pipeline_splits_nested_worker_budget_and_caps_router_concurrency() -> None:
    """Nested Stage 3A+3B / 4A+4B pools must split max_workers rather than multiplying to 2*max_workers."""
    from openontology.distill.llm import DistillLLMRouter, ModelEndpointConfig

    ep = ModelEndpointConfig(model="mock-chat", base_url="https://mock.local/v1", api_key="sk-test")
    router = DistillLLMRouter(endpoints={"generator": ep, "simulator": ep, "red_team": ep, "blind_judge": ep})
    pipe = OntologyDistillationPipeline(router=router, max_workers=4, on_progress=lambda _: None)
    assert router.max_concurrency == 4
    assert pipe.holdout_runner.max_workers + pipe.red_team_runner.max_workers == 4

    router1 = DistillLLMRouter(endpoints={"generator": ep, "simulator": ep, "red_team": ep, "blind_judge": ep})
    pipe1 = OntologyDistillationPipeline(router=router1, max_workers=1, on_progress=lambda _: None)
    assert router1.max_concurrency == 1
    assert pipe1.holdout_runner.max_workers == 1
    assert pipe1.red_team_runner.max_workers == 1


def test_oo_distill_workflow_script_syntax_and_hardening_contracts(tmp_path: Path) -> None:
    """Verify distill_and_accept.py parses cleanly and enforces all 5 concurrency/snapshot/profile invariants."""
    import ast

    script_path = Path("plugins/antigravity-openontology/skills/oo-distill/scripts/distill_and_accept.py")
    src = script_path.read_text(encoding="utf-8")
    # Wrap top-level `await main()` so Python's ast.parse validates the entire workflow script
    wrapped = src.replace("\nawait main()", "\nasync def __top_level_entry__():\n    await main()\n")
    ast.parse(wrapped, filename=str(script_path))

    # Execute pure-Python definitions in an isolated namespace (without invoking top-level await main())
    ns: dict[str, Any] = {"WORKSPACES": [], "args": {}}
    exec(compile(wrapped, str(script_path), "exec"), ns)

    # 1. Browser isolation: ego-browser NEVER runs concurrently; multi-industry auto-switches to isolated Playwright
    assert ns["_resolve_browser_execution"]({}, 1) == ("ego-browser", 1)
    assert ns["_resolve_browser_execution"]({}, 4) == ("playwright", 4)
    assert ns["_resolve_browser_execution"]({"browser_backend": "ego-browser", "max_browser_concurrency": 4}, 4) == (
        "ego-browser",
        1,
    )
    assert ns["_resolve_browser_execution"]({"browser_backend": "playwright", "max_browser_concurrency": 2}, 4) == (
        "playwright",
        2,
    )
    pw_rule = ns["_browser_instruction_block"]("playwright", "http://127.0.0.1:9999/")
    assert "严禁调用共享桌面 `ego-browser`" in pw_rule and "Playwright" in pw_rule

    # 2. Multi-industry Stage A worker auto-scaling prevents 4x8=32 DeepSeek 429 burst
    assert ns["_resolve_stage_a_workers"]({}, 1) == 4
    assert ns["_resolve_stage_a_workers"]({}, 2) == 2
    assert ns["_resolve_stage_a_workers"]({}, 4) == 1
    assert ns["_resolve_stage_a_workers"]({"stage_a_workers": 3}, 4) == 3

    # 3. UAT profile dual-mode: 'release' default uses inherit model, 'fast' uses flash, explicit override wins
    rel = ns["_resolve_uat_profile"]({})
    assert rel["uat_profile"] == "release"
    assert rel["customer_model"] == "inherit"
    assert rel["customer_timeout_seconds"] == 1800
    assert rel["customer_idle_timeout_seconds"] == 420

    fast = ns["_resolve_uat_profile"]({"uat_profile": "fast"})
    assert fast["uat_profile"] == "fast"
    assert fast["customer_model"] == "flash"
    assert fast["customer_timeout_seconds"] == 1200
    assert fast["customer_idle_timeout_seconds"] == 300

    ovr = ns["_resolve_uat_profile"]({"uat_profile": "release", "customer_model": "flash"})
    assert ovr["customer_model"] == "flash"

    # 4. Deterministic tree hash detects real Fixer edits regardless of LLM self-report
    proj = tmp_path / "demo_proj"
    (proj / "domain").mkdir(parents=True)
    (proj / "domain" / "__pycache__").mkdir(parents=True)
    (proj / "runtime").mkdir(parents=True)
    (proj / "tests").mkdir(parents=True)
    (proj / "domain" / "d.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "domain" / "__pycache__" / "d.pyc").write_bytes(b"ignored")
    h1 = ns["_snapshot_tree_hashes"](proj)
    assert list(h1.keys()) == ["domain/d.py"]
    (proj / "domain" / "d.py").write_text("x = 2\n", encoding="utf-8")
    (proj / "tests" / "test_new.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    h2 = ns["_snapshot_tree_hashes"](proj)
    assert ns["_diff_tree_hashes"](h1, h2) == ["domain/d.py", "tests/test_new.py"]

    # 5. Ordering invariant inside _run_browser_slot: stop workbench BEFORE X-Ray and BEFORE snapshot copy!
    slot_start = src.index("async def _run_browser_slot()")
    slot_end = src.index("if browser_sem is not None:", slot_start)
    slot_src = src[slot_start:slot_end]
    stop_pos = slot_src.index("await _stop_workbench(wb_proc, wb_drain)")
    xray_pos = slot_src.index("xr = await _run_persisted_xray(")
    copy_pos = slot_src.index("shutil.copy2(f, snap_dir / f.name)")
    assert stop_pos < xray_pos < copy_pos, "Workbench MUST stop & flush SQLite before X-Ray and snapshot copy!"
    assert "and not actual_changed_files" in src
    assert '"--workers"' in src
    assert "stage_b_digest" in src


def test_distill_prompts_have_no_bidding_contamination_and_guard_catches_leaked_templates() -> None:
    """Distillation prompts must remain domain-agnostic and catch TenderProject/SealedBid leaks in non-bidding domains."""
    from openontology import Entity, Ontology, Service, field
    from openontology.distill.compiler import (
        OPENONTOLOGY_V4_DSL_SPEC,
        check_domain_template_contamination,
    )

    for forbidden in ("TenderProject", "TenderService", "SealedBid", "BidBondLedger", "BiddingPolicy"):
        assert forbidden not in OPENONTOLOGY_V4_DSL_SPEC, f"Prompt leaked {forbidden}"
    compiler_src = Path("openontology/distill/compiler.py").read_text(encoding="utf-8")
    probes_src = Path("openontology/distill/probes.py").read_text(encoding="utf-8")
    adv_src = Path("openontology/distill/adversarial.py").read_text(encoding="utf-8")
    assert "create_*`/`submit_*`/`open_*`/`score_*`/`award`/`refund`/`forfeit`" not in compiler_src
    assert "$BiddingPolicy[0]" not in adv_src
    assert "串标" not in probes_src

    fake_onto = Ontology("erp_fi_co")

    @fake_onto.entity(kind="master")
    class TenderProject(Entity):
        pid: str = field(primary_key=True)

    @fake_onto.service
    class TenderService(Service):
        pass

    leaked = check_domain_template_contamination(
        IndustrySpec(slug="erp_fi_co", industry_name="企业财务总账", description="FI/CO 统一日记账"),
        fake_onto,
    )
    assert len(leaked) == 1 and leaked[0]["gate"] == "Gate_Distill_Domain_Template_Contamination"

    # Legitimate bidding domain is still allowed!
    allowed = check_domain_template_contamination(
        IndustrySpec(slug="public_bidding", industry_name="政府采购招投标", description="公开招标"),
        fake_onto,
    )
    assert allowed == []
