"""中国税务征管与数电票机构：企业运行态装配、标准水平协议零信任联邦互操作、双世界对账与 M0 卡片回归测试。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from examples.cn_tax_authority.domain import cn_tax_authority_domain as dom
from examples.cn_tax_authority.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import (
    GovernanceViolationError,
    InvariantError,
    PermissionDeniedError,
)
from openontology.federation import (
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
    PROTO_FISCAL_V1,
)
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    ClearingHouseProtocol,
    FiscalDisbursementDTO,
    TaxRemittanceDTO,
)
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_tax_authority_runtime.py"
BUREAU_RLS = {"tax_bureau_org": dom.DEFAULT_TAX_BUREAU_ORG}


def _actor(role: str, actor_id: str) -> Actor:
    return Actor(actor_id=actor_id, role=role, rls_tags=BUREAU_RLS)


def test_runtime_wiring_outbox_relay_and_persisted_dual_world_reconciliation(tmp_path: Path) -> None:
    """校验静态接线、纯中文实名人员、全生命周期清算外发、Post-Commit 档案鉴定中继与持久化双世界 CORROBORATED 对账。"""
    # 1) 静态接线门禁 verify_wiring 全绿（在独立子进程中执行，避免污染主进程 SQLAlchemy 多态映射表）
    wiring_proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_wiring; "
                "print(json.dumps(verify_wiring(sys.argv[1]), ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    wiring = json.loads(wiring_proc.stdout.strip().splitlines()[-1])
    assert wiring["m0_persistence_compatible"] is True
    assert wiring["adapter_state_dir_supported"] is True

    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 2) 验证全部 6 个内部岗位与 3 名实名特邀专家均为纯中文显示名（零英文字母泄露）
        expected_actors = (
            "human:tax_registry_zhao",
            "human:tax_invoice_qian",
            "human:tax_filing_sun",
            "human:tax_archive_li",
            "human:tax_audit_wu",
            "human:tax_legal_zheng",
            "organ:tax_advisor_chen",
            "organ:tax_advisor_zhou",
            "organ:tax_advisor_liu",
            "organ:taxpayer_clerk_chen",
            "organ:taxpayer_clerk_lin",
        )
        for aid in expected_actors:
            rec = rt.actors.get(aid)
            assert rec is not None, f"Missing actor {aid}"
            assert not re.search(r"[A-Za-z]", rec.display_name), f"English leaked in display_name: {rec.display_name}"
            assert rec.rls_tags.get("tax_bureau_org") == dom.DEFAULT_TAX_BUREAU_ORG

        reg = rt.osdk(_actor("TaxRegistryRole", "human:tax_registry_zhao"))
        inv = rt.osdk(_actor("InvoiceCreditRole", "human:tax_invoice_qian"))
        filing = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        arch = rt.osdk(_actor("ArchiveAdminRole", "human:tax_archive_li"))
        audit = rt.osdk(_actor("TaxAuditRole", "human:tax_audit_wu"))
        legal = rt.osdk(_actor("TaxLegalReviewRole", "human:tax_legal_zheng"))
        adv_chen = rt.osdk(Actor(actor_id="organ:tax_advisor_chen", role="TaxLegalAdvisorTerminal", rls_tags=BUREAU_RLS))
        adv_zhou = rt.osdk(Actor(actor_id="organ:tax_advisor_zhou", role="TaxLegalAdvisorTerminal", rls_tags=BUREAU_RLS))
        tp_clerk = rt.osdk(Actor(actor_id="organ:taxpayer_clerk_chen", role="TaxpayerTerminal", rls_tags=BUREAU_RLS))

        # 3) 验证只读外部协议接口：工商存续核验（AttestationRegistryProtocol）与清算余额查询（ClearingHouseProtocol）
        st_ok = reg.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref="91110105MA00A1B23X"
        )
        assert isinstance(st_ok, AttestationStandingDTO) and st_ok.active is True
        assert st_ok.standing == "正常存续" and st_ok.issuer_org == "国家市场监督管理总局"
        st_rev = reg.call_readonly_service(
            AttestationRegistryProtocol, "verify_standing", subject_ref="91440300MA5SHELL99"
        )
        assert isinstance(st_rev, AttestationStandingDTO) and st_rev.active is False and st_rev.standing == "已吊销"
        init_bal = filing.call_readonly_service(
            ClearingHouseProtocol, "get_balance", org_id="ent_huaxia_mfg", currency="CNY"
        )
        assert Decimal(str(init_bal)) == Decimal("10000000.00")

        # 4) 跑通全生命周期：政策 -> 登记 -> 授信/开票/红冲 -> 申报入库 -> 退税拨付 -> 稽查强制划缴 -> 10年归档与中继核销销毁
        pol_id = legal.services.invoke(
            dom.TaxGovernanceService, "create_policy", name="2026年税务征管与数电票政策"
        ).return_value["policy_id"]
        legal.services.invoke(dom.TaxGovernanceService, "publish_policy", policy_id=pol_id)

        tp_id = reg.services.invoke(
            dom.TaxGovernanceService,
            "register_taxpayer",
            taxpayer_org="ent_huaxia_mfg",
            taxpayer_name="华夏精密制造有限公司",
            uscc="91110105MA00A1B23X",
            standing_verified=st_ok.active,
        ).return_value["taxpayer_id"]
        cr_id = inv.services.invoke(
            dom.TaxGovernanceService,
            "open_credit_account",
            taxpayer_id=tp_id,
            tax_period="2026-03",
            approved_limit=Decimal("1000000.00"),
        ).return_value["credit_id"]
        blue_no = inv.services.invoke(
            dom.TaxGovernanceService,
            "issue_blue_invoice",
            credit_id=cr_id,
            buyer_name="东海智能装备股份有限公司",
            buyer_uscc="91310115MA1K3P987G",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("500000.00"),
            tax_amount=Decimal("65000.00"),
        ).return_value["invoice_no"]

        # 申报 13% 增值税 65,000 元并清分入库（触发 ClearingHouseProtocol.transfer_direct）
        led_id = filing.services.invoke(
            dom.TaxGovernanceService, "open_fiscal_ledger", fiscal_year="2026"
        ).return_value["ledger_id"]
        rem_ref = filing.services.invoke(
            dom.TaxGovernanceService,
            "file_vat_return",
            ledger_id=led_id,
            taxpayer_org="ent_huaxia_mfg",
            period="2026-03",
            vat_rate=Decimal("0.13"),
            taxable_base=Decimal("500000.00"),
            tax_amount=Decimal("65000.00"),
        ).return_value["remittance_ref"]
        filing.services.invoke(dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref=rem_ref)

        # 登记并拨付留抵退税 15,000 元（触发 ClearingHouseProtocol.transfer_direct）
        disb_ref = filing.services.invoke(
            dom.TaxGovernanceService,
            "create_fiscal_disbursement",
            ledger_id=led_id,
            recipient_org="ent_huaxia_mfg",
            program_code="CN_VAT_CREDIT_REFUND",
            amount=Decimal("15000.00"),
        ).return_value["disbursement_ref"]
        filing.services.invoke(dom.TaxGovernanceService, "disburse_fiscal_transfer", disbursement_ref=disb_ref)

        # 稽查立案、处罚（投递 TaxpayerTerminal 实名签收待办）、企业办税员签收送达回证后强制划缴 30,000 元
        case_id = audit.services.invoke(
            dom.TaxGovernanceService,
            "open_audit_case",
            taxpayer_id=tp_id,
            ledger_id=led_id,
            period="2026-Q1",
            verified_tax_due=Decimal("85000.00"),
            declared_tax_paid=Decimal("65000.00"),
            internal_clue_note="内部风控模型预警：少计销项税额",
        ).return_value["case_id"]
        assess_r = audit.services.invoke(
            dom.TaxGovernanceService,
            "assess_audit_penalty",
            case_id=case_id,
            decision_no="税稽罚〔2026〕101号",
            late_fee=Decimal("0.00"),
            fine_multiplier=Decimal("0.50"),
        ).return_value
        notice_wi = assess_r["送达待办单号"]
        tp_clerk.work_items.start(notice_wi)
        tp_clerk.work_items.complete(
            notice_wi,
            resolution="企业办税员已签收税务处理处罚决定书",
            result_payload={"acknowledged": True, "event_type": "涉税文书送达通知", "remark": "已签收"},
        )
        assert audit.objects(dom.TaxAuditCase).get(case_id).notice_delivery_status == "DELIVERED"
        audit.services.invoke(
            dom.TaxGovernanceService, "enforce_audit_levy", case_id=case_id, levy_amount=Decimal("30000.00")
        )
        assert audit.objects(dom.TaxAuditCase).get(case_id).status == "SETTLED"

        # 10 年电子会计档案建档 -> 推进满 10 年 -> 陈明远实名签报（Post-Commit 中继自动核销！）-> 销毁
        arc_id = arch.services.invoke(
            dom.TaxGovernanceService,
            "archive_tax_document",
            source_doc_type="BLUE_INVOICE",
            source_doc_no=blue_no,
            taxpayer_org="ent_huaxia_mfg",
            retention_years=10,
        ).return_value["archive_id"]
        rt.clock.advance(timedelta(days=365 * 10 + 5))
        app_wi = arch.services.invoke(
            dom.TaxGovernanceService,
            "request_archive_appraisal",
            archive_id=arc_id,
            assignee_actor_id="organ:tax_advisor_chen",
        ).return_value["鉴定待办单号"]
        with pytest.raises(PermissionDeniedError):
            adv_zhou.work_items.start(app_wi)
        adv_chen.work_items.start(app_wi)
        adv_chen.work_items.complete(
            app_wi,
            resolution="满十年法定保管期同意销毁",
            result_payload={"approved": True, "retention_verified": True, "appraisal_note": "满十年且无未结案件"},
        )
        # 专家同意销毁严禁由系统自动中继代批，须停留在满期销毁鉴定中待二道防线郑清风实名核销放行！
        assert arch.objects(dom.ElectronicTaxArchive).get(arc_id).status == "APPRAISAL_PENDING"
        legal.services.invoke(dom.TaxGovernanceService, "apply_archive_appraisal_receipt", item_id=app_wi)
        arc_approved = arch.objects(dom.ElectronicTaxArchive).get(arc_id)
        assert arc_approved.status == "APPROVED_FOR_DESTROY"
        assert arc_approved.legal_approved_by == "郑清风"
        arch.services.invoke(dom.TaxGovernanceService, "destroy_electronic_archive", archive_id=arc_id)
        arc_dest = arch.objects(dom.ElectronicTaxArchive).get(arc_id)
        assert arc_dest.status == "DESTROYED"
        assert arc_dest.legal_approved_by == "郑清风"

        # 5) 核验外部独立 adapters.sqlite3 实际落账与双世界同态对账 CORROBORATED
        store = getattr(rt, "_tax_external_store")
        assert store.aggregate_snapshot() == {
            "collected_tax_count": 1,
            "collected_tax_total": "65000.00",
            "audit_levy_count": 1,
            "audit_levy_total": "30000.00",
            "disbursed_count": 1,
            "disbursed_total": "15000.00",
        }
        gw = build_gateway(rt)
        pub_res = gw.invoke_service(
            dom.PublicTaxPortal, "query_taxpayer_credit_public", uscc="91110105MA00A1B23X"
        ).result
        assert pub_res["是否查得"] is True and pub_res["纳税信用等级"] == "D"

        probe = build_reconciliation_probe(rt)
        rep = DifferentialFalsifier().evaluate(
            rt, probe=probe, run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"Falsified: {rep.counterexamples}"
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not rep.coverage.outbox_failures
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()

    # 6) 持久化 db_path 双世界 X 光对账（独立只读克隆验证）
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_differential_falsification as fn; "
                "res = fn(runtime_module=sys.argv[1], db_path=sys.argv[2], "
                "require_probe=True, run_bfs_exploration=False, run_adversarial=False); "
                "print(json.dumps(res, ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
            str(db_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    xray = json.loads(proc.stdout.strip().splitlines()[-1])
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0


def test_zero_trust_federation_public_fiscal_protocol_interop(tmp_path: Path) -> None:
    """通过 InProcessFederationBus + FederationNode(..., protocols=(PROTO_FISCAL_V1,)) 零信任实测 StdPublicFiscalService。"""
    db_file = tmp_path / "fed_tax_brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        bus = InProcessFederationBus()
        trust = FederationTrustPolicy(
            org_actor_map={
                "ent_huaxia_mfg": Actor(actor_id="fed:ent_huaxia_mfg", role="public"),
                "ent_donghai_tech": Actor(actor_id="fed:ent_donghai_tech", role="public"),
            },
            shared_secrets={
                "ent_huaxia_mfg": "sec_huaxia_2026",
                "ent_donghai_tech": "sec_donghai_2026",
            },
            require_signature=True,
        )
        node: FederationNode = bus.register_node(
            "cn_tax_authority",
            rt,
            trust_policy=trust,
            protocols=(PROTO_FISCAL_V1,),
        )
        assert node.protocols == (PROTO_FISCAL_V1,)

        # 1) 合法 13% 增值税申报（file_tax_remittance）并验证返回 TaxRemittanceDTO 且严格幂等
        filing_payload = {
            "remittance_ref": "FED-VAT-202603-001",
            "taxpayer_org": "ent_huaxia_mfg",
            "tax_type": "CN_VAT_13PCT",
            "period": "2026-03",
            "taxable_base": Decimal("200000.00"),
            "tax_amount": Decimal("26000.00"),
            "currency": "CNY",
        }
        r1 = bus.invoke_service(
            caller_org="ent_huaxia_mfg",
            target_org="cn_tax_authority",
            service_name="StdPublicFiscalService",
            operation="file_tax_remittance",
            payload=filing_payload,
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        assert r1.status == "OK", f"file_tax_remittance failed: {r1}"
        dto1 = TaxRemittanceDTO.model_validate(r1.result)
        assert dto1.remittance_ref == "FED-VAT-202603-001"
        assert dto1.tax_amount == Decimal("26000.00")
        assert dto1.status == "filed"

        # 重复提交同 remittance_ref -> 严格幂等
        r1_dup = bus.invoke_service(
            caller_org="ent_huaxia_mfg",
            target_org="cn_tax_authority",
            service_name="StdPublicFiscalService",
            operation="file_tax_remittance",
            payload=filing_payload,
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        assert r1_dup.status == "OK"
        assert TaxRemittanceDTO.model_validate(r1_dup.result) == dto1

        # 2) 标准协议入口强校验：非法定税率 5% 与价税分离不平全部硬拦截
        with pytest.raises(InvariantError) as exc_bad_rate:
            bus.invoke_service(
                caller_org="ent_huaxia_mfg",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="file_tax_remittance",
                payload={
                    "remittance_ref": "FED-VAT-BADRATE-01",
                    "taxpayer_org": "ent_huaxia_mfg",
                    "tax_type": "CN_VAT_5PCT",
                    "period": "2026-03",
                    "taxable_base": Decimal("100000.00"),
                    "tax_amount": Decimal("5000.00"),
                },
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_bad_rate.value.code == "INVALID_STATUTORY_VAT_RATE"

        with pytest.raises(InvariantError) as exc_bad_math:
            bus.invoke_service(
                caller_org="ent_huaxia_mfg",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="file_tax_remittance",
                payload={
                    "remittance_ref": "FED-VAT-BADMATH-01",
                    "taxpayer_org": "ent_huaxia_mfg",
                    "tax_type": "CN_VAT_13PCT",
                    "period": "2026-03",
                    "taxable_base": Decimal("100000.00"),
                    "tax_amount": Decimal("12000.00"),
                },
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_bad_math.value.code == "VAT_FORMULA_MISMATCH"

        # 3) 零信任越权拦截：冒名代报、冒名申领、跨企业偷窥回执、未授信组织与篡改签名
        with pytest.raises(PermissionDeniedError) as exc_spoof_tax:
            bus.invoke_service(
                caller_org="ent_huaxia_mfg",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="file_tax_remittance",
                payload={
                    "remittance_ref": "FED-VAT-SPOOF-01",
                    "taxpayer_org": "ent_donghai_tech",
                    "tax_type": "CN_VAT_13PCT",
                    "period": "2026-03",
                    "taxable_base": Decimal("10000.00"),
                    "tax_amount": Decimal("1300.00"),
                },
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_spoof_tax.value.code == "UNAUTHORIZED_TAXPAYER_FILING"

        with pytest.raises(PermissionDeniedError) as exc_peek:
            bus.invoke_service(
                caller_org="ent_donghai_tech",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="get_fiscal_receipt",
                payload={"remittance_ref": "FED-VAT-202603-001"},
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_peek.value.code == "UNAUTHORIZED_RECEIPT_ACCESS"

        with pytest.raises(GovernanceViolationError) as exc_untrusted:
            bus.invoke_service(
                caller_org="rogue_org_999",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="get_fiscal_receipt",
                payload={"remittance_ref": "FED-VAT-202603-001"},
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_untrusted.value.code == "FEDERATION_UNTRUSTED_ORG"

        bus.chaos.tamper_next_signature = True
        with pytest.raises(GovernanceViolationError) as exc_tamper:
            bus.invoke_service(
                caller_org="ent_huaxia_mfg",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="get_fiscal_receipt",
                payload={"remittance_ref": "FED-VAT-202603-001"},
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_tamper.value.code == "FEDERATION_INVALID_SIGNATURE"

        # 4) 内部纳税申报岗确认清分入库，联邦只读查询 get_fiscal_receipt 核验状态变为 collected
        filing_sdk = rt.osdk(_actor("TaxFilingRole", "human:tax_filing_sun"))
        filing_sdk.services.invoke(
            dom.TaxGovernanceService, "collect_tax_remittance", remittance_ref="FED-VAT-202603-001"
        )
        r_get = bus.invoke_service(
            caller_org="ent_huaxia_mfg",
            target_org="cn_tax_authority",
            service_name="StdPublicFiscalService",
            operation="get_fiscal_receipt",
            payload={"remittance_ref": "FED-VAT-202603-001"},
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        assert r_get.status == "OK"
        assert TaxRemittanceDTO.model_validate(r_get.result).status == "collected"

        # 5) 联邦零信任调用 request_public_transfer 申领留抵退税（幂等 + 防冒名），内部拨付后双世界对账 CORROBORATED
        with pytest.raises(PermissionDeniedError) as exc_spoof_disb:
            bus.invoke_service(
                caller_org="ent_huaxia_mfg",
                target_org="cn_tax_authority",
                service_name="StdPublicFiscalService",
                operation="request_public_transfer",
                payload={
                    "disbursement_ref": "FED-DISB-SPOOF",
                    "recipient_org": "ent_donghai_tech",
                    "program_code": "VAT_REFUND",
                    "amount": Decimal("5000.00"),
                },
                protocol_id=PROTO_FISCAL_V1.protocol_id,
            )
        assert exc_spoof_disb.value.code == "UNAUTHORIZED_RECIPIENT_CLAIM"

        disb_payload = {
            "disbursement_ref": "FED-DISB-202603-001",
            "recipient_org": "ent_huaxia_mfg",
            "program_code": "CN_VAT_CREDIT_REFUND",
            "amount": Decimal("8000.00"),
            "currency": "CNY",
        }
        d1 = bus.invoke_service(
            caller_org="ent_huaxia_mfg",
            target_org="cn_tax_authority",
            service_name="StdPublicFiscalService",
            operation="request_public_transfer",
            payload=disb_payload,
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        assert d1.status == "OK"
        disb_dto = FiscalDisbursementDTO.model_validate(d1.result)
        assert disb_dto.disbursement_ref == "FED-DISB-202603-001"
        assert disb_dto.status == "draft"
        d1_dup = bus.invoke_service(
            caller_org="ent_huaxia_mfg",
            target_org="cn_tax_authority",
            service_name="StdPublicFiscalService",
            operation="request_public_transfer",
            payload=disb_payload,
            protocol_id=PROTO_FISCAL_V1.protocol_id,
        )
        assert FiscalDisbursementDTO.model_validate(d1_dup.result) == disb_dto

        filing_sdk.services.invoke(
            dom.TaxGovernanceService, "disburse_fiscal_transfer", disbursement_ref="FED-DISB-202603-001"
        )

        # 联动 10 年档案归档红线复核
        arch_sdk = rt.osdk(_actor("ArchiveAdminRole", "human:tax_archive_li"))
        arch_sdk.services.invoke(
            dom.TaxGovernanceService,
            "archive_tax_document",
            source_doc_type="TAX_RECEIPT",
            source_doc_no="FED-VAT-202603-001",
            taxpayer_org="ent_huaxia_mfg",
            retention_years=10,
        )

        # 双世界同态对账 CORROBORATED
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=True
        )
        assert rep.verdict == "CORROBORATED", f"Federation dual-world mismatch: {rep.counterexamples}"
        assert rep.adversarial_escapes == 0
        assert not rep.coverage.outbox_failures
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()


def test_m0_workbench_cards_and_zero_arg_build_runtime(tmp_path: Path) -> None:
    """验证 M0 卡片纯中文展示、高风险二次确认门禁及零参 build_runtime() 离线隔离启动。"""
    db_file = tmp_path / "m0_tax_card.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        open_res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": "role",
                "role": "TaxRegistryRole",
                "actor_id": "human:tax_registry_zhao",
                "emit_cards": True,
            },
        )
        assert open_res["ok"], f"open_session failed: {open_res}"
        sid = open_res["data"]["session_id"]

        card = srv.call_tool("get_role_handbook", {"session_id": sid})["data"]["card"]
        lbl = card["payload"]["ontology_label"]
        assert "本体" not in lbl and len(lbl) <= 20
        ro_ops = {f"{x['service']}.{x['operation']}" for x in card["payload"]["shortcuts"]["readonly_ops"]}
        assert "AttestationRegistryProtocol.verify_standing" in ro_ops

        dereg_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "TaxGovernanceService.deregister_taxpayer", "form_only": True},
        )
        assert dereg_form["ok"]
        assert dereg_form["data"]["card"]["payload"]["requires_confirm"] is True
    finally:
        srv.session_manager.close_all()

    # 零参 build_runtime() 离线隔离冒烟验证
    rt_zero = build_runtime()
    try:
        assert rt_zero.actors.get("human:tax_legal_zheng") is not None
        assert rt_zero.actors.get("organ:tax_advisor_chen") is not None
        assert rt_zero.actors.get("organ:tax_advisor_zhou") is not None
        assert rt_zero.actors.get("organ:tax_advisor_liu") is not None
    finally:
        rt_zero.close()


def test_r1_regression_live_archive_zero_false_occ_historical_appraisal_and_chinese_cards(tmp_path: Path) -> None:
    """回归棘轮（P0 / P1-4 / P2-1 / P2-4 / P2-5）：正式库建档零假并发冲突、满期档案正反向鉴定+跨人收件箱隔离、全界面纯中文与防截断门禁。"""
    import time

    db_file = tmp_path / "r1_live_ratchet.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        def _open(**kw: object) -> tuple[str, dict]:
            r = srv.call_tool(
                "open_session",
                {
                    "runtime_module": str(RUNTIME_FILE),
                    "mode": "live",
                    "db_path": str(db_file),
                    "emit_cards": True,
                    **kw,
                },
            )
            assert r["ok"], f"open_session failed: {r}"
            return r["data"]["session_id"], r["data"]["card"]

        sid_reg, c_reg = _open(surface="role", role="TaxRegistryRole", actor_id="human:tax_registry_zhao")
        sid_inv, c_inv = _open(surface="role", role="InvoiceCreditRole", actor_id="human:tax_invoice_qian")
        sid_fil, c_fil = _open(surface="role", role="TaxFilingRole", actor_id="human:tax_filing_sun")
        sid_arc, c_arc = _open(surface="role", role="ArchiveAdminRole", actor_id="human:tax_archive_li")
        sid_aud, c_aud = _open(surface="role", role="TaxAuditRole", actor_id="human:tax_audit_wu")
        sid_leg, c_leg = _open(surface="role", role="TaxLegalReviewRole", actor_id="human:tax_legal_zheng")
        sid_liu, c_liu = _open(surface="mailbox", role="TaxLegalAdvisorTerminal", actor_id="organ:tax_advisor_liu")
        sid_zhou, c_zhou = _open(surface="mailbox", role="TaxLegalAdvisorTerminal", actor_id="organ:tax_advisor_zhou")
        sid_pub, c_pub = _open(surface="public", actor_id="external:visitor_01")

        # 1) 全界面数据范围条与快捷办理纯中文校验（零 tax_bureau_org / 零英文协议名 / 零截断表单标签）
        for card in (c_reg, c_inv, c_fil, c_arc, c_aud, c_leg, c_liu, c_zhou):
            assert card["actor"]["rls_labels"].get("tax_bureau_org") == "主管税务机关"

        reg_ro = {f"{x['service']}.{x['operation']}": x for x in c_reg["payload"]["shortcuts"]["readonly_ops"]}
        assert reg_ro["AttestationRegistryProtocol.verify_standing"]["display_label"] == "核验企业工商存续状态"
        fil_ro = {f"{x['service']}.{x['operation']}": x for x in c_fil["payload"]["shortcuts"]["readonly_ops"]}
        assert fil_ro["ClearingHouseProtocol.get_balance"]["display_label"] == "查询国库清算账户余额"

        pub_write = c_pub["payload"]["shortcuts"]["write_ops"]
        for pw in pub_write:
            head = re.split(r"[：:。，,；;\n]", str(pw["description"]))[0]
            assert not re.search(r"[A-Za-z]", head), f"English leaked in public write title: {head}"

        for aname, aspec in dom.cn_tax_authority.actions.items():
            if aspec.entity_cls is not None and issubclass(aspec.entity_cls, dom.WorkItem):
                continue
            for pname, prop in (aspec.json_schema().get("properties") or {}).items():
                desc = str(prop.get("description") or "")
                head = re.sub(r"[（(][^）)]*[）)]?", "", re.split(r"[：:。，,\n]", desc)[0]).strip()
                assert head and len(head) <= 16, f"Truncated/empty form label {aname}.{pname}: {desc!r}"
                assert not re.search(r"[A-Za-z_]{3,}", head), f"English enum in form label {aname}.{pname}: {head!r}"

        # 2) P0 核心防回归：正式库 live 模式下「预演 -> 真实时间推进 -> 携 diff_hash 正式提交」建立电子会计档案卷零虚假并发冲突！
        tp_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.register_taxpayer",
                "params": {
                    "taxpayer_org": "ENT-LIVE-001",
                    "taxpayer_name": "华东精密制造有限公司",
                    "uscc": "91310000MA1K38881X",
                    "taxpayer_type": "GENERAL",
                    "credit_grade": "B",
                },
            },
        )
        assert tp_res["ok"], tp_res
        tp_id = tp_res["data"]["result"]["return_value"]["taxpayer_id"]
        cr_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.open_credit_account",
                "params": {"taxpayer_id": tp_id, "tax_period": "2026-12", "approved_limit": "500000.00"},
            },
        )
        assert cr_res["ok"], cr_res
        cr_id = cr_res["data"]["result"]["return_value"]["credit_id"]
        blue_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_id,
                    "buyer_name": "上海振华重工股份有限公司",
                    "buyer_uscc": "91310000132200018A",
                    "vat_rate": "0.13",
                    "taxable_base": "100000.00",
                    "tax_amount": "13000.00",
                },
            },
        )
        assert blue_res["ok"], blue_res
        blue_no = blue_res["data"]["result"]["return_value"]["invoice_no"]

        # 预演当年建档 -> 等待真实墙钟推进 80ms -> 带 expected_diff_hash 提交，严禁触发 STATE_DRIFT_SINCE_DRY_RUN！
        dr_arc = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": {
                    "source_doc_type": "BLUE_INVOICE",
                    "source_doc_no": blue_no,
                    "taxpayer_org": "ENT-LIVE-001",
                    "retention_years": 10,
                },
            },
        )
        assert dr_arc["ok"], dr_arc
        dr_payload = dr_arc["data"]["card"]["payload"]
        time.sleep(0.08)
        commit_arc = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": dr_payload["params"],
                "expected_params_hash": dr_payload["params_hash"],
                "expected_diff_hash": dr_payload["diff_hash"],
            },
        )
        assert commit_arc["ok"], f"False OCC conflict recurred on live archive creation: {commit_arc}"
        cur_arc_id = commit_arc["data"]["result"]["return_value"]["archive_id"]

        # 反倒签门禁：严禁对已存在当年蓝字票倒签会计年度为 2015
        bad_backdate = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": {
                    "source_doc_type": "BLUE_INVOICE",
                    "source_doc_no": blue_no,
                    "taxpayer_org": "ENT-LIVE-001",
                    "retention_years": 10,
                    "accounting_year": "2015",
                },
            },
        )
        assert not bad_backdate["ok"]

        # 当年建档未满 10 年 -> 发起销毁鉴定硬拦截
        early_app = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.request_archive_appraisal",
                "params": {"archive_id": cur_arc_id, "assignee_actor_id": "organ:tax_advisor_liu"},
            },
        )
        assert not early_app["ok"]

        # 3) 正式库历史满期档案（2015 会计年度，已满十年法定保管期）完整正反向路径 + 刘建华/周雅琴跨人收件箱严格隔离！
        app_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_arc, "action": "TaxGovernanceService.request_archive_appraisal", "form_only": True},
        )
        assert list(app_form["data"]["card"]["payload"]["input_schema"]["properties"].keys()) == [
            "archive_id",
            "assignee_actor_id",
        ]

        hist_arc = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": {
                    "source_doc_type": "TAX_RECEIPT",
                    "source_doc_no": "HIST-2015-VAT-001",
                    "taxpayer_org": "ENT-LIVE-001",
                    "retention_years": 10,
                    "accounting_year": "2015",
                },
            },
        )
        assert hist_arc["ok"], hist_arc
        hist_arc_id = hist_arc["data"]["result"]["return_value"]["archive_id"]

        # 首次派发至刘建华 -> 验证刘建华可见待办、周雅琴严禁认领且 mine 队列为 0 -> 刘建华驳回返库！
        app1 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.request_archive_appraisal",
                "params": {"archive_id": hist_arc_id, "assignee_actor_id": "organ:tax_advisor_liu"},
            },
        )
        assert app1["ok"], app1
        wi1 = app1["data"]["result"]["return_value"]["鉴定待办单号"]

        liu_box = srv.call_tool("work_items", {"session_id": sid_liu, "op": "inbox"})["data"]["card"]["payload"]["inbox"]["items"]
        zhou_box = srv.call_tool("work_items", {"session_id": sid_zhou, "op": "inbox"})["data"]["card"]["payload"]["inbox"]["items"]
        assert any(i["item_id"] == wi1 and i["bucket"] == "mine" for i in liu_box)
        assert not any(i["bucket"] == "mine" for i in zhou_box)
        zhou_steal = srv.call_tool("work_items", {"session_id": sid_zhou, "op": "start", "item_id": wi1})
        assert not zhou_steal["ok"]

        assert srv.call_tool("work_items", {"session_id": sid_liu, "op": "start", "item_id": wi1})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_liu,
                "op": "reject",
                "item_id": wi1,
                "reason": "尚需补充历史完税证明复印件，暂退回在库续存",
                "result_payload": {"approved": False, "retention_verified": True, "appraisal_note": "暂缓销毁"},
            },
        )["ok"]
        # Post-Commit 中继自动将档案退回 ARCHIVED（在库保管中）
        arc_after_rej = srv.call_tool(
            "query_objects",
            {"session_id": sid_arc, "entity": "ElectronicTaxArchive", "where": {"archive_id": hist_arc_id}},
        )["data"]["items"][0]
        assert arc_after_rej["status"] == "ARCHIVED"

        # 再次派发至刘建华 -> 生成新编号待办 -> 刘建华鉴定通过 -> 二道防线郑清风通过纯中文下拉框实名核销放行 -> 二次确认销毁
        app2 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.request_archive_appraisal",
                "params": {"archive_id": hist_arc_id, "assignee_actor_id": "organ:tax_advisor_liu"},
            },
        )
        assert app2["ok"], app2
        wi2 = app2["data"]["result"]["return_value"]["鉴定待办单号"]
        assert wi2 != wi1
        assert srv.call_tool("work_items", {"session_id": sid_liu, "op": "start", "item_id": wi2})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_liu,
                "op": "complete",
                "item_id": wi2,
                "resolution": "已核验满十年法定保管期且无涉税争议，同意销毁",
                "result_payload": {"approved": True, "retention_verified": True, "appraisal_note": "同意合规销毁"},
            },
        )["ok"]
        # 严禁系统自动代批：必须仍为 APPRAISAL_PENDING 等待二道防线郑清风人工核销！
        arc_wait_legal = srv.call_tool(
            "query_objects",
            {"session_id": sid_arc, "entity": "ElectronicTaxArchive", "where": {"archive_id": hist_arc_id}},
        )["data"]["items"][0]
        assert arc_wait_legal["status"] == "APPRAISAL_PENDING"
        assert arc_wait_legal["legal_approved_by"] == ""

        # 核验「核销满期档案销毁鉴定回执」表单下拉框：仅列出 COMPLETED 待办 wi2，且纯中文不含英文类名！
        app_receipt_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_leg, "action": "TaxGovernanceService.apply_archive_appraisal_receipt", "form_only": True},
        )
        assert app_receipt_form["ok"], app_receipt_form
        wi_opts = app_receipt_form["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]["x-oo-options"]
        assert [o["value"] for o in wi_opts] == [wi2]
        assert hist_arc_id in wi_opts[0]["label"]
        assert "华东精密制造有限公司" in wi_opts[0]["label"]
        assert "ArchiveAdminRole" not in wi_opts[0]["label"]
        assert "TaxLegalReviewRole" not in wi_opts[0]["label"]

        # 郑清风实名核销放行 -> 台账法制审批人准确落盘「郑清风」
        apply_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_leg,
                "action": "TaxGovernanceService.apply_archive_appraisal_receipt",
                "params": {"item_id": wi2},
            },
        )
        assert apply_r["ok"], apply_r
        arc_after_ok = srv.call_tool(
            "query_objects",
            {"session_id": sid_arc, "entity": "ElectronicTaxArchive", "where": {"archive_id": hist_arc_id}},
        )["data"]["items"][0]
        assert arc_after_ok["status"] == "APPROVED_FOR_DESTROY"
        assert arc_after_ok["legal_approved_by"] == "郑清风"

        dest = srv.call_tool(
            "invoke_action",
            {"session_id": sid_arc, "action": "TaxGovernanceService.destroy_electronic_archive", "params": {"archive_id": hist_arc_id}},
        )
        assert dest["ok"], dest
        assert dest["data"]["result"]["return_value"]["status"] == "DESTROYED"
        arc_after_dest = srv.call_tool(
            "query_objects",
            {"session_id": sid_arc, "entity": "ElectronicTaxArchive", "where": {"archive_id": hist_arc_id}},
        )["data"]["items"][0]
        assert arc_after_dest["legal_approved_by"] == "郑清风"

        # 4) 核验对外公开台申报入库回执纯中文键名与中文状态、总账高危关账确认与清算外发中文标签
        led_r = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.open_fiscal_ledger", "params": {"fiscal_year": "2026"}},
        )
        assert led_r["ok"], led_r
        lid = led_r["data"]["result"]["return_value"]["ledger_id"]

        led_detail = srv.call_tool(
            "query_objects",
            {"session_id": sid_fil, "entity": "FiscalCollectionLedger", "where": {"ledger_id": lid}},
        )["data"]["card"]["payload"]
        avail = {a["action"]: a for a in led_detail["available_actions"]}
        assert "TaxGovernanceService.file_cit_return" in avail
        assert avail["TaxGovernanceService.close_fiscal_ledger"]["requires_confirm"] is True
        assert avail["TaxGovernanceService.close_fiscal_ledger"]["style"] == "danger"

        vat_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.file_vat_return",
                "params": {
                    "ledger_id": lid,
                    "taxpayer_org": "ENT-LIVE-001",
                    "period": "2026-12",
                    "vat_rate": "0.09",
                    "taxable_base": "100000.00",
                    "input_tax_credit": "4000.00",
                    "tax_amount": "5000.00",
                },
            },
        )
        assert vat_r["ok"], vat_r
        rref = vat_r["data"]["result"]["return_value"]["remittance_ref"]

        col_r = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.collect_tax_remittance", "params": {"remittance_ref": rref}},
        )
        assert col_r["ok"], col_r
        ob = col_r["data"]["card"]["payload"]["staged_outbox"][0]
        assert ob["service_label"] == "国库清算与划缴网络"
        assert ob["operation_label"] == "执行国库清算直连划缴"
        for pk in ob["params"]:
            assert ob["param_labels"].get(pk), f"Missing Chinese param label for outbox key {pk}"

        pub_rec = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "StdPublicFiscalService",
                "operation": "get_fiscal_receipt",
                "params": {"remittance_ref": rref},
            },
        )
        assert pub_rec["ok"], pub_rec
        pr_payload = pub_rec["data"]["card"]["payload"]
        for k in pr_payload["return_value"]:
            lbl = pr_payload["return_field_labels"].get(k) or ""
            assert lbl and any("\u4e00" <= ch <= "\u9fff" for ch in lbl), f"English key leaked in public receipt: {k}"
        assert pr_payload["return_choice_labels"]["status"]["collected"] == "已清分入库"
        assert pr_payload["return_choice_labels"]["tax_type"]["CN_VAT_9PCT"] == "增值税（9%）"
        assert pr_payload["return_choice_labels"]["currency"]["CNY"] == "人民币"

        # 5) 核验外部纳税人终端红字确认通知回执不再暴露英文事件名 notify_taxpayer_event
        hzq_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.submit_red_confirmation",
                "params": {
                    "blue_invoice_no": blue_no,
                    "reason_code": "02_RETURN",
                    "offset_base": "50000.00",
                    "offset_tax": "6500.00",
                },
            },
        )
        assert hzq_r["ok"], hzq_r
        hzq_no = hzq_r["data"]["result"]["return_value"]["confirm_no"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_inv, "action": "TaxGovernanceService.confirm_red_info", "params": {"confirm_no": hzq_no}},
        )["ok"]
        notices = srv.call_tool(
            "query_objects",
            {"session_id": sid_inv, "entity": "TaxAuditNoticeWorkItem", "where": {}},
        )["data"]["items"]
        assert notices and notices[0]["result_payload"]["event_type"] == "涉税文书送达通知"
    finally:
        srv.session_manager.close_all()


def test_r2_regression_m0_cards_chinese_attestation_table_column_priority_and_consistent_labels(tmp_path: Path) -> None:
    """回归棘轮（R2 P1-1 / P1-2 / P1-3 / P2-1 / P2-3）：工商核验纯中文零原始报文、三张核心宽表列序前置与税率百分比、同状态单源文案、信用等级与币种中文下拉。"""
    db_file = tmp_path / "r2_m0_ratchet.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        def _open(**kw: object) -> tuple[str, dict]:
            r = srv.call_tool(
                "open_session",
                {
                    "runtime_module": str(RUNTIME_FILE),
                    "mode": "live",
                    "db_path": str(db_file),
                    "emit_cards": True,
                    **kw,
                },
            )
            assert r["ok"], r
            return r["data"]["session_id"], r["data"]["card"]

        sid_reg, _ = _open(surface="role", role="TaxRegistryRole", actor_id="human:tax_registry_zhao")
        sid_inv, _ = _open(surface="role", role="InvoiceCreditRole", actor_id="human:tax_invoice_qian")
        sid_fil, _ = _open(surface="role", role="TaxFilingRole", actor_id="human:tax_filing_sun")
        sid_arc, _ = _open(surface="role", role="ArchiveAdminRole", actor_id="human:tax_archive_li")
        sid_leg, _ = _open(surface="role", role="TaxLegalReviewRole", actor_id="human:tax_legal_zheng")
        sid_pub, _ = _open(surface="public", actor_id="external:visitor_r2")

        # 1) 工商存续核验（已登记 / 已吊销 / 未登记）全部纯中文、零英文代码、零原始 JSON details
        for subj, exp_standing in (
            ("91110105MA00A1B23X", "正常存续"),
            ("91440300MA5SHELL99", "已吊销"),
            ("91999999MA0NOTREG0", "未查得工商登记"),
        ):
            vr = srv.call_tool(
                "call_readonly_service",
                {
                    "session_id": sid_reg,
                    "service": "AttestationRegistryProtocol",
                    "operation": "verify_standing",
                    "params": {"subject_ref": subj},
                },
            )
            assert vr["ok"], vr
            rv = vr["data"]["card"]["payload"]["return_value"]
            assert rv["standing"] == exp_standing
            assert rv["issuer_org"] == "国家市场监督管理总局"
            assert rv["details"] == {}
            assert rv["verification_note"] and not re.search(r"unregistered|good_standing|revoked|cn_aic_samr", json.dumps(rv, ensure_ascii=False))
            assert vr["data"]["card"]["payload"]["return_field_labels"]["verification_note"] == "核验结论说明"

        # 2) 「评定或修复纳税信用等级」与对外服务台「结算币种」均为纯中文标签下拉
        grade_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_reg, "action": "TaxGovernanceService.restore_credit_grade", "form_only": True},
        )
        assert grade_form["ok"], grade_form
        cg_prop = grade_form["data"]["card"]["payload"]["input_schema"]["properties"]["credit_grade"]
        assert cg_prop["x-oo-choice-labels"]["A"] == "A级优秀"
        assert cg_prop["x-oo-choice-labels"]["D"] == "D级重大失信"

        for pub_op in ("StdPublicFiscalService.file_tax_remittance", "StdPublicFiscalService.request_public_transfer"):
            pf = srv.call_tool("dry_run_action", {"session_id": sid_pub, "action": pub_op, "form_only": True})
            assert pf["ok"], pf
            ccy_prop = pf["data"]["card"]["payload"]["input_schema"]["properties"]["currency"]
            assert "CNY" in ccy_prop.get("enum", [])
            assert ccy_prop["x-oo-choice-labels"]["CNY"] == "人民币"

        # 3) 建数并校验三张核心明细宽表（纳税申报入库、电子会计档案、蓝字数电票）核心列前置与税率百分比映射
        tp_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.register_taxpayer",
                "params": {
                    "taxpayer_org": "ORG-HX-R2",
                    "taxpayer_name": "华芯精密制造股份有限公司",
                    "uscc": "91110105MA00HXR201",
                },
            },
        )["data"]["result"]["return_value"]["taxpayer_id"]
        cr_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.open_credit_account",
                "params": {"taxpayer_id": tp_id, "tax_period": "2026-12", "approved_limit": "500000.00"},
            },
        )["data"]["result"]["return_value"]["credit_id"]
        blue_no = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_id,
                    "buyer_name": "锦龙供应链贸易有限公司",
                    "buyer_uscc": "91310115MA1K3P987G",
                    "vat_rate": "0.13",
                    "taxable_base": "100000.00",
                    "tax_amount": "13000.00",
                },
            },
        )["data"]["result"]["return_value"]["invoice_no"]
        lid = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.open_fiscal_ledger", "params": {"fiscal_year": "2025"}},
        )["data"]["result"]["return_value"]["ledger_id"]
        rref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.file_vat_return",
                "params": {
                    "ledger_id": lid,
                    "taxpayer_org": "ORG-HX-R2",
                    "period": "2025-12",
                    "vat_rate": "0.13",
                    "taxable_base": "100000.00",
                    "input_tax_credit": "5000.00",
                    "tax_amount": "8000.00",
                },
            },
        )["data"]["result"]["return_value"]["remittance_ref"]
        srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.collect_tax_remittance", "params": {"remittance_ref": rref}},
        )
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": {
                    "source_doc_type": "BLUE_INVOICE",
                    "source_doc_no": blue_no,
                    "taxpayer_org": "ORG-HX-R2",
                    "retention_years": 10,
                },
            },
        )

        # 3a) 纳税申报与税款入库凭证列表：应纳税额、计税依据、进项抵扣、入库时间全部位于前 9 列内
        tax_tbl = srv.call_tool(
            "query_objects", {"session_id": sid_fil, "entity": "TaxRemittanceReceipt", "view_mode": "table"}
        )["data"]["card"]["payload"]["columns"]
        tax_names = [c["name"] for c in tax_tbl]
        for col in ("remittance_ref", "status", "taxpayer_org", "tax_type", "period", "tax_amount", "taxable_base", "input_tax_credit", "collected_at"):
            assert tax_names.index(col) < 9, f"TaxRemittanceReceipt core column {col} pushed past col 8: {tax_names}"
        vat_col = next(c for c in tax_tbl if c["name"] == "vat_rate")
        assert vat_col["choice_labels"]["0.13"] == "13%"

        # 3b) 电子会计档案保管台账列表：保管到期时间、专家鉴定、法制审批人、销毁时间全部位于前 10 列内，哈希摘要置末列
        arc_tbl = srv.call_tool(
            "query_objects", {"session_id": sid_arc, "entity": "ElectronicTaxArchive", "view_mode": "table"}
        )["data"]["card"]["payload"]["columns"]
        arc_names = [c["name"] for c in arc_tbl]
        for col in ("archive_id", "status", "source_doc_type", "source_doc_no", "taxpayer_org", "retention_years", "retention_expires_at", "appraisal_passed", "legal_approved_by", "destroyed_at"):
            assert arc_names.index(col) < 10, f"ElectronicTaxArchive core column {col} pushed past col 9: {arc_names}"
        assert arc_names[-1] == "content_digest"

        # 3c) 蓝字数电票凭证列表：税率、不含税额、税额、价税合计、已冲红全部位于前 8 列内，且税率映射为百分比
        blue_tbl = srv.call_tool(
            "query_objects", {"session_id": sid_inv, "entity": "BlueInvoice", "view_mode": "table"}
        )["data"]["card"]["payload"]["columns"]
        blue_names = [c["name"] for c in blue_tbl]
        for col in ("invoice_no", "status", "tax_period", "vat_rate", "taxable_base", "tax_amount", "total_amount", "red_offset_total"):
            assert blue_names.index(col) < 8, f"BlueInvoice core column {col} pushed past col 7: {blue_names}"
        blue_vat_col = next(c for c in blue_tbl if c["name"] == "vat_rate")
        assert blue_vat_col["choice_labels"]["0.13"] == "13%"

        # 4) 二道防线大额授信正向审批闭环：首页收件箱无 approve_credit_adjustment 英文动作码，经办/复核人纯中文姓名
        adj_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.request_credit_adjustment",
                "params": {"credit_id": cr_id, "delta_amount": "2500000.00", "reason": "大额产线扩产增信"},
            },
        )
        assert adj_r["ok"], adj_r
        adj_id = adj_r["data"]["result"]["return_value"]["order_id"]
        leg_hb = srv.call_tool("get_role_handbook", {"session_id": sid_leg})["data"]["card"]["payload"]
        assert leg_hb["inbox"]["items"]
        assert leg_hb["inbox"]["items"][0]["operation"] == "大额授信法制复核"
        assert "approve_credit_adjustment" not in json.dumps(leg_hb["inbox"]["items"], ensure_ascii=False)

        appr_r = srv.call_tool(
            "invoke_action",
            {"session_id": sid_leg, "action": "TaxGovernanceService.approve_credit_adjustment", "params": {"order_id": adj_id}},
        )
        assert appr_r["ok"], appr_r
        adj_obj = srv.call_tool(
            "query_objects", {"session_id": sid_leg, "entity": "CreditAdjustmentOrder", "where": {"order_id": adj_id}}
        )["data"]["items"][0]
        assert adj_obj["maker_actor_id"] == "钱思敏"
        assert adj_obj["reviewer_actor_id"] == "郑清风"
        assert adj_obj["status"] == "EFFECTIVE"

        # 5) 年度决算关闭征收总账：预演卡与提交卡「执行结果·状态」与「变更对比·总账状态」严格统一为「年度决算关闭」
        dr_close = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.close_fiscal_ledger", "params": {"ledger_id": lid}},
        )
        assert dr_close["ok"], dr_close
        dr_p = dr_close["data"]["card"]["payload"]
        assert dr_p["return_value"]["status"] == "年度决算关闭"
        led_diff = next(d for d in dr_p["diffs"] if d["entity_type"] == "FiscalCollectionLedger")
        assert led_diff["state_labels"]["CLOSED"] == "年度决算关闭"

        # 6) 跨实体字段中文标签零冲突校验（确保公开回执与服务结果卡绝不因字段标签冲突而露出英文字段名）
        by_key: dict[str, set[str]] = {}
        for ec in dom.cn_tax_authority.entities.values():
            for fn, fm in ec.__oo_fields__.items():
                if fn in ("status", "item_id"):
                    continue
                if fm.description:
                    by_key.setdefault(fn, set()).add(fm.description)
        collisions = {k: sorted(v) for k, v in by_key.items() if len(v) > 1}
        assert not collisions, f"Cross-entity field label collisions drop flat labels: {collisions}"
    finally:
        srv.session_manager.close_all()


def test_r3_regression_clean_error_formatting_chinese_treasury_outbox_dropdowns_and_refund_reconciliation(
    tmp_path: Path,
) -> None:
    """回归棘轮（R3 全链路验收修复）：拦截提示零双百分号/错位百分号/重复级字、国库外发队列纯中文收付款机构、授信/稽查/档案下拉含企业名且不截断尾号、退税与强制划缴双世界对账 CORROBORATED。"""
    db_file = tmp_path / "r3_m0_ratchet.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")

    def _err_msg(res: dict) -> str:
        card = res.get("card") or (res.get("data") or {}).get("card") or {}
        return str(((card.get("payload") or {}).get("error") or {}).get("message") or res.get("message") or "")

    try:
        def _open(**kw: object) -> str:
            r = srv.call_tool(
                "open_session",
                {
                    "runtime_module": str(RUNTIME_FILE),
                    "mode": "live",
                    "db_path": str(db_file),
                    "emit_cards": True,
                    **kw,
                },
            )
            assert r["ok"], r
            return r["data"]["session_id"]

        sid_reg = _open(surface="role", role="TaxRegistryRole", actor_id="human:tax_registry_zhao")
        sid_inv = _open(surface="role", role="InvoiceCreditRole", actor_id="human:tax_invoice_qian")
        sid_fil = _open(surface="role", role="TaxFilingRole", actor_id="human:tax_filing_sun")
        sid_arc = _open(surface="role", role="ArchiveAdminRole", actor_id="human:tax_archive_li")
        sid_aud = _open(surface="role", role="TaxAuditRole", actor_id="human:tax_audit_wu")
        sid_leg = _open(surface="role", role="TaxLegalReviewRole", actor_id="human:tax_legal_zheng")
        sid_liu = _open(surface="mailbox", role="TaxLegalAdvisorTerminal", actor_id="organ:tax_advisor_liu")
        sid_tp_chen = _open(surface="mailbox", role="TaxpayerTerminal", actor_id="organ:taxpayer_clerk_chen")

        # 1) 登记一般纳税人与小规模纳税人并开立授信台账，验证下拉选项包含企业名称
        tp_g = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.register_taxpayer",
                "params": {
                    "taxpayer_org": "ORG-HX-R3",
                    "taxpayer_name": "华星精密制造有限公司",
                    "uscc": "91310000MA1K3R301A",
                    "taxpayer_type": "GENERAL",
                    "credit_grade": "A",
                },
            },
        )["data"]["result"]["return_value"]["taxpayer_id"]
        tp_s = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.register_taxpayer",
                "params": {
                    "taxpayer_org": "ORG-QM-R3",
                    "taxpayer_name": "启明社区便民商贸部",
                    "uscc": "91310000MA1K3R302B",
                    "taxpayer_type": "SMALL_SCALE",
                    "credit_grade": "B",
                },
            },
        )["data"]["result"]["return_value"]["taxpayer_id"]
        cr_g = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.open_credit_account",
                "params": {"taxpayer_id": tp_g, "tax_period": "2026-12", "approved_limit": "500000.00"},
            },
        )["data"]["result"]["return_value"]["credit_id"]
        cr_s = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.open_credit_account",
                "params": {"taxpayer_id": tp_s, "tax_period": "2026-12", "approved_limit": "100000.00"},
            },
        )["data"]["result"]["return_value"]["credit_id"]

        inv_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_inv, "action": "TaxGovernanceService.issue_blue_invoice", "form_only": True},
        )
        cr_opts = {
            o["value"]: o["label"]
            for o in inv_form["data"]["card"]["payload"]["input_schema"]["properties"]["credit_id"]["x-oo-options"]
        }
        assert "华星精密制造有限公司" in cr_opts[cr_g] and "2026-12" in cr_opts[cr_g]
        assert "启明社区便民商贸部" in cr_opts[cr_s] and "2026-12" in cr_opts[cr_s]

        # 2) 四大红线拦截提示文案格式回归门禁：严禁出现 0%%、0%.17、0% 元或重复「级」字！
        err_ss = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_s,
                    "buyer_name": "晨光社区物业服务中心",
                    "buyer_uscc": "91310000MA1K77771B",
                    "vat_rate": "0.13",
                    "taxable_base": "10000.00",
                    "tax_amount": "1300.00",
                },
            },
        )
        assert not err_ss["ok"]
        m_ss = _err_msg(err_ss)
        assert "（0%/1%/3%）" in m_ss and "0%%" not in m_ss, f"Corrupted small-scale error: {m_ss}"

        err_bad_rate = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_g,
                    "buyer_name": "晨光社区物业服务中心",
                    "buyer_uscc": "91310000MA1K77771B",
                    "vat_rate": "0.17",
                    "taxable_base": "10000.00",
                    "tax_amount": "1700.00",
                },
            },
        )
        assert not err_bad_rate["ok"]
        m_rate = _err_msg(err_bad_rate)
        assert "税率 0.17" in m_rate and "0%.17" not in m_rate and "0%%" not in m_rate, f"Corrupted rate error: {m_rate}"

        bfp = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_g,
                    "buyer_name": "晨光社区物业服务中心",
                    "buyer_uscc": "91310000MA1K77771B",
                    "vat_rate": "0.13",
                    "taxable_base": "10000.00",
                    "tax_amount": "1300.00",
                },
            },
        )["data"]["result"]["return_value"]["invoice_no"]
        err_over_red = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.submit_red_confirmation",
                "params": {
                    "blue_invoice_no": bfp,
                    "reason_code": "02_RETURN",
                    "offset_base": "20000.00",
                    "offset_tax": "2600.00",
                },
            },
        )
        assert not err_over_red["ok"]
        m_red = _err_msg(err_over_red)
        assert "已开红票 0.00 元" in m_red and "0% 元" not in m_red, f"Corrupted red error: {m_red}"

        lid = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.open_fiscal_ledger", "params": {"fiscal_year": "2026"}},
        )["data"]["result"]["return_value"]["ledger_id"]
        aud_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.open_audit_case",
                "params": {
                    "taxpayer_id": tp_s,
                    "ledger_id": lid,
                    "period": "2026-Q1",
                    "verified_tax_due": "20000.00",
                    "declared_tax_paid": "10000.00",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.assess_audit_penalty",
                "params": {
                    "case_id": aud_id,
                    "decision_no": "税稽罚〔2026〕R388号",
                    "late_fee": "150.00",
                    "fine_multiplier": "0.50",
                },
            },
        )
        err_cred = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.restore_credit_grade",
                "params": {"taxpayer_id": tp_s, "credit_grade": "B"},
            },
        )
        assert not err_cred["ok"]
        m_cred = _err_msg(err_cred)
        assert "严禁恢复 A/B 级纳税信用" in m_cred and "级优秀/B级良好 级" not in m_cred, f"Corrupted credit error: {m_cred}"

        # 3) 校验复议撤销下拉含企业名，且撤销后自动恢复 B 级信用
        rev_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_leg, "action": "TaxGovernanceService.revoke_audit_decision", "form_only": True},
        )
        rev_opts = rev_form["data"]["card"]["payload"]["input_schema"]["properties"]["case_id"]["x-oo-options"]
        assert any(o["value"] == aud_id and "启明社区便民商贸部" in o["label"] for o in rev_opts)
        rev_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_leg,
                "action": "TaxGovernanceService.revoke_audit_decision",
                "params": {"case_id": aud_id, "review_reason": "复议核查确系误判，撤销处罚决定"},
            },
        )
        assert rev_res["ok"], rev_res
        tp_s_row = srv.call_tool(
            "query_objects", {"session_id": sid_reg, "entity": "TaxpayerProfile", "where": {"taxpayer_id": tp_s}}
        )["data"]["items"][0]
        assert tp_s_row["credit_grade"] == "B" and tp_s_row["unpaid_audit_balance"] == "0.00"

        # 4) 校验长凭证号满期档案鉴定回执下拉完整保留尾号 HIST-001
        arc_long = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.archive_tax_document",
                "params": {
                    "source_doc_type": "TAX_RECEIPT",
                    "source_doc_no": "TAX-2015-HIST-001",
                    "taxpayer_org": "ORG-HX-R3",
                    "retention_years": 10,
                    "accounting_year": "2015",
                },
            },
        )["data"]["result"]["return_value"]["archive_id"]
        wi_long = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_arc,
                "action": "TaxGovernanceService.request_archive_appraisal",
                "params": {"archive_id": arc_long, "assignee_actor_id": "organ:tax_advisor_liu"},
            },
        )["data"]["result"]["return_value"]["鉴定待办单号"]
        assert srv.call_tool("work_items", {"session_id": sid_liu, "op": "start", "item_id": wi_long})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_liu,
                "op": "complete",
                "item_id": wi_long,
                "resolution": "满十年同意销毁",
                "result_payload": {"approved": True, "retention_verified": True, "appraisal_note": "同意销毁"},
            },
        )["ok"]
        rcpt_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_leg, "action": "TaxGovernanceService.apply_archive_appraisal_receipt", "form_only": True},
        )
        wi_lbl = rcpt_form["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]["x-oo-options"][0]["label"]
        assert arc_long in wi_lbl and "HIST-001" in wi_lbl and "华星精密制造有限公司" in wi_lbl

        # 5) 申报入库 + 退税拨付 + 退税取消 + 强制执行分两次划缴结案：验证外发队列纯中文收付款机构（零 cn_tax_authority）与国库余额精准勾稽
        rem_g = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.file_vat_return",
                "params": {
                    "ledger_id": lid,
                    "taxpayer_org": "ORG-HX-R3",
                    "period": "2026-12",
                    "vat_rate": "0.13",
                    "taxable_base": "1000000.00",
                    "input_tax_credit": "30000.00",
                    "tax_amount": "100000.00",
                },
            },
        )["data"]["result"]["return_value"]["remittance_ref"]
        col_r = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.collect_tax_remittance", "params": {"remittance_ref": rem_g}},
        )
        assert col_r["ok"], col_r
        ob_col = col_r["data"]["card"]["payload"]["staged_outbox"][0]
        assert ob_col["params"]["to_org"] == "国家金库某省分库"
        assert "cn_tax_authority" not in json.dumps(ob_col, ensure_ascii=False)

        # 退税正向拨付 20,000 元 + 退税取消 10,000 元
        disb_cancel_ref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.create_fiscal_disbursement",
                "params": {
                    "ledger_id": lid,
                    "recipient_org": "ORG-HX-R3",
                    "program_code": "EXPORT_TAX_REFUND",
                    "amount": "10000.00",
                },
            },
        )["data"]["result"]["return_value"]["disbursement_ref"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.cancel_fiscal_disbursement", "params": {"disbursement_ref": disb_cancel_ref}},
        )["ok"]

        disb_ok_ref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.create_fiscal_disbursement",
                "params": {
                    "ledger_id": lid,
                    "recipient_org": "ORG-HX-R3",
                    "program_code": "CN_VAT_CREDIT_REFUND",
                    "amount": "20000.00",
                },
            },
        )["data"]["result"]["return_value"]["disbursement_ref"]
        disb_r = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.disburse_fiscal_transfer", "params": {"disbursement_ref": disb_ok_ref}},
        )
        assert disb_r["ok"], disb_r
        ob_disb = disb_r["data"]["card"]["payload"]["staged_outbox"][0]
        assert ob_disb["params"]["from_org"] == "国家金库某省分库"
        assert "cn_tax_authority" not in json.dumps(ob_disb, ensure_ascii=False)

        # 稽查强制执行两步追缴（ASSESSED -> ENFORCING -> SETTLED）
        aud2 = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.open_audit_case",
                "params": {
                    "taxpayer_id": tp_s,
                    "ledger_id": lid,
                    "period": "2026-Q2",
                    "verified_tax_due": "30000.00",
                    "declared_tax_paid": "20000.00",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        assess2_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.assess_audit_penalty",
                "params": {
                    "case_id": aud2,
                    "decision_no": "税稽罚〔2026〕R399号",
                    "late_fee": "200.00",
                    "fine_multiplier": "0.50",
                },
            },
        )
        assert assess2_r["ok"], assess2_r
        wi_n2 = assess2_r["data"]["result"]["return_value"]["送达待办单号"]
        assert srv.call_tool("work_items", {"session_id": sid_tp_chen, "op": "start", "item_id": wi_n2})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_tp_chen,
                "op": "complete",
                "item_id": wi_n2,
                "resolution": "企业办税员签收税务处理处罚决定书",
                "result_payload": {"acknowledged": True, "event_type": "涉税文书送达通知", "remark": "已核对签收"},
            },
        )["ok"]
        levy1 = srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.enforce_audit_levy", "params": {"case_id": aud2, "levy_amount": "5200.00"}},
        )
        assert levy1["ok"] and levy1["data"]["result"]["return_value"]["status"] == "ENFORCING"
        assert levy1["data"]["card"]["payload"]["staged_outbox"][0]["params"]["to_org"] == "国家金库某省分库"
        levy2 = srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.enforce_audit_levy", "params": {"case_id": aud2, "levy_amount": "10000.00"}},
        )
        assert levy2["ok"] and levy2["data"]["result"]["return_value"]["status"] == "SETTLED"

        # 验证国库总账净入库余额（100,000 + 15,200 - 20,000 = 95,200）与外部清算余额（50,095,200）完全一致！
        led_row = srv.call_tool(
            "query_objects", {"session_id": sid_fil, "entity": "FiscalCollectionLedger", "where": {"ledger_id": lid}}
        )["data"]["items"][0]
        assert led_row["net_treasury_balance"] == "95200.00"
        for alias in ("国家金库某省分库", "国家税务总局某省税务局", "cn_tax_authority"):
            bal_r = srv.call_tool(
                "call_readonly_service",
                {
                    "session_id": sid_fil,
                    "service": "ClearingHouseProtocol",
                    "operation": "get_balance",
                    "params": {"org_id": alias, "currency": "CNY"},
                },
            )
            assert bal_r["ok"] and Decimal(str(bal_r["data"]["card"]["payload"]["return_value"])) == Decimal("50095200.00")

        # 6) 校验清理 __oo_state_labels__ 后字段级 choice_labels 全部完整无损
        tp_cols = srv.call_tool("query_objects", {"session_id": sid_reg, "entity": "TaxpayerProfile", "view_mode": "table"})["data"]["card"]["payload"]["columns"]
        assert next(c for c in tp_cols if c["name"] == "credit_grade")["choice_labels"]["A"] == "A级优秀"
        blue_cols = srv.call_tool("query_objects", {"session_id": sid_inv, "entity": "BlueInvoice", "view_mode": "table"})["data"]["card"]["payload"]["columns"]
        assert next(c for c in blue_cols if c["name"] == "vat_rate")["choice_labels"]["0.13"] == "13%"
    finally:
        srv.session_manager.close_all()

    # 7) 独立只读持久化双世界 X 光对账 CORROBORATED（含申报入库 + 退税拨付 + 两笔强制划缴）
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_differential_falsification as fn; "
                "res = fn(runtime_module=sys.argv[1], db_path=sys.argv[2], "
                "require_probe=True, run_bfs_exploration=False, run_adversarial=False); "
                "print(json.dumps(res, ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
            str(db_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    xray = json.loads(proc.stdout.strip().splitlines()[-1])
    assert xray["verdict"] == "CORROBORATED", f"R3 persisted dual-world mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0


def test_r4_regression_audit_notice_refusal_delivery_gate_resend_oneshot_settle_and_voluntary_reconciliation(
    tmp_path: Path,
) -> None:
    """回归棘轮（R4 全链路盲区闭环）：外部纳税人文书送达收件箱自动发现、拒签退单独立留痕与案件联动、禁止绕过送达强行执行、重发送达与签收闭环、一次全额清偿直达结案及主动补缴国库清算双世界零差额对账、企业所得税税率25%与公开查验全额冲红语义展示。"""
    from openontology.mcp.workbench_harness import _discover_personas

    db_file = tmp_path / "r4_notice_ratchet.sqlite3"
    personas, _, _ = _discover_personas(str(RUNTIME_FILE), db_file, tmp_path / "adapters")
    persona_keys = [k for k, _, _ in personas]
    assert "mailbox_TaxpayerTerminal" in persona_keys, f"TaxpayerTerminal mailbox missing from workbench: {persona_keys}"
    assert "sandbox_mailbox_TaxpayerTerminal" in persona_keys

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        def _open(**kw: object) -> str:
            r = srv.call_tool(
                "open_session",
                {
                    "runtime_module": str(RUNTIME_FILE),
                    "mode": "live",
                    "db_path": str(db_file),
                    "emit_cards": True,
                    **kw,
                },
            )
            assert r["ok"], r
            return r["data"]["session_id"]

        sid_reg = _open(surface="role", role="TaxRegistryRole", actor_id="human:tax_registry_zhao")
        sid_inv = _open(surface="role", role="InvoiceCreditRole", actor_id="human:tax_invoice_qian")
        sid_fil = _open(surface="role", role="TaxFilingRole", actor_id="human:tax_filing_sun")
        sid_aud = _open(surface="role", role="TaxAuditRole", actor_id="human:tax_audit_wu")
        sid_tp_chen = _open(surface="mailbox", role="TaxpayerTerminal", actor_id="organ:taxpayer_clerk_chen")
        sid_pub = _open(surface="public", actor_id="external:visitor_r4")

        tp_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_reg,
                "action": "TaxGovernanceService.register_taxpayer",
                "params": {
                    "taxpayer_org": "ORG-R4-AUD",
                    "taxpayer_name": "宏远机械制造有限公司",
                    "uscc": "91310000MA1R4AUD1X",
                    "taxpayer_type": "GENERAL",
                    "credit_grade": "B",
                    "internal_risk_remark": "内部关注：进销项异常波动",
                },
            },
        )["data"]["result"]["return_value"]["taxpayer_id"]
        lid = srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.open_fiscal_ledger", "params": {"fiscal_year": "2026"}},
        )["data"]["result"]["return_value"]["ledger_id"]

        # 1) 验证企业所得税申报凭证在 M0 列表中显式映射税率 25%，且 TaxpayerProfile 内部风险备注位于主管税务机关之前
        cit_r = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_fil,
                "action": "TaxGovernanceService.file_cit_return",
                "params": {
                    "ledger_id": lid,
                    "taxpayer_org": "ORG-R4-AUD",
                    "period": "2026-Q4",
                    "taxable_income": "100000.00",
                    "cit_rate": "0.25",
                    "tax_amount": "25000.00",
                },
            },
        )
        assert cit_r["ok"], cit_r
        cit_ref = cit_r["data"]["result"]["return_value"]["remittance_ref"]
        tax_q = srv.call_tool("query_objects", {"session_id": sid_fil, "entity": "TaxRemittanceReceipt", "view_mode": "table"})
        assert tax_q["data"]["items"][0]["vat_rate"] == "0.25"
        vat_col = next(c for c in tax_q["data"]["card"]["payload"]["columns"] if c["name"] == "vat_rate")
        assert vat_col["choice_labels"]["0.25"] == "25%"
        assert srv.call_tool(
            "invoke_action",
            {"session_id": sid_fil, "action": "TaxGovernanceService.collect_tax_remittance", "params": {"remittance_ref": cit_ref}},
        )["ok"]

        tp_cols = [
            c["name"]
            for c in srv.call_tool("query_objects", {"session_id": sid_reg, "entity": "TaxpayerProfile", "view_mode": "table"})[
                "data"
            ]["card"]["payload"]["columns"]
        ]
        assert tp_cols.index("internal_risk_remark") < tp_cols.index("tax_bureau_org")

        # 2) 稽查立案 -> 下达处罚触发涉税文书送达待办 -> 未签收前强制划缴被拦截 -> 陈海涛在收件箱拒签退单 -> 联动 REFUSED 且禁绕过执行 -> 吴铁军重发送达 -> 陈海涛签收 -> 一次全额主动补缴直达 SETTLED！
        case_id = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.open_audit_case",
                "params": {
                    "taxpayer_id": tp_id,
                    "ledger_id": lid,
                    "period": "2026-Q3",
                    "verified_tax_due": "60000.00",
                    "declared_tax_paid": "40000.00",
                    "internal_clue_note": "举报线索：未按期确认销项收入",
                },
            },
        )["data"]["result"]["return_value"]["case_id"]
        aud_cols = [
            c["name"]
            for c in srv.call_tool("query_objects", {"session_id": sid_aud, "entity": "TaxAuditCase", "view_mode": "table"})[
                "data"
            ]["card"]["payload"]["columns"]
        ]
        assert aud_cols.index("notice_delivery_status") < aud_cols.index("taxpayer_id")
        assert aud_cols.index("internal_clue_note") < aud_cols.index("taxpayer_id")

        assess = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.assess_audit_penalty",
                "params": {
                    "case_id": case_id,
                    "decision_no": "税稽罚〔2026〕R401号",
                    "late_fee": "500.00",
                    "fine_multiplier": "0.50",
                },
            },
        )
        assert assess["ok"], assess
        wi1 = assess["data"]["result"]["return_value"]["送达待办单号"]

        # 待签收状态下禁止强行强制划缴
        blk_pending = srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.enforce_audit_levy", "params": {"case_id": case_id, "levy_amount": "30500.00"}},
        )
        assert not blk_pending["ok"]

        # 陈海涛收件箱可见待办 -> 认领 -> 拒签驳回
        chen_inbox = srv.call_tool("work_items", {"session_id": sid_tp_chen, "op": "inbox"})["data"]["card"]["payload"]["inbox"]["items"]
        assert any(i["item_id"] == wi1 for i in chen_inbox)
        assert srv.call_tool("work_items", {"session_id": sid_tp_chen, "op": "start", "item_id": wi1})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_tp_chen,
                "op": "reject",
                "item_id": wi1,
                "reason": "文书送达地址与签收人信息不符，拒签退回",
                "result_payload": {"acknowledged": False, "event_type": "涉税文书送达通知", "remark": "拒签退回"},
            },
        )["ok"]

        # Post-Commit 中继自动将案件文书送达状态联动为 REFUSED，且严禁绕过送达强行划缴或清偿
        c_refused = srv.call_tool("query_objects", {"session_id": sid_aud, "entity": "TaxAuditCase", "where": {"case_id": case_id}})["data"]["items"][0]
        assert c_refused["notice_delivery_status"] == "REFUSED"
        assert c_refused["internal_clue_note"] == "***"
        assert not srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.enforce_audit_levy", "params": {"case_id": case_id, "levy_amount": "30500.00"}},
        )["ok"]
        assert not srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.record_audit_voluntary_payment", "params": {"case_id": case_id, "amount": "30500.00"}},
        )["ok"]

        # 重发送达文书 -> 新待办号 wi2（历史拒签 wi1 独立留痕），重发未签收前仍禁强制划缴
        resend = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_aud,
                "action": "TaxGovernanceService.resend_audit_notice",
                "params": {"case_id": case_id, "redelivery_note": "已核正注册地址并补齐附件后重发送达"},
            },
        )
        assert resend["ok"], resend
        wi2 = resend["data"]["result"]["return_value"]["送达待办单号"]
        assert wi2 != wi1
        assert not srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.enforce_audit_levy", "params": {"case_id": case_id, "levy_amount": "30500.00"}},
        )["ok"]

        # 陈海涛签收新送达待办 wi2 -> 自动联动 DELIVERED -> 一次全额主动补缴 30,500 直达 SETTLED 并外发国库清算划缴！
        assert srv.call_tool("work_items", {"session_id": sid_tp_chen, "op": "start", "item_id": wi2})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": sid_tp_chen,
                "op": "complete",
                "item_id": wi2,
                "resolution": "已核对更正后的文书并实名签收",
                "result_payload": {"acknowledged": True, "event_type": "涉税文书送达通知", "remark": "签收无误"},
            },
        )["ok"]
        c_deliv = srv.call_tool("query_objects", {"session_id": sid_aud, "entity": "TaxAuditCase", "where": {"case_id": case_id}})["data"]["items"][0]
        assert c_deliv["notice_delivery_status"] == "DELIVERED"

        pay_full = srv.call_tool(
            "invoke_action",
            {"session_id": sid_aud, "action": "TaxGovernanceService.record_audit_voluntary_payment", "params": {"case_id": case_id, "amount": "30500.00"}},
        )
        assert pay_full["ok"], pay_full
        assert pay_full["data"]["result"]["return_value"]["status"] == "SETTLED"
        ob_pay = pay_full["data"]["card"]["payload"]["staged_outbox"][0]
        assert ob_pay["params"]["to_org"] == "国家金库某省分库"

        # 核验国库总账净入库余额（25,000 + 30,500 = 55,500）与外部清算余额（50,055,500）精准零差额！
        led_row = srv.call_tool("query_objects", {"session_id": sid_fil, "entity": "FiscalCollectionLedger", "where": {"ledger_id": lid}})["data"]["items"][0]
        assert led_row["net_treasury_balance"] == "55500.00"
        bal_r = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_fil,
                "service": "ClearingHouseProtocol",
                "operation": "get_balance",
                "params": {"org_id": "国家金库某省分库", "currency": "CNY"},
            },
        )
        assert bal_r["ok"] and Decimal(str(bal_r["data"]["card"]["payload"]["return_value"])) == Decimal("50055500.00")

        # 3) 对外公开服务台三要素查验已全额冲红发票：核验通过但「是否有效=False」「是否可抵扣=否（已全额冲红）」
        cr_id = srv.call_tool(
            "invoke_action",
            {"session_id": sid_inv, "action": "TaxGovernanceService.open_credit_account", "params": {"taxpayer_id": tp_id, "tax_period": "2026-12", "approved_limit": "500000.00"}},
        )["data"]["result"]["return_value"]["credit_id"]
        bfp = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.issue_blue_invoice",
                "params": {
                    "credit_id": cr_id,
                    "buyer_name": "合作购方有限公司",
                    "buyer_uscc": "91310000MA1BUY999Z",
                    "vat_rate": "0.13",
                    "taxable_base": "10000.00",
                    "tax_amount": "1300.00",
                },
            },
        )["data"]["result"]["return_value"]["invoice_no"]
        inv_row = srv.call_tool("query_objects", {"session_id": sid_inv, "entity": "BlueInvoice", "where": {"invoice_no": bfp}})["data"]["items"][0]
        hzq = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_inv,
                "action": "TaxGovernanceService.submit_red_confirmation",
                "params": {"blue_invoice_no": bfp, "reason_code": "01_ERR", "offset_base": "10000.00", "offset_tax": "1300.00"},
            },
        )["data"]["result"]["return_value"]["confirm_no"]
        assert srv.call_tool("invoke_action", {"session_id": sid_inv, "action": "TaxGovernanceService.confirm_red_info", "params": {"confirm_no": hzq}})["ok"]
        assert srv.call_tool("invoke_action", {"session_id": sid_inv, "action": "TaxGovernanceService.issue_red_invoice", "params": {"confirm_no": hzq}})["ok"]
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        inv_cn_day = _dt.fromisoformat(str(inv_row["issued_at"]).replace("Z", "+00:00")).astimezone(_tz(_td(hours=8))).strftime("%Y-%m-%d")
        pub_v = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "PublicTaxPortal",
                "operation": "verify_invoice_public",
                "params": {"invoice_no": bfp, "issue_date": inv_cn_day, "total_amount": "11300.00"},
            },
        )
        assert pub_v["ok"], pub_v
        pub_rv = pub_v["data"]["card"]["payload"]["return_value"]
        assert pub_rv["票面真伪"] == "核验一致"
        assert pub_rv["是否有效"] is False
        assert pub_rv["是否可抵扣"] == "否（已全额冲红）"
    finally:
        srv.session_manager.close_all()

    # 4) 持久化双世界 X 光对账：CORROBORATED、0 差额、0 死信，且 TaxAuditNoticeWorkItem 完整覆盖 COMPLETED + REJECTED 双分支！
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "import json, sys; "
                "from openontology.mcp.fde_tools import verify_differential_falsification as fn; "
                "res = fn(runtime_module=sys.argv[1], db_path=sys.argv[2], "
                "require_probe=True, run_bfs_exploration=False, run_adversarial=False); "
                "print(json.dumps(res, ensure_ascii=False))"
            ),
            str(RUNTIME_FILE),
            str(db_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    xray = json.loads(proc.stdout.strip().splitlines()[-1])
    assert xray["verdict"] == "CORROBORATED", f"R4 persisted dual-world mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0
    assert set(xray["coverage"]["work_item_branches"].get("TaxAuditNoticeWorkItem", ())) >= {"COMPLETED", "REJECTED"}
