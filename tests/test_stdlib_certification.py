"""Tests for Civil-Law Route-B ``oo-distill`` Certification & Tamper-Proof Stdlib Promotion."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openontology.distill import (
    BlindJudgeVerdict,
    ExtensibilityCheckResult,
    HoldoutExecutionResult,
    IndustrySpec,
    ProbedScenario,
    RedTeamFinding,
    SealedExamManifest,
    certify_existing_ontology,
)
from openontology_stdlib import default_stdlib_registry


def test_certify_existing_stdlib_pack_and_tamper_proof_promotion(tmp_path: Path) -> None:
    """Verify certify_existing_ontology runs live Gate 1 + sealed gates & rejects stale source_sha256."""
    reg = default_stdlib_registry()
    entry = reg.get("inventory_ledger")
    src_path = Path(entry.module_path)

    class _StubProber:
        def generate_sealed_exam(self, spec, plan, *, exam_profile="quick", exam_id="EXAM"):
            sc = ProbedScenario(
                scenario_id="exam_01",
                channel="conservation",
                title="库存入库调拨守恒验证",
                persona="WarehouseOperator",
                narrative="登记商品并完成入库、调拨与红字冲销",
                expected_outcome="分仓库存守恒且非负",
                split="sealed_exam",
            )
            return SealedExamManifest(
                exam_id=exam_id,
                exam_profile=exam_profile,
                author_model="stub-blind-judge",
                exam_sha256="sha256_stub_exam_001",
                scenarios=[sc],
            )

    class _StubHoldout:
        def run(self, onto, scenarios, *, max_scenarios=4):
            return [
                HoldoutExecutionResult(
                    scenario_id=s.scenario_id,
                    title=s.title,
                    entry_role="WarehouseOperator",
                    completed_cleanly=True,
                    status="passed",
                    summary="所有动作与守恒红线验证通过",
                )
                for s in scenarios[:max_scenarios]
            ]

    class _StubRedTeam:
        def run_attacks(self, onto, plan, *, count=3):
            return [
                RedTeamFinding(
                    attack_id="ATK-01",
                    title="超额出库导致负库存尝试",
                    attacker_role="WarehouseOperator",
                    exploit_goal="制造负数库存",
                    exploited=False,
                    severity="NONE",
                    evidence="被 STD_SITE_STOCK_CONSERVATION 拦截",
                )
            ]

    class _StubJudge:
        def review(self, *, domain_file, plan, holdout_results, red_team_findings):
            return BlindJudgeVerdict(
                verdict="SIGN_OFF",
                model_used="stub-blind-judge",
                rationale="5项门禁全部通过",
            )

    class _StubExt:
        def run(self, *, base_domain_file, spec, plan):
            return [], [
                ExtensibilityCheckResult(
                    style_id="cold_chain",
                    name="冷链医药仓",
                    passed=True,
                    child_pim_gates_ok=True,
                    child_tests_ok=True,
                    seed_steps_executed=3,
                    scenario_verified=True,
                    base_source_untouched=True,
                )
            ]

    dummy_router = SimpleNamespace(
        endpoints={"red_team": SimpleNamespace(model="stub-red-team")},
        usage_totals={"prompt_tokens": 100, "completion_tokens": 50},
        model_summary=lambda: {"simulator": "stub-sim", "red_team": "stub-red-team"},
    )
    cert_path = tmp_path / "inventory_ledger.certificate.json"
    cert = certify_existing_ontology(
        src_path,
        IndustrySpec(
            slug="inventory_ledger",
            industry_name="标准库存与保管台账",
            description="多仓实物库存守恒与跨组织物流交接",
            jurisdiction="GLOBAL",
            transaction_mode="B2B",
        ),
        output_certificate_path=cert_path,
        router=dummy_router,  # type: ignore[arg-type]
        prober=_StubProber(),  # type: ignore[arg-type]
        holdout_runner=_StubHoldout(),  # type: ignore[arg-type]
        red_team_runner=_StubRedTeam(),  # type: ignore[arg-type]
        blind_judge=_StubJudge(),  # type: ignore[arg-type]
        ext_tester=_StubExt(),  # type: ignore[arg-type]
    )

    assert cert.overall_passed is True
    assert cert.gate1_math_purity_passed is True
    assert cert.source_sha256 == hashlib.sha256(src_path.read_bytes()).hexdigest()
    assert cert_path.is_file()

    # Promote inventory_ledger using the emitted DistillationCertificate!
    promoted = reg.promote_with_certificate("inventory_ledger", cert_path)
    assert promoted.stability == "certified"
    assert promoted.certificate_sha256 == "sha256_stub_exam_001"

    # Tamper-proof check: stale/mismatched source_sha256 MUST be rejected!
    tampered = json.loads(cert_path.read_text(encoding="utf-8"))
    tampered["source_sha256"] = "0" * 64
    tampered_path = tmp_path / "tampered.certificate.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        reg.promote_with_certificate("inventory_ledger", tampered_path)
