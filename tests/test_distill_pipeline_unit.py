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
