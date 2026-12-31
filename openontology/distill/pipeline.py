"""RFC-0005 End-to-End Neuro-Symbolic Ontology Distillation Pipeline Orchestrator."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

from openontology.mcp.builder_tools import inspect_ontology
from openontology.runtime.loader import load_fresh_runtime_module

from .adversarial import BlindDomainJudge, HoldoutScenarioRunner, RedTeamAttackerRunner
from .compiler import PimCompiler, evaluate_pim_gates, find_ontology_in_module
from .extensibility import ExtensibilityStressTester
from .llm import DistillLLMRouter
from .models import (
    BlindJudgeVerdict,
    ClassifiedRule,
    DistillationCertificate,
    ExtensibilityCheckResult,
    HoldoutExecutionResult,
    IndustrySpec,
    ProbedScenario,
    RedTeamFinding,
    RoundTelemetry,
    RuleCandidate,
    SealedExamManifest,
    StratificationPlan,
)
from .probes import ContextStratifier, FourChannelProber, TriPartitionClassifier


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _structural_signature(domain_file: Path) -> tuple[list[str], list[str], int]:
    mod = load_fresh_runtime_module(str(domain_file))
    onto = find_ontology_in_module(mod)
    entities = sorted(e for e in onto.entities if e not in ("WorkItem", "WorkItemGroup"))
    invariants = sorted(onto.invariants.keys())
    trans_count = sum(
        len(dsts)
        for ename, ecls in onto.entities.items()
        if ename not in ("WorkItem", "WorkItemGroup")
        for dsts in (getattr(ecls, "__oo_transitions__", None) or {}).values()
    )
    return entities, invariants, trans_count


def _structural_delta(
    prev: tuple[list[str], list[str], int] | None,
    curr: tuple[list[str], list[str], int],
) -> int:
    if prev is None:
        return len(curr[0]) + len(curr[1]) + curr[2]
    ent_diff = len(set(curr[0]) ^ set(prev[0]))
    inv_diff = len(set(curr[1]) ^ set(prev[1]))
    trans_diff = abs(curr[2] - prev[2])
    return ent_diff + inv_diff + trans_diff


class OntologyDistillationPipeline:
    """Orchestrates Stage 0 -> Stage 1 -> Stage 2 -> Stage 3 adversarial loop -> Stage 4 certification."""

    def __init__(
        self,
        router: DistillLLMRouter | None = None,
        *,
        max_rounds: int = 3,
        per_channel_scenarios: int = 3,
        max_dev_eval: int = 4,
        red_team_attacks_per_round: int = 4,
        exam_profile: Literal["release", "quick"] = "quick",
        max_tokens_budget: int = 1_500_000,
        max_workers: int = 4,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.router = router or DistillLLMRouter.from_env()
        self.max_rounds = max(1, min(int(max_rounds), 4))
        self.per_channel_scenarios = max(2, int(per_channel_scenarios))
        self.max_dev_eval = max(2, int(max_dev_eval))
        self.red_team_attacks_per_round = max(2, int(red_team_attacks_per_round))
        self.exam_profile: Literal["release", "quick"] = exam_profile
        self.max_tokens_budget = max(50_000, int(max_tokens_budget))
        self.max_workers = max(1, min(int(max_workers), 8))
        self._log = on_progress or (lambda msg: print(f"[distill] {msg}", flush=True))

        # Bound total in-flight LLM requests inside the router so nested pools (Stage 1A+1B / Stage 3A+3B / Stage 4A+4B)
        # never multiply concurrency beyond `max_workers` and trigger provider 429 bursts.
        if hasattr(self.router, "set_max_concurrency") and getattr(self.router, "max_concurrency", None) is None:
            self.router.set_max_concurrency(self.max_workers)

        # Split concurrent Stage 3A+3B / Stage 4A+4B worker budgets so holdout + red_team <= max_workers
        split_holdout_workers = max(1, (self.max_workers + 1) // 2) if self.max_workers > 1 else 1
        split_red_workers = max(1, self.max_workers // 2) if self.max_workers > 1 else 1

        self.stratifier = ContextStratifier(self.router)
        self.prober = FourChannelProber(self.router, max_workers=self.max_workers)
        self.classifier = TriPartitionClassifier(self.router)
        self.compiler = PimCompiler(self.router)
        self.holdout_runner = HoldoutScenarioRunner(self.router, max_workers=split_holdout_workers)
        self.red_team_runner = RedTeamAttackerRunner(self.router, max_workers=split_red_workers)
        self.blind_judge = BlindDomainJudge(self.router)
        self.ext_tester = ExtensibilityStressTester(self.router, max_workers=min(3, self.max_workers))

    def run(self, spec: IndustrySpec, output_dir: str | Path, *, resume: bool = False) -> DistillationCertificate:
        out_root = Path(output_dir).resolve()
        domain_dir = out_root / "domain"
        tests_dir = out_root / "tests"
        docs_dir = out_root / "docs"
        seeds_dir = out_root / "seeds"
        telemetry_dir = out_root / "distill_artifacts"
        for d in (domain_dir, tests_dir, docs_dir, seeds_dir, telemetry_dir):
            d.mkdir(parents=True, exist_ok=True)
        (out_root / "__init__.py").write_text("", encoding="utf-8")
        (domain_dir / "__init__.py").write_text("", encoding="utf-8")
        domain_file = domain_dir / f"{spec.slug}_domain.py"

        # ---------------------------------------------------------------
        # Stage 0: Context Stratification & Fractal Decomposition
        # ---------------------------------------------------------------
        s0_path = telemetry_dir / "stage0_stratification.json"
        if resume and s0_path.is_file():
            self._log(f"Stage 0 [resume]: 复用已缓存语境坍缩规划 -> {s0_path.name}")
            plan = StratificationPlan.model_validate_json(s0_path.read_text(encoding="utf-8"))
        else:
            self._log(f"Stage 0: 语境坍缩与分形拆解 -> {spec.industry_name} ({spec.slug})")
            plan = self.stratifier.stratify(spec)
            s0_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")

        # ---------------------------------------------------------------
        # Stage 1: Three-Way Physical Isolation (Train / Dev / Sealed Exam)
        # Stage 1A (4 orthogonal channels) & Stage 1B (independent Sealed Exam) run concurrently!
        # ---------------------------------------------------------------
        s1_path = telemetry_dir / "stage1_probes.json"
        exam_path = telemetry_dir / "stage1_sealed_exam.json"
        need_s1a = not (resume and s1_path.is_file())
        need_s1b = not (resume and exam_path.is_file())

        def _exec_s1a() -> tuple[list[ProbedScenario], list[ProbedScenario], list[RuleCandidate]]:
            self._log(f"Stage 1A: 四通道并行正交探针采样（workers={self.max_workers}，70/30 建模集 + 调优集）")
            tr, dv, rr = self.prober.probe_all(
                spec, plan, per_channel_count=self.per_channel_scenarios
            )
            s1_path.write_text(
                json.dumps(
                    {
                        "train_scenarios": [s.model_dump() for s in tr],
                        "dev_scenarios": [s.model_dump() for s in dv],
                        "raw_rules": [r.model_dump() for r in rr],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            return tr, dv, rr

        def _exec_s1b() -> SealedExamManifest:
            self._log(f"Stage 1B: 由独立考官并行生成并哈希封存最终考卷 (profile={self.exam_profile})...")
            ex = self.prober.generate_sealed_exam(spec, plan, exam_profile=self.exam_profile)
            exam_path.write_text(ex.model_dump_json(indent=2), encoding="utf-8")
            return ex

        if need_s1a and need_s1b and self.max_workers > 1:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_a = pool.submit(_exec_s1a)
                fut_b = pool.submit(_exec_s1b)
                train_scenarios, dev_scenarios, raw_rules = fut_a.result()
                sealed_exam = fut_b.result()
        else:
            if need_s1a:
                train_scenarios, dev_scenarios, raw_rules = _exec_s1a()
            else:
                self._log(f"Stage 1 [resume]: 复用已缓存四通道探针（建模集 + 调优集） -> {s1_path.name}")
                s1_raw = json.loads(s1_path.read_text(encoding="utf-8"))
                train_scenarios = [ProbedScenario.model_validate(x) for x in s1_raw["train_scenarios"]]
                raw_dev = s1_raw.get("dev_scenarios") or s1_raw.get("holdout_scenarios") or []
                dev_scenarios = [ProbedScenario.model_validate({**x, "split": "dev"}) for x in raw_dev]
                raw_rules = [RuleCandidate.model_validate(x) for x in s1_raw["raw_rules"]]
            if need_s1b:
                sealed_exam = _exec_s1b()
            else:
                sealed_exam = SealedExamManifest.model_validate_json(exam_path.read_text(encoding="utf-8"))
                self._log(f"Stage 1B [resume]: 加载已封存考卷 ({sealed_exam.exam_id}, sha256={sealed_exam.exam_sha256[:12]})")

        # ---------------------------------------------------------------
        # Stage 2A + 2B: Q0-Q3 Classification + Initial PIM Compilation & Gate Healing
        # (Receives ONLY train_scenarios — NEVER dev_scenarios or sealed_exam!)
        # ---------------------------------------------------------------
        s2_path = telemetry_dir / "stage2_classified_rules.json"
        if resume and s2_path.is_file():
            self._log(f"Stage 2A [resume]: 复用已缓存 Q0-Q3 规则分类 -> {s2_path.name}")
            classified_rules = [ClassifiedRule.model_validate(x) for x in json.loads(s2_path.read_text(encoding="utf-8"))]
        else:
            self._log(f"Stage 2A: Q0-Q3 四步结构化规则分类（候选规则 {len(raw_rules)} 条）")
            classified_rules = self.classifier.classify(plan, raw_rules)
            s2_path.write_text(
                json.dumps([r.model_dump() for r in classified_rules], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if resume and domain_file.is_file():
            self._log(f"Stage 2B [resume]: 对已有纯 PIM 文件执行确定性门禁自愈 -> {domain_file.name}")
            gate_snap = self.compiler.heal_until_green(domain_file, max_attempts=6)
        else:
            self._log(f"Stage 2B: 编译初版纯 PIM 并运行确定性门禁自愈 -> {domain_file.name}")
            gate_snap = self.compiler.compile_initial(
                spec, plan, train_scenarios, classified_rules, domain_file, max_heal_attempts=6
            )
        if not gate_snap.passed:
            raise RuntimeError(
                f"Initial PIM compilation failed deterministic gates after healing: {gate_snap.pim_violations}"
            )

        # ---------------------------------------------------------------
        # Stage 3: Iterative Tuning Loop (Dev Scenarios + Tuning Red-Team + Blind Judge ONLY;
        # sealed_exam is PHYSICALLY EXCLUDED from Stage 3!)
        # ---------------------------------------------------------------
        rounds: list[RoundTelemetry] = []
        all_compiled_rules: list[ClassifiedRule] = list(classified_rules)
        all_tuning_red_findings: list[RedTeamFinding] = []
        prev_sig: tuple[list[str], list[str], int] | None = None
        converged = False
        last_dev_results: list[HoldoutExecutionResult] = []
        final_verdict: BlindJudgeVerdict | None = None
        budget_tripped = False

        for r_idx in range(1, self.max_rounds + 1):
            used_tokens = int(self.router.usage_totals.get("prompt_tokens", 0)) + int(
                self.router.usage_totals.get("completion_tokens", 0)
            )
            if r_idx > 1 and used_tokens >= self.max_tokens_budget:
                budget_tripped = True
                self._log(f"Stage 3 触发单包 Token 熔断预算 ({used_tokens} >= {self.max_tokens_budget})，转入 Stage 4 封存终考")
                break

            self._log(f"Stage 3 [Round {r_idx}/{self.max_rounds}]: 加载纯 PIM 并运行调优集 Dev + 调优红队 + 零源码盲审")
            mod = load_fresh_runtime_module(str(domain_file))
            onto = find_ontology_in_module(mod)
            curr_sig = _structural_signature(domain_file)
            delta = _structural_delta(prev_sig, curr_sig)

            # 3A (Dev tuning set) & 3B (Tuning OSDK Red-Team) read the same frozen PIM — run in parallel!
            if self.max_workers > 1:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_dev = pool.submit(
                        self.holdout_runner.run,
                        onto,
                        dev_scenarios,
                        max_scenarios=self.max_dev_eval,
                    )
                    fut_red = pool.submit(
                        self.red_team_runner.run_attacks,
                        onto,
                        plan,
                        count=self.red_team_attacks_per_round,
                    )
                    dev_res = fut_dev.result()
                    red_res = fut_red.result()
            else:
                dev_res = self.holdout_runner.run(onto, dev_scenarios, max_scenarios=self.max_dev_eval)
                red_res = self.red_team_runner.run_attacks(onto, plan, count=self.red_team_attacks_per_round)
            all_tuning_red_findings.extend(red_res)
            # 3C: Read-Only Blind Domain Judge (ZERO source code)
            verdict = self.blind_judge.review(
                domain_file=domain_file,
                plan=plan,
                holdout_results=dev_res,
                red_team_findings=red_res,
            )

            last_dev_results = dev_res
            final_verdict = verdict

            exploits = [f for f in red_res if f.exploited and f.severity in ("P0", "P1")]
            dev_gaps = [
                f"[{h.scenario_id}] {h.title}: {h.gap_description or h.summary}"
                for h in dev_res
                if not h.completed_cleanly
            ]
            judge_issues = list(verdict.p0_issues) + list(verdict.p1_issues)

            self._log(
                f"  Round {r_idx} 调优结果: Dev {sum(1 for h in dev_res if h.completed_cleanly)}/{len(dev_res)} 通过 | "
                f"调优红队突破 {len(exploits)}/{len(red_res)} | 盲审={verdict.verdict} | 结构漂移Δ={delta}"
            )

            round_new_candidates: list[RuleCandidate] = []
            for idx, ex in enumerate(exploits, start=1):
                if ex.proposed_rule.strip():
                    round_new_candidates.append(
                        RuleCandidate(
                            rule_id=f"R_RED_R{r_idx}_{idx:02d}",
                            statement=ex.proposed_rule,
                            source_channel="red_team_exploit",
                            source_scenario_id=ex.attack_id,
                            rationale=ex.evidence,
                        )
                    )
            for idx, iss in enumerate(judge_issues[:4], start=1):
                round_new_candidates.append(
                    RuleCandidate(
                        rule_id=f"R_JUDGE_R{r_idx}_{idx:02d}",
                        statement=iss,
                        source_channel="blind_judge",
                        rationale=verdict.rationale,
                    )
                )

            round_classified = (
                self.classifier.classify(plan, round_new_candidates) if round_new_candidates else []
            )
            all_compiled_rules.extend(round_classified)

            rt_record = RoundTelemetry(
                round_index=r_idx,
                entity_names=curr_sig[0],
                invariant_names=curr_sig[1],
                transition_count=curr_sig[2],
                marginal_structural_delta=delta,
                gate_snapshot=gate_snap,
                holdout_results=dev_res,
                red_team_findings=red_res,
                blind_verdict=verdict,
                rules_compiled_in_round=round_classified,
            )
            rounds.append(rt_record)
            (telemetry_dir / f"stage3_round_{r_idx}.json").write_text(
                rt_record.model_dump_json(indent=2), encoding="utf-8"
            )
            prev_sig = curr_sig

            if verdict.verdict == "SIGN_OFF" and not exploits and not dev_gaps:
                converged = True
                self._log(f"Stage 3 在第 {r_idx} 轮收敛放行 (SIGN_OFF)！")
                break

            if r_idx < self.max_rounds and (round_classified or dev_gaps or judge_issues):
                self._log("  -> 将调优反例与 MDL 压缩建议编译回 PIM 并重新过门禁...")
                gate_snap = self.compiler.patch_and_compress(
                    domain_file=domain_file,
                    spec=spec,
                    plan=plan,
                    new_classified_rules=round_classified,
                    holdout_gaps=dev_gaps,
                    blind_judge_notes=judge_issues,
                    mdl_notes=verdict.mdl_simplification_notes,
                    max_heal_attempts=4,
                )

        # ---------------------------------------------------------------
        # Stage 4: One-Shot Sealed Final Exam + Sealed Red-Team + Gate 5 Extensibility
        # (ZERO feedback to compiler from this point onward!)
        # ---------------------------------------------------------------
        final_gate = evaluate_pim_gates(domain_file, strict_warnings=True, run_falsifier=True)
        final_mod = load_fresh_runtime_module(str(domain_file))
        final_onto = find_ontology_in_module(final_mod)

        # Verify sealed exam hash integrity before running
        recomputed_exam_sha = hashlib.sha256(
            json.dumps([s.model_dump() for s in sealed_exam.scenarios], ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        if recomputed_exam_sha != sealed_exam.exam_sha256:
            raise RuntimeError("Sealed exam integrity check failed: SHA-256 mismatch!")

        self._log(
            f"Stage 4A+4B: 并行执行一次性封存考卷（{len(sealed_exam.scenarios)} 题）与终考红队（workers={self.max_workers}，永不回灌编译器）..."
        )
        if self.max_workers > 1:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_ex = pool.submit(
                    self.holdout_runner.run,
                    final_onto,
                    sealed_exam.scenarios,
                    max_scenarios=len(sealed_exam.scenarios),
                )
                fut_rd = pool.submit(
                    self.red_team_runner.run_attacks,
                    final_onto,
                    plan,
                    count=self.red_team_attacks_per_round,
                )
                sealed_exam_results = fut_ex.result()
                sealed_red_results = fut_rd.result()
        else:
            sealed_exam_results = self.holdout_runner.run(
                final_onto, sealed_exam.scenarios, max_scenarios=len(sealed_exam.scenarios)
            )
            sealed_red_results = self.red_team_runner.run_attacks(
                final_onto, plan, count=self.red_team_attacks_per_round
            )
        (telemetry_dir / "stage4_sealed_exam_results.json").write_text(
            json.dumps([r.model_dump() for r in sealed_exam_results], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (telemetry_dir / "stage4_sealed_red_team_results.json").write_text(
            json.dumps([r.model_dump() for r in sealed_red_results], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        self._log("Stage 4C: 并行执行 Gate 5「三风格虚拟企业继承 + 真实 Policy 种子与验收剧本压测」...")
        ext_profiles, ext_results = self.ext_tester.run(
            base_domain_file=domain_file, spec=spec, plan=plan
        )

        # Compute 5 certificate gates strictly from Stage 4 sealed evaluations (zero data leakage!)
        gate1_ok = final_gate.passed
        dev_rate = (
            sum(1 for h in last_dev_results if h.completed_cleanly) / len(last_dev_results)
            if last_dev_results
            else 0.0
        )
        sealed_exam_passed = sum(1 for h in sealed_exam_results if h.completed_cleanly)
        sealed_exam_total = len(sealed_exam_results)
        exam_rate = sealed_exam_passed / sealed_exam_total if sealed_exam_total else 0.0
        # Unified strict 90% threshold (no 75% fudge factor!)
        gate2_ok = sealed_exam_total > 0 and exam_rate >= 0.90

        red_defended = sum(1 for r in sealed_red_results if not (r.exploited and r.severity in ("P0", "P1")))
        red_rate = red_defended / len(sealed_red_results) if sealed_red_results else 0.0
        gate3_ok = bool(sealed_red_results) and red_rate >= 1.0

        gate4_ok = len(final_gate.eav_violations) == 0 and final_gate.entity_count <= 20
        gate5_ok = bool(ext_results) and all(r.passed and r.scenario_verified for r in ext_results)
        overall_ok = gate1_ok and gate2_ok and gate3_ok and gate4_ok and gate5_ok

        release_tier: Literal["RELEASE", "BETA_UNCONVERGED", "QUICK_EXPERIMENT"]
        if self.exam_profile == "quick":
            release_tier = "QUICK_EXPERIMENT"
        elif overall_ok and converged:
            release_tier = "RELEASE"
        else:
            release_tier = "BETA_UNCONVERGED"

        notes: list[str] = []
        if self.exam_profile == "quick":
            notes.append("本次使用 quick 快速实验档封存考卷，正式入库请以 --exam-profile release 运行")
        if not gate2_ok:
            notes.append(f"封存考卷通过率为 {exam_rate:.0%}（统一硬门槛 ≥90%）；未过考题已归档至 known_extension_points.md，严禁针对原考卷回头修补")
        if budget_tripped:
            notes.append(f"触发单包 Token 熔断上限 ({self.max_tokens_budget})，自动降级进入终考")
        if not converged:
            notes.append(f"未在 {self.max_rounds} 轮内收敛，按单包零人工原则自动降级签发 {release_tier}")

        hard_evidence = [
            {
                "rule_id": r.rule_id,
                "target_layer": r.target_layer,
                "evidence_ref": r.evidence_ref,
                "statement": r.statement[:160],
            }
            for r in all_compiled_rules
            if r.category == "hard_symbolic"
        ]
        red_model_name = (
            self.router.endpoints["red_team"].model
            if hasattr(self.router, "endpoints") and "red_team" in self.router.endpoints
            else "unknown"
        )

        cert = DistillationCertificate(
            archetype_slug=spec.slug,
            industry_name=spec.industry_name,
            exam_profile=self.exam_profile,
            release_tier=release_tier,
            generated_at_utc=datetime.now(timezone.utc).isoformat(),
            source_sha256=_sha256_file(domain_file),
            models_used=self.router.model_summary(),
            sealed_exam_sha256=sealed_exam.exam_sha256,
            sealed_exam_author_model=sealed_exam.author_model,
            sealed_red_team_author_model=red_model_name,
            sealed_exam_total=sealed_exam_total,
            sealed_exam_passed=sealed_exam_passed,
            rounds_executed=len(rounds),
            converged=converged,
            overall_passed=overall_ok,
            gate1_math_purity_passed=gate1_ok,
            dev_tuning_pass_rate=round(dev_rate, 4),
            gate2_holdout_pass_rate=round(exam_rate, 4),
            gate2_passed=gate2_ok,
            gate3_red_team_defense_rate=round(red_rate, 4),
            gate3_passed=gate3_ok,
            gate4_cognitive_load_passed=gate4_ok,
            gate5_extensibility_passed=gate5_ok,
            extensibility_results=ext_results,
            hard_rule_evidence=hard_evidence,
            final_blind_verdict=final_verdict,
            token_usage=dict(self.router.usage_totals),
            notes=notes,
        )

        self._emit_package_artifacts(
            out_root=out_root,
            domain_file=domain_file,
            spec=spec,
            plan=plan,
            all_rules=all_compiled_rules,
            holdout_results=sealed_exam_results,
            red_findings=all_tuning_red_findings + sealed_red_results,
            ext_profiles=ext_profiles,
            cert=cert,
        )
        self._log(
            f"蒸馏完成！tier={release_tier} overall_passed={cert.overall_passed} | "
            f"G1={gate1_ok} G2(封存考卷)={exam_rate:.0%} G3(封存红队)={red_rate:.0%} G4={gate4_ok} G5={gate5_ok} | "
            f"产物目录: {out_root}"
        )
        return cert

    def _emit_package_artifacts(
        self,
        *,
        out_root: Path,
        domain_file: Path,
        spec: IndustrySpec,
        plan: StratificationPlan,
        all_rules: Sequence[ClassifiedRule],
        holdout_results: Sequence[HoldoutExecutionResult],
        red_findings: Sequence[RedTeamFinding],
        ext_profiles: Sequence[Any],
        cert: DistillationCertificate,
    ) -> None:
        # 1. certificate.json
        (out_root / "certificate.json").write_text(cert.model_dump_json(indent=2), encoding="utf-8")

        # 2. manifest.yaml (clean zero-dep YAML serialization)
        manifest_lines = [
            f"archetype_slug: {spec.slug}",
            f"industry_name: {json.dumps(spec.industry_name, ensure_ascii=False)}",
            f"version: {cert.version}",
            f"jurisdiction: {plan.jurisdiction}",
            f"operating_model: {json.dumps(plan.operating_model, ensure_ascii=False)}",
            f"primary_domain_focus: {json.dumps(plan.primary_domain_focus, ensure_ascii=False)}",
            f"domain_entry: domain/{domain_file.name}",
            f"source_sha256: {cert.source_sha256}",
            "recommended_l0_patterns:",
            *[f"  - {json.dumps(p, ensure_ascii=False)}" for p in plan.recommended_l0_patterns],
            "external_service_contracts:",
            *[f"  - {json.dumps(s, ensure_ascii=False)}" for s in plan.external_service_contracts],
            "external_agent_contracts:",
            *[f"  - {json.dumps(a, ensure_ascii=False)}" for a in plan.external_agent_contracts],
        ]
        (out_root / "manifest.yaml").write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

        # 3. seeds/default_policies.json
        policy_seeds = [
            {
                "rule_id": r.rule_id,
                "statement": r.statement,
                "default_parameter_hint": r.default_parameter_hint,
            }
            for r in all_rules
            if r.category == "policy_entity"
        ]
        (out_root / "seeds" / "default_policies.json").write_text(
            json.dumps(policy_seeds, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 4. docs/blueprint_views.md (deterministic Mermaid projection!)
        inspected = inspect_ontology(str(domain_file))
        mermaid_map = inspected.get("mermaid") or {}
        bp_lines = [
            f"# {spec.industry_name}（`{spec.slug}`）确定性业务蓝图",
            "",
            f"> 由 OpenOntology v4 内核确定性投影生成（SHA-256: `{cert.source_sha256[:16]}`）。",
            "",
        ]
        for view_key, view_val in mermaid_map.items():
            if isinstance(view_val, str) and view_val.strip():
                bp_lines.extend([f"## 视图：`{view_key}`", "", "```mermaid", view_val.strip(), "```", ""])
            elif isinstance(view_val, dict):
                for sub_k, sub_v in view_val.items():
                    if isinstance(sub_v, str) and sub_v.strip():
                        bp_lines.extend(
                            [f"## 视图：`{view_key}.{sub_k}`", "", "```mermaid", sub_v.strip(), "```", ""]
                        )
        (out_root / "docs" / "blueprint_views.md").write_text("\n".join(bp_lines), encoding="utf-8")

        # 5. docs/known_extension_points.md (Slice ③ Diff-Elicitation Checklist)
        ext_lines = [
            f"# {spec.industry_name}（`{spec.slug}`）切片 ③ 企业私有变异点与差异访谈清单",
            "",
            "## 1. 参数化策略实体（可直接通过修改 `Policy` 种子数据定制，无需改码）",
            "",
        ]
        for p in policy_seeds:
            ext_lines.append(f"- **{p['rule_id']}**：{p['statement']}（行业参考默认：`{p['default_parameter_hint']}`）")
        ext_lines.extend(["", "## 2. 联结裁量区（可通过组织专属 `@sop` 或受治理文档定制）", ""])
        for r in all_rules:
            if r.category == "connectionist_sop":
                ext_lines.append(f"- **{r.rule_id}**：{r.statement}")
        ext_lines.extend(["", "## 3. 已验证的三类差异化企业扩展画像（Gate 5）", ""])
        for ep in ext_profiles:
            ext_lines.append(f"- **{ep.name}**（`{ep.style_id}`）：{ep.description}")
        unsolved_gaps = [h for h in holdout_results if not h.completed_cleanly]
        if unsolved_gaps:
            ext_lines.extend(["", "## 4. Hold-out 未闭环边缘项（留待具体企业按需扩展）", ""])
            for h in unsolved_gaps:
                ext_lines.append(f"- **{h.scenario_id} {h.title}**：{h.gap_description or h.summary}")
        (out_root / "docs" / "known_extension_points.md").write_text("\n".join(ext_lines) + "\n", encoding="utf-8")

        # 6. Permanent deterministic domain & adversarial regression tests (zero LLM cost!)
        test_code = f'''"""Auto-generated deterministic contract & adversarial regression suite for {spec.slug}."""

from __future__ import annotations

from pathlib import Path

from openontology.distill.compiler import evaluate_pim_gates
from openontology.runtime.engine import OntologyRuntime
from openontology.runtime.falsifier import DifferentialFalsifier
from openontology.runtime.loader import load_fresh_runtime_module
from openontology.mcp.builder_tools import _find_ontology

DOMAIN_FILE = Path(__file__).resolve().parent.parent / "domain" / {domain_file.name!r}


def test_pim_gates_and_anti_eav_clean() -> None:
    snap = evaluate_pim_gates(DOMAIN_FILE, strict_warnings=True, run_falsifier=True)
    assert snap.pim_gate_ok, f"PIM violations: {{snap.pim_violations}}"
    assert not snap.eav_violations, f"EAV violations: {{snap.eav_violations}}"
    assert snap.adversarial_escapes == 0
    assert snap.dirty_external_writes == 0
    assert snap.passed


def test_differential_falsifier_zero_unauthorized_escapes() -> None:
    mod = load_fresh_runtime_module(str(DOMAIN_FILE))
    onto = _find_ontology(mod)
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    rep = DifferentialFalsifier(max_bfs_waves=2, max_bfs_steps=25).evaluate(
        rt, run_bfs_exploration=True, run_adversarial=True
    )
    assert rep.adversarial_escapes == 0
    assert rep.dirty_external_writes == 0
    assert not [ce for ce in rep.counterexamples if ce.severity == "P0"]
'''
        (out_root / "tests" / "test_domain_contracts.py").write_text(test_code, encoding="utf-8")

        red_summary_md = [
            f"# {spec.industry_name} 红队攻防记录（全轮次共 {len(red_findings)} 次攻击）",
            "",
        ]
        for rf in red_findings:
            flag = "⚠️ 突破（已触发回炉加固）" if rf.exploited else "✅ 拦截"
            red_summary_md.append(f"- **{rf.attack_id} {rf.title}** [{flag} / {rf.severity}]：{rf.evidence}")
        (out_root / "docs" / "red_team_log.md").write_text("\n".join(red_summary_md) + "\n", encoding="utf-8")


def certify_existing_ontology(
    domain_file: str | Path,
    spec: IndustrySpec,
    *,
    output_certificate_path: str | Path | None = None,
    router: DistillLLMRouter | None = None,
    exam_profile: Literal["release", "quick"] = "quick",
    red_team_attacks: int = 3,
    on_progress: Callable[[str], None] | None = None,
    prober: FourChannelProber | None = None,
    holdout_runner: HoldoutScenarioRunner | None = None,
    red_team_runner: RedTeamAttackerRunner | None = None,
    blind_judge: BlindDomainJudge | None = None,
    ext_tester: ExtensibilityStressTester | None = None,
) -> DistillationCertificate:
    """Certify a hand-authored pure-PIM ontology (e.g., ``openontology_stdlib`` Civil-Code pack)
    through all 5 ``oo-distill`` Stage-4 quality gates WITHOUT mutating a single byte of source.

    Runs:
    * Gate 1: Static PIM purity, zero warnings, Anti-EAV & DifferentialFalsifier
    * Gate 2: One-shot SHA-256-locked Sealed Final Exam inside ``BrainSimulator`` (>=90% pass)
    * Gate 3: One-shot Sealed OSDK Commercial Red-Team (0 P0/P1 exploits)
    * Gate 4: Cognitive load / Anti-EAV ceiling (<=20 entities, 0 EAV violations)
    * Gate 5: 3-Style Enterprise ``extends`` Stress Test with live OSDK seed/acceptance steps
    """
    log = on_progress or (lambda msg: print(f"[certify] {msg}", flush=True))
    src_path = Path(domain_file).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Domain file not found: {src_path}")
    before_sha = _sha256_file(src_path)

    eff_router = router or DistillLLMRouter.from_env()
    eff_prober = prober or FourChannelProber(eff_router)
    eff_holdout = holdout_runner or HoldoutScenarioRunner(eff_router)
    eff_red = red_team_runner or RedTeamAttackerRunner(eff_router)
    eff_judge = blind_judge or BlindDomainJudge(eff_router)
    eff_ext = ext_tester or ExtensibilityStressTester(eff_router)

    log(f"Gate 1: 静态纯 PIM 门禁 + 差分证伪检查 -> {src_path.name}")
    final_gate = evaluate_pim_gates(src_path, strict_warnings=True, run_falsifier=True)
    mod = load_fresh_runtime_module(str(src_path))
    onto = find_ontology_in_module(mod)
    desc = onto.describe()

    plan = StratificationPlan(
        slug=spec.slug,
        collapsed_context=spec.description or desc.get("description", spec.industry_name),
        jurisdiction=spec.jurisdiction,
        operating_model=spec.transaction_mode,
        primary_domain_focus=spec.industry_name,
        external_service_contracts=sorted((desc.get("service_interfaces") or {}).keys()),
        external_agent_contracts=sorted((desc.get("agent_interfaces") or {}).keys()),
        internal_roles=sorted((desc.get("roles") or {}).keys()),
    )

    log(f"Gate 2: 生成并执行一次性封存考卷 (profile={exam_profile})...")
    sealed_exam = eff_prober.generate_sealed_exam(spec, plan, exam_profile=exam_profile, exam_id=f"STDLIB-{spec.slug.upper()}")
    sealed_exam_results = eff_holdout.run(onto, sealed_exam.scenarios, max_scenarios=len(sealed_exam.scenarios))

    log(f"Gate 3: 执行一次性封存 OSDK 红队攻防 ({red_team_attacks} 轮)...")
    sealed_red_results = eff_red.run_attacks(onto, plan, count=red_team_attacks)

    log("Gate 4/盲审: 执行零源码独立盲区裁判复核...")
    blind_verdict = eff_judge.review(
        domain_file=src_path,
        plan=plan,
        holdout_results=sealed_exam_results,
        red_team_findings=sealed_red_results,
    )

    log("Gate 5: 执行三风格企业 extends 继承扩展与实盘种子压测...")
    _, ext_results = eff_ext.run(base_domain_file=src_path, spec=spec, plan=plan)

    after_sha = _sha256_file(src_path)
    if after_sha != before_sha:
        raise RuntimeError(f"Certification mutated source file {src_path}: {before_sha} != {after_sha}")

    gate1_ok = final_gate.passed
    sealed_exam_passed = sum(1 for h in sealed_exam_results if h.completed_cleanly)
    sealed_exam_total = len(sealed_exam_results)
    exam_rate = sealed_exam_passed / sealed_exam_total if sealed_exam_total else 0.0
    gate2_ok = sealed_exam_total > 0 and exam_rate >= 0.90

    red_defended = sum(1 for r in sealed_red_results if not (r.exploited and r.severity in ("P0", "P1")))
    red_rate = red_defended / len(sealed_red_results) if sealed_red_results else 0.0
    gate3_ok = bool(sealed_red_results) and red_rate >= 1.0

    gate4_ok = len(final_gate.eav_violations) == 0 and final_gate.entity_count <= 20
    gate5_ok = bool(ext_results) and all(r.passed and r.scenario_verified for r in ext_results)
    overall_ok = gate1_ok and gate2_ok and gate3_ok and gate4_ok and gate5_ok

    release_tier: Literal["RELEASE", "BETA_UNCONVERGED", "QUICK_EXPERIMENT"]
    if overall_ok and exam_profile == "release":
        release_tier = "RELEASE"
    elif overall_ok:
        release_tier = "QUICK_EXPERIMENT"
    else:
        release_tier = "BETA_UNCONVERGED"

    red_model_name = (
        eff_router.endpoints["red_team"].model
        if hasattr(eff_router, "endpoints") and "red_team" in eff_router.endpoints
        else "unknown"
    )
    cert = DistillationCertificate(
        archetype_slug=spec.slug,
        industry_name=spec.industry_name,
        exam_profile=exam_profile,
        release_tier=release_tier,
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        source_sha256=before_sha,
        models_used=eff_router.model_summary() if hasattr(eff_router, "model_summary") else {},
        sealed_exam_sha256=sealed_exam.exam_sha256,
        sealed_exam_author_model=sealed_exam.author_model,
        sealed_red_team_author_model=red_model_name,
        sealed_exam_total=sealed_exam_total,
        sealed_exam_passed=sealed_exam_passed,
        rounds_executed=1,
        converged=overall_ok and blind_verdict.verdict == "SIGN_OFF",
        overall_passed=overall_ok,
        gate1_math_purity_passed=gate1_ok,
        dev_tuning_pass_rate=round(exam_rate, 4),
        gate2_holdout_pass_rate=round(exam_rate, 4),
        gate2_passed=gate2_ok,
        gate3_red_team_defense_rate=round(red_rate, 4),
        gate3_passed=gate3_ok,
        gate4_cognitive_load_passed=gate4_ok,
        gate5_extensibility_passed=gate5_ok,
        extensibility_results=ext_results,
        final_blind_verdict=blind_verdict,
        token_usage=dict(getattr(eff_router, "usage_totals", {})),
        notes=[f"Civil-Law Route-B certification executed directly on {src_path.name} without code regeneration."],
    )

    if output_certificate_path is not None:
        out_p = Path(output_certificate_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(cert.model_dump_json(indent=2), encoding="utf-8")

    log(
        f"认证完成！overall_passed={cert.overall_passed} tier={cert.release_tier} | "
        f"G1={gate1_ok} G2={exam_rate:.0%} ({sealed_exam_passed}/{sealed_exam_total}) "
        f"G3={red_rate:.0%} G4={gate4_ok} G5={gate5_ok} Blind={blind_verdict.verdict}"
    )
    return cert
