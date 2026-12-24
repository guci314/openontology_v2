"""第 1 轮复审（R2）黑盒验收与 Meta-Auditor 缺陷修复永久棘轮回归测试（cn_clearing_settlement）。

覆盖全部 P1/P2 修复项与 Meta-Auditor 高价值业务盲区：
1. P1-1：「核销执行官签收回执」下拉框清晰呈现「文书号 · 执行官姓名·签发机关 (工单号)」，
   彻底消除截断英文类名 JudicialEnforcementRole · EnforcementOfficerTermin，并自动过滤未签收/已驳回工单。
2. P1-2：三类跨岗位协作待办（反洗钱复核 / 托管放款复核 / 协执送达回执确认）在收件箱、待办详情、
   变更对比中 100% 展示中文业务动作名称，零 review_aml_transfer / approve_escrow_release / confirm_enforcement_delivery 裸露；
   同时执行官实名账号参数同时具备动态下拉选项与中文 choice_labels 映射（已填参数显示「孙法官」而非 organ:officer_sun）。
3. P1-3：对外公开服务台「查询企业对公结算户公开状态」原生支持 18 位统一社会信用代码（大小写容错）
   与企业法定全称查验（同时向后兼容内部标识），表单标签为「统一社会信用代码或企业全称」，零余额与零密评泄露。
4. P2-1/P2-2/P2-3：全量表单参数中文标签 16 字内零尾字截断；对公账户宽表前 10 列呈现核心余额+信用代码+工商核验状态，
   企业机构标识弱化至末尾辅助列；受理冻结/销户/托管司法扣划下拉自动过滤已终结对象；
   总对总文书核验入参 enforcement_doc_no 不再误绑已登记台账下拉框。
5. Meta-Auditor 高价值盲区闭环：①执行官拒签退回协执回执 → 重新派发（resend_enforcement_notice）→ 改派签收归档；
   ②冻结令不经扣划直接全额解冻（FROZEN_ACTIVE → RELEASED）；
   ③担保托管锁资单从「托管锁定中」与「争议暂停放款」两条路径足额司法扣划进入「已司法扣划结清（SEIZED）」终态，
   全程双世界同态对账 100% CORROBORATED。
"""

from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import re

import pytest

from examples.cn_clearing_settlement.domain import cn_clearing_settlement_domain as dom
from examples.cn_clearing_settlement.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from examples.cn_clearing_settlement.runtime.cn_clearing_settlement_runtime import (
    SEED_USCC_COURT,
    SEED_USCC_HUATAI,
    SEED_USCC_KUNLUN,
    SEED_USCC_PUDONG_COURT,
    SEED_USCC_SHENCHENG,
    SEED_USCC_TAX,
)
from openontology import Actor
from openontology.errors import InvariantError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime.falsifier import DifferentialFalsifier

RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "cn_clearing_settlement_runtime.py"


def _open_session(srv, db_path: Path, *, surface: str, role: str, actor_id: str) -> str:
    res = srv.call_tool(
        "open_session",
        {
            "runtime_module": str(RUNTIME_FILE),
            "mode": "live",
            "db_path": str(db_path),
            "surface": surface,
            "role": role,
            "actor_id": actor_id,
            "emit_cards": True,
        },
    )
    assert res["ok"], f"open_session failed: {res}"
    return res["data"]["session_id"]


def _open_verified_via_mcp(
    srv,
    sid_onb: str,
    *,
    org_id: str,
    uscc: str,
    org_name: str,
    opening_balance: str,
    kyc_secret_memo: str = "",
) -> str:
    st = srv.call_tool(
        "call_readonly_service",
        {
            "session_id": sid_onb,
            "service": "AttestationRegistryProtocol",
            "operation": "verify_standing",
            "params": {"subject_ref": uscc},
        },
    )["data"]["result"]
    assert st["active"] is True
    res = srv.call_tool(
        "invoke_action",
        {
            "session_id": sid_onb,
            "action": "ClearingOperationsService.open_corporate_account",
            "params": {
                "org_id": org_id,
                "uscc": uscc,
                "org_name": org_name,
                "opening_balance": opening_balance,
                "standing_verified": True,
                "standing_status": "good_standing",
                "standing_verify_digest": st["details"]["核验防伪摘要"],
                "kyc_secret_memo": kyc_secret_memo,
            },
        },
    )
    assert res["ok"], res
    return res["data"]["result"]["return_value"]["account_id"]


def test_p1_1_record_enforcement_ack_dropdown_chinese_labels_and_completed_filter(tmp_path: Path) -> None:
    """P1-1 回归：核销回执下拉框仅显示已签收待办，且清晰展示文书号、执行官姓名与签发机关，零英文类名。"""
    db_file = tmp_path / "p1_1_ack.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_onb = _open_session(srv, db_file, surface="role", role="AccountOnboardingRole", actor_id="human:onboarding_zhou")
        sid_jud = _open_session(srv, db_file, surface="role", role="JudicialEnforcementRole", actor_id="human:judicial_liu")
        sid_wu = _open_session(srv, db_file, surface="mailbox", role="EnforcementOfficerTerminal", actor_id="organ:officer_wu")
        sid_sun = _open_session(srv, db_file, surface="mailbox", role="EnforcementOfficerTerminal", actor_id="organ:officer_sun")

        acc_ht = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance="5000000.00",
        )

        # 登记两份不同机关与执行官的冻结令：第 1 份签收完成，第 2 份仍未签收（OPEN）
        v_tax = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "沪税稽协冻〔2026〕第088号",
                    "issuing_authority": "国家税务总局上海市浦东新区税务局稽查局",
                },
            },
        )["data"]["result"]
        wi_wu = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.register_judicial_freeze",
                "params": {
                    "order_no": v_tax["order_no"],
                    "issuing_authority": v_tax["issuing_authority"],
                    "target_account_id": acc_ht,
                    "freeze_amount": "500000.00",
                    "verify_digest": v_tax["verify_digest"],
                    "officer_actor_id": "organ:officer_wu",
                },
            },
        )["data"]["result"]["return_value"]["回执工单号"]

        v_court = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "(2026)沪0115执字第04127号",
                    "issuing_authority": "上海市浦东新区人民法院",
                },
            },
        )["data"]["result"]
        wi_sun_open = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.register_judicial_freeze",
                "params": {
                    "order_no": v_court["order_no"],
                    "issuing_authority": v_court["issuing_authority"],
                    "target_account_id": acc_ht,
                    "freeze_amount": "300000.00",
                    "verify_digest": v_court["verify_digest"],
                    "officer_actor_id": "organ:officer_sun",
                },
            },
        )["data"]["result"]["return_value"]["回执工单号"]

        # 未签收前：下拉框自动过滤掉所有 OPEN 工单
        ack_before = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_jud, "action": "ClearingOperationsService.record_enforcement_ack", "form_only": True},
        )["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]
        assert ack_before.get("x-oo-options") == []

        # 仅吴税官签收完成，孙法官工单仍 OPEN
        srv.call_tool("work_items", {"session_id": sid_wu, "op": "start", "item_id": wi_wu})
        srv.call_tool(
            "work_items",
            {
                "session_id": sid_wu,
                "op": "complete",
                "item_id": wi_wu,
                "resolution": "吴税官已签收冻结回执",
                "result_payload": {"acknowledged": True, "officer_note": "核对无误"},
            },
        )

        ack_after = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_jud, "action": "ClearingOperationsService.record_enforcement_ack", "form_only": True},
        )["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]
        opts = ack_after.get("x-oo-options") or []
        assert [o["value"] for o in opts] == [wi_wu], "未签收待办不得混入核销下拉框"
        assert wi_sun_open not in [o["value"] for o in opts]
        lbl = opts[0]["label"]
        assert "沪税稽协冻〔2026〕第088号" in lbl
        assert "吴税官" in lbl
        assert "上海市浦东新区税务局稽查局" in lbl
        assert "JudicialEnforcementRole" not in lbl
        assert "EnforcementOfficerTermin" not in lbl
        assert not re.search(r"[A-Za-z]{8,}", lbl.split("(")[0]), f"下拉框文案不应含长英文类名：{lbl!r}"
        assert sid_sun
    finally:
        srv.session_manager.close_all()


def test_p1_2_work_items_chinese_operations_and_officer_choice_labels_zero_code_leak(tmp_path: Path) -> None:
    """P1-2 回归：三类跨岗位待办零英文动作码裸露，且已填参数中的执行官账号自动映射中文实名。"""
    db_file = tmp_path / "p1_2_zh_ops.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_onb = _open_session(srv, db_file, surface="role", role="AccountOnboardingRole", actor_id="human:onboarding_zhou")
        sid_op = _open_session(srv, db_file, surface="role", role="ClearingEscrowOperatorRole", actor_id="human:operator_xu")
        sid_rev = _open_session(srv, db_file, surface="role", role="ClearingReviewReversalRole", actor_id="human:reviewer_wang")
        sid_aml = _open_session(srv, db_file, surface="role", role="AmlComplianceRole", actor_id="human:aml_he")
        sid_jud = _open_session(srv, db_file, surface="role", role="JudicialEnforcementRole", actor_id="human:judicial_liu")
        sid_sun = _open_session(srv, db_file, surface="mailbox", role="EnforcementOfficerTerminal", actor_id="organ:officer_sun")

        acc_ht = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance="5000000.00",
        )
        acc_kl = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="kunlun_equip",
            uscc=SEED_USCC_KUNLUN,
            org_name="北京昆仑智能装备股份有限公司",
            opening_balance="1000000.00",
        )
        acc_pd = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="sh_pudong_court",
            uscc=SEED_USCC_PUDONG_COURT,
            org_name="上海市浦东新区人民法院执行案款专户",
            opening_balance="0.00",
        )

        # 1) 反洗钱复核待办：收件箱胶囊、详情与摘要全中文，无 review_aml_transfer
        tr_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.submit_internal_transfer",
                "params": {
                    "from_account_id": acc_ht,
                    "to_account_id": acc_kl,
                    "amount": "600000.00",
                    "purpose": "大型加工中心设备尾款",
                },
            },
        )
        assert tr_res["ok"], tr_res
        aml_wi_id = tr_res["data"]["result"]["return_value"]["反洗钱复核工单号"]

        aml_hb = srv.call_tool("get_role_handbook", {"session_id": sid_aml})["data"]["card"]
        aml_items = aml_hb["payload"]["inbox"]["items"]
        assert len(aml_items) == 1
        assert aml_items[0]["operation"] == "反洗钱复核"
        assert "500,000.00" in aml_items[0]["summary"]
        assert "review_aml_transfer" not in json.dumps(aml_hb, ensure_ascii=False)

        aml_detail = srv.call_tool("work_items", {"session_id": sid_aml, "op": "get", "item_id": aml_wi_id})["data"]["card"]
        op_field = next(f for f in aml_detail["payload"]["fields"] if f["name"] == "operation")
        assert op_field["value"] == "反洗钱复核"

        # 2) 担保托管放款复核待办：收件箱、详情与载荷全中文企业全称，无 approve_escrow_release / kunlun_equip
        esc_ref = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.lock_corporate_escrow",
                "params": {
                    "payer_account_id": acc_ht,
                    "payee_account_id": acc_kl,
                    "commitment_ref": "HT-ESC-R2",
                    "deposit_receipt_no": "BZ-R2-001",
                    "amount": "500000.00",
                },
            },
        )["data"]["result"]["return_value"]["escrow_ref"]
        rel_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_op,
                "action": "ClearingOperationsService.submit_escrow_release",
                "params": {
                    "escrow_ref": esc_ref,
                    "claim_amount": "200000.00",
                    "delivery_proof_ref": "POD-R2-001",
                },
            },
        )
        assert rel_res["ok"], rel_res

        rev_hb = srv.call_tool("get_role_handbook", {"session_id": sid_rev})["data"]["card"]
        rev_items = rev_hb["payload"]["inbox"]["items"]
        assert len(rev_items) == 1
        assert rev_items[0]["operation"] == "托管放款复核"
        assert "北京昆仑智能装备股份有限公司" in rev_items[0]["summary"]
        assert "approve_escrow_release" not in json.dumps(rev_hb, ensure_ascii=False)
        assert "kunlun_equip" not in json.dumps(rev_items[0], ensure_ascii=False)

        # 3) 司法协执送达回执待办：变更预演 diff 为「协执送达回执确认」，且已填参数 officer_actor_id 具备中文 choice_labels
        v_ord = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "(2026)沪0115执裁第618号",
                    "issuing_authority": "上海市浦东新区人民法院",
                },
            },
        )["data"]["result"]

        debit_params = {
            "order_no": v_ord["order_no"],
            "issuing_authority": v_ord["issuing_authority"],
            "escrow_ref": esc_ref,
            "recipient_account_id": acc_pd,
            "debit_amount": "200000.00",
            "verify_digest": v_ord["verify_digest"],
            "officer_actor_id": "organ:officer_sun",
        }
        dry_debit = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.execute_escrow_judicial_debit",
                "params": debit_params,
            },
        )["data"]["card"]["payload"]
        assert "confirm_enforcement_delivery" not in json.dumps(dry_debit, ensure_ascii=False)
        wi_diff = next(d for d in dry_debit["diffs"] if d["entity_type"] == "ClearingEnforcementNoticeWorkItem")
        op_change = next(c for c in wi_diff["changes"] if c["field"] == "operation")
        assert op_change["after"] == "协执送达回执确认"

        off_prop = dry_debit["input_schema"]["properties"]["officer_actor_id"]
        assert off_prop["x-oo-choice-labels"]["organ:officer_sun"] == "孙法官"
        assert off_prop["x-oo-choice-labels"]["organ:officer_wu"] == "吴税官"
        assert off_prop["x-oo-choice-labels"]["organ:officer_zhang"] == "张法官"
        assert len(off_prop["x-oo-options"]) == 3

        # 正式提交后检查孙法官终端收件箱亦无英文动作码
        commit_debit = srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.execute_escrow_judicial_debit",
                "params": debit_params,
                "expected_diff_hash": dry_debit["diff_hash"],
            },
        )
        assert commit_debit["ok"], commit_debit
        sun_mb = srv.call_tool("get_role_handbook", {"session_id": sid_sun})["data"]["card"]
        assert sun_mb["payload"]["inbox"]["items"][0]["operation"] == "协执送达回执确认"
        assert "confirm_enforcement_delivery" not in json.dumps(sun_mb, ensure_ascii=False)
    finally:
        srv.session_manager.close_all()


def test_p1_3_public_portal_query_by_uscc_and_enterprise_name_zero_leak(tmp_path: Path) -> None:
    """P1-3 回归：对外公开服务台原生支持 18 位统一社会信用代码与企业法定全称查询，零余额与零密评泄露。"""
    db_file = tmp_path / "p1_3_public_uscc.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_onb = _open_session(srv, db_file, surface="role", role="AccountOnboardingRole", actor_id="human:onboarding_zhou")
        sid_pub = _open_session(srv, db_file, surface="public", role="__public__", actor_id="external:public_user_01")

        secret_memo = "绝密受益所有人穿透评语-TOPSECRET-9988"
        _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance="8880000.00",
            kyc_secret_memo=secret_memo,
        )
        acc_sc = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="shencheng_rail",
            uscc=SEED_USCC_SHENCHENG,
            org_name="申城轨道建设集团有限公司",
            opening_balance="0.00",
        )
        dry_close = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.close_corporate_account",
                "params": {"account_id": acc_sc, "reason": "零余额销户测试"},
            },
        )
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.close_corporate_account",
                "params": {"account_id": acc_sc, "reason": "零余额销户测试"},
                "expected_diff_hash": dry_close["data"]["result"]["diff_hash"],
            },
        )

        # 1) 表单标签为「统一社会信用代码或企业全称」（≤16 字无截断，绝不要求输入企业机构标识）
        pub_form = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "PublicClearingPortal",
                "operation": "query_account_public_status",
                "form_only": True,
            },
        )
        desc = pub_form["data"]["input_schema"]["properties"]["org_id"]["description"]
        assert desc == "统一社会信用代码或企业全称"
        assert len(desc) <= 16

        # 2) 按 18 位统一社会信用代码（含小写容错）、企业法定全称、以及历史内部标识均可查到，且零余额/零密评泄露
        for query_val in (SEED_USCC_HUATAI, SEED_USCC_HUATAI.lower(), "上海华泰精密制造有限公司", "huatai_mfg"):
            res = srv.call_tool(
                "call_readonly_service",
                {
                    "session_id": sid_pub,
                    "service": "PublicClearingPortal",
                    "operation": "query_account_public_status",
                    "params": {"org_id": query_val},
                },
            )["data"]["result"]
            assert res["是否已开户"] is True, f"Query {query_val!r} should find active account"
            assert res["企业法定全称"] == "上海华泰精密制造有限公司"
            assert res["统一社会信用代码"] == SEED_USCC_HUATAI
            assert res["账户性质"] == "基本存款账户"
            assert res["账户状态"] == "正常启用"
            assert res["结算币种"] == "人民币"
            dumped = json.dumps(res, ensure_ascii=False)
            assert "8880000" not in dumped and "TOPSECRET" not in dumped

        # 3) 已销户企业的信用代码返回未开户
        res_closed = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_pub,
                "service": "PublicClearingPortal",
                "operation": "query_account_public_status",
                "params": {"org_id": SEED_USCC_SHENCHENG},
            },
        )["data"]["result"]
        assert res_closed["是否已开户"] is False
    finally:
        srv.session_manager.close_all()


def test_p2_label_lengths_table_order_closed_account_filter_and_verify_doc_no(tmp_path: Path) -> None:
    """P2 综合棘轮：全量表单字段标签零截断、宽表列序优化、受理冻结/销户自动滤除已销户、总对总核验无误绑下拉框。"""
    # 1) P2-1 棘轮：所有 Service / ServiceInterface 参数主标签（冒号/括号前）严格 ≤ 16 字，杜绝前端 16 字硬截断丢字
    for col_name, col in (
        ("services", dom.cn_clearing_settlement.services),
        ("service_interfaces", dom.cn_clearing_settlement.service_interfaces),
    ):
        for sname, sspec in col.items():
            for oname, ospec in sspec.operations.items():
                schema = ospec.input_schema() if col_name == "services" else ospec.input_model.model_json_schema()
                for pname, prop in (schema.get("properties") or {}).items():
                    raw_desc = str(prop.get("description") or "")
                    head = re.split(r"[：:。，,\n]", raw_desc)[0]
                    clean = re.sub(r"[（(][^）)]*[）)]?", "", head).strip()
                    assert len(clean) <= 16, (
                        f"参数 {sname}.{oname}.{pname} 描述「{raw_desc}」主标签「{clean}」达 {len(clean)} 字，超过 16 字上限"
                    )

    db_file = tmp_path / "p2_polish.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
    try:
        sid_onb = _open_session(srv, db_file, surface="role", role="AccountOnboardingRole", actor_id="human:onboarding_zhou")
        sid_jud = _open_session(srv, db_file, surface="role", role="JudicialEnforcementRole", actor_id="human:judicial_liu")

        acc_ht = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="huatai_mfg",
            uscc=SEED_USCC_HUATAI,
            org_name="上海华泰精密制造有限公司",
            opening_balance="1000000.00",
        )
        acc_sc = _open_verified_via_mcp(
            srv,
            sid_onb,
            org_id="shencheng_rail",
            uscc=SEED_USCC_SHENCHENG,
            org_name="申城轨道建设集团有限公司",
            opening_balance="0.00",
        )
        dry_cl = srv.call_tool(
            "dry_run_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.close_corporate_account",
                "params": {"account_id": acc_sc, "reason": "销户测试"},
            },
        )
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_onb,
                "action": "ClearingOperationsService.close_corporate_account",
                "params": {"account_id": acc_sc, "reason": "销户测试"},
                "expected_diff_hash": dry_cl["data"]["result"]["diff_hash"],
            },
        )

        # 2) P2-2：对公账户列表前 10 列为纯业务/法定字段（信用代码与工商核验状态前置），org_id 置末列
        tbl = srv.call_tool(
            "query_objects",
            {"session_id": sid_onb, "entity": "ClearingAccount", "view": "table"},
        )["data"]["card"]["payload"]
        col_names = [c["name"] for c in tbl["columns"]]
        assert col_names[:10] == [
            "account_id",
            "status",
            "org_name",
            "account_type",
            "available_balance",
            "escrow_locked_balance",
            "judicial_frozen_balance",
            "currency",
            "uscc",
            "standing_status",
        ]
        assert col_names[-1] == "org_id"

        # 3) P2-3：受理冻结与销户表单下拉自动过滤已销户账户 acc_sc
        frz_opts = [
            o["value"]
            for o in srv.call_tool(
                "dry_run_action",
                {"session_id": sid_jud, "action": "ClearingOperationsService.register_judicial_freeze", "form_only": True},
            )["data"]["card"]["payload"]["input_schema"]["properties"]["target_account_id"]["x-oo-options"]
        ]
        assert acc_ht in frz_opts and acc_sc not in frz_opts

        cls_opts = [
            o["value"]
            for o in srv.call_tool(
                "dry_run_action",
                {"session_id": sid_onb, "action": "ClearingOperationsService.close_corporate_account", "form_only": True},
            )["data"]["card"]["payload"]["input_schema"]["properties"]["account_id"]["x-oo-options"]
        ]
        assert acc_ht in cls_opts and acc_sc not in cls_opts

        # 4) P2-3：总对总文书核验在 0 条与 ≥1 条协执台账下均不误绑 x-oo-ref-entity / x-oo-options
        v_form_0 = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "form_only": True,
            },
        )["data"]["input_schema"]["properties"]["enforcement_doc_no"]
        assert "x-oo-ref-entity" not in v_form_0 and "x-oo-options" not in v_form_0

        v_tax = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "params": {
                    "enforcement_doc_no": "TAX-2026-0417-0001",
                    "issuing_authority": "国家税务总局上海市税务局",
                },
            },
        )["data"]["result"]
        srv.call_tool(
            "invoke_action",
            {
                "session_id": sid_jud,
                "action": "ClearingOperationsService.register_judicial_freeze",
                "params": {
                    "order_no": v_tax["order_no"],
                    "issuing_authority": v_tax["issuing_authority"],
                    "target_account_id": acc_ht,
                    "freeze_amount": "100000.00",
                    "verify_digest": v_tax["verify_digest"],
                    "officer_actor_id": "organ:officer_wu",
                },
            },
        )
        v_form_1 = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_jud,
                "service": "JudicialOrderVerifyApi",
                "operation": "verify_enforcement_order",
                "form_only": True,
            },
        )["data"]["input_schema"]["properties"]["enforcement_doc_no"]
        assert "x-oo-ref-entity" not in v_form_1 and "x-oo-options" not in v_form_1
    finally:
        srv.session_manager.close_all()


def test_meta_auditor_backfill_officer_reject_resend_full_unfreeze_and_escrow_seized(tmp_path: Path) -> None:
    """补齐 Meta-Auditor 三大高价值盲区：执行官拒签退回重发闭环、冻结令直接全额解冻、托管单足额司法扣划结清（LOCKED/DISPUTE_PAUSED → SEIZED）。"""
    db_file = tmp_path / "meta_backfill.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        onboarding = rt.osdk(Actor(actor_id="human:onboarding_zhou", role="AccountOnboardingRole"))
        operator = rt.osdk(Actor(actor_id="human:operator_xu", role="ClearingEscrowOperatorRole"))
        judicial = rt.osdk(Actor(actor_id="human:judicial_liu", role="JudicialEnforcementRole"))
        officer_wu = rt.osdk(Actor(actor_id="organ:officer_wu", role="EnforcementOfficerTerminal"))
        officer_sun = rt.osdk(Actor(actor_id="organ:officer_sun", role="EnforcementOfficerTerminal"))
        officer_zhang = rt.osdk(Actor(actor_id="organ:officer_zhang", role="EnforcementOfficerTerminal"))

        def _open(org_id: str, uscc: str, org_name: str, bal: Decimal) -> str:
            return onboarding.services.invoke(
                dom.ClearingOperationsService,
                "open_corporate_account",
                org_id=org_id,
                uscc=uscc,
                org_name=org_name,
                opening_balance=bal,
                standing_verified=True,
                standing_status="good_standing",
                standing_verify_digest=dom.compute_standing_verify_digest(uscc),
            ).return_value["account_id"]

        acc_ht = _open("huatai_mfg", SEED_USCC_HUATAI, "上海华泰精密制造有限公司", Decimal("3000000.00"))
        acc_kl = _open("kunlun_equip", SEED_USCC_KUNLUN, "北京昆仑智能装备股份有限公司", Decimal("0.00"))
        acc_pd = _open("sh_pudong_court", SEED_USCC_PUDONG_COURT, "上海市浦东新区人民法院执行案款专户", Decimal("0.00"))
        acc_bj = _open("bj_chaoyang_court", SEED_USCC_COURT, "北京市朝阳区人民法院执行案款专户", Decimal("0.00"))
        acc_tax = _open("sh_tax_bureau", SEED_USCC_TAX, "国家税务总局上海市税务局待解税款户", Decimal("0.00"))
        assert acc_tax

        # ===== 盲区 ① + ②：受理税务冻结令 → 吴税官拒签退回 → 禁止在途重复派发 → 刘国强重发改派 → 孙法官签收归档 → 直接全额解冻（FROZEN_ACTIVE → RELEASED） =====
        v_tax = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="TAX-2026-0417-0001",
            issuing_authority="国家税务总局上海市税务局",
        )
        frz = judicial.services.invoke(
            dom.ClearingOperationsService,
            "register_judicial_freeze",
            order_no=v_tax.order_no,
            issuing_authority=v_tax.issuing_authority,
            target_account_id=acc_ht,
            freeze_amount=Decimal("400000.00"),
            verify_digest=v_tax.verify_digest,
            officer_actor_id="organ:officer_wu",
        ).return_value
        wi_1 = frz["回执工单号"]

        # 原回执仍在 OPEN 状态时严禁重复派发
        with pytest.raises(InvariantError) as exc_active:
            judicial.services.invoke(
                dom.ClearingOperationsService,
                "resend_enforcement_notice",
                order_no=v_tax.order_no,
                officer_actor_id="organ:officer_sun",
            )
        assert exc_active.value.code == "ACTIVE_ENFORCEMENT_NOTICE_EXISTS"

        # 吴税官认领并拒签退回
        officer_wu.work_items.start(wi_1)
        officer_wu.work_items.reject(
            wi_1,
            reason="送达执行官指派有误，请改派协执联络法官签收",
            result_payload={"acknowledged": False, "officer_note": "退回银行重新送达"},
        )
        assert judicial.objects(dom.ClearingEnforcementNoticeWorkItem).get(wi_1).status == "REJECTED"
        assert judicial.objects(dom.JudicialEnforcementOrder).get(v_tax.order_no).officer_ack_recorded is False

        # 刘国强重发并改派孙法官 → 孙法官签收完成 → 自动中继归档确认
        resent = judicial.services.invoke(
            dom.ClearingOperationsService,
            "resend_enforcement_notice",
            order_no=v_tax.order_no,
            officer_actor_id="organ:officer_sun",
            redelivery_note="已核对送达对象并改派孙法官签收",
        ).return_value
        wi_2 = resent["回执工单号"]
        assert resent["送达执行官"] == "孙法官"
        officer_sun.work_items.start(wi_2)
        officer_sun.work_items.complete(
            wi_2,
            resolution="孙法官已签收更正后的冻结回执",
            result_payload={"acknowledged": True, "officer_note": "冻结 40 万元金额无误"},
        )
        assert judicial.objects(dom.JudicialEnforcementOrder).get(v_tax.order_no).officer_ack_recorded is True

        # 已签收归档后严禁再次重发
        with pytest.raises(InvariantError) as exc_done:
            judicial.services.invoke(
                dom.ClearingOperationsService,
                "resend_enforcement_notice",
                order_no=v_tax.order_no,
                officer_actor_id="organ:officer_wu",
            )
        assert exc_done.value.code == "ENFORCEMENT_ACK_ALREADY_RECORDED"

        # 不经扣划直接全额解冻 → FROZEN_ACTIVE → RELEASED
        judicial.services.invoke(
            dom.ClearingOperationsService,
            "unfreeze_judicial_order",
            order_no=v_tax.order_no,
            unfreeze_amount=Decimal("400000.00"),
            notice_ref="沪税解冻〔2026〕第001号",
        )
        tax_ord = judicial.objects(dom.JudicialEnforcementOrder).get(v_tax.order_no)
        assert tax_ord.status == "RELEASED"
        assert tax_ord.frozen_amount == Decimal("0.00")
        assert tax_ord.unfrozen_amount == Decimal("400000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).available_balance == Decimal("3000000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).judicial_frozen_balance == Decimal("0.00")

        # ===== 盲区 ③：担保托管锁资单足额司法扣划结清（LOCKED → SEIZED 与 DISPUTE_PAUSED → SEIZED 双分支） =====
        esc_locked = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_ht,
            payee_account_id=acc_kl,
            commitment_ref="HT-SEIZE-LOCKED",
            deposit_receipt_no="BZ-SEIZE-01",
            amount=Decimal("500000.00"),
        ).return_value["escrow_ref"]
        esc_disputed = operator.services.invoke(
            dom.ClearingOperationsService,
            "lock_corporate_escrow",
            payer_account_id=acc_ht,
            payee_account_id=acc_kl,
            commitment_ref="HT-SEIZE-DISPUTED",
            deposit_receipt_no="BZ-SEIZE-02",
            amount=Decimal("300000.00"),
        ).return_value["escrow_ref"]
        operator.services.invoke(
            dom.ClearingOperationsService,
            "pause_escrow_for_dispute",
            escrow_ref=esc_disputed,
            dispute_note="合同争议进入法院强制执行程序",
        )

        v_pd = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)沪0115执裁第618号",
            issuing_authority="上海市浦东新区人民法院",
        )
        res_seize_1 = judicial.services.invoke(
            dom.ClearingOperationsService,
            "execute_escrow_judicial_debit",
            order_no=v_pd.order_no,
            issuing_authority=v_pd.issuing_authority,
            escrow_ref=esc_locked,
            recipient_account_id=acc_pd,
            debit_amount=Decimal("500000.00"),
            verify_digest=v_pd.verify_digest,
            officer_actor_id="organ:officer_sun",
        ).return_value
        officer_sun.work_items.start(res_seize_1["回执工单号"])
        officer_sun.work_items.complete(
            res_seize_1["回执工单号"],
            resolution="孙法官签收托管足额扣划回执",
            result_payload={"acknowledged": True, "officer_note": "50 万元足额到案款户"},
        )

        v_bj = judicial.call_readonly_service(
            dom.JudicialOrderVerifyApi,
            "verify_enforcement_order",
            enforcement_doc_no="(2026)京0105执1234号",
            issuing_authority="北京市朝阳区人民法院",
        )
        res_seize_2 = judicial.services.invoke(
            dom.ClearingOperationsService,
            "execute_escrow_judicial_debit",
            order_no=v_bj.order_no,
            issuing_authority=v_bj.issuing_authority,
            escrow_ref=esc_disputed,
            recipient_account_id=acc_bj,
            debit_amount=Decimal("300000.00"),
            verify_digest=v_bj.verify_digest,
            officer_actor_id="organ:officer_zhang",
        ).return_value
        officer_zhang.work_items.start(res_seize_2["回执工单号"])
        officer_zhang.work_items.complete(
            res_seize_2["回执工单号"],
            resolution="张法官签收争议托管足额扣划回执",
            result_payload={"acknowledged": True, "officer_note": "30 万元足额到案款户"},
        )

        assert operator.objects(dom.ClearingEscrowHold).get(esc_locked).status == "SEIZED"
        assert operator.objects(dom.ClearingEscrowHold).get(esc_disputed).status == "SEIZED"
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).escrow_locked_balance == Decimal("0.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_ht).available_balance == Decimal("2200000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_pd).available_balance == Decimal("500000.00")
        assert onboarding.objects(dom.ClearingAccount).get(acc_bj).available_balance == Decimal("300000.00")

        # 双世界同态对账 100% CORROBORATED
        rep = DifferentialFalsifier().evaluate(
            rt, probe=build_reconciliation_probe(rt), run_bfs_exploration=False, run_adversarial=False
        )
        assert rep.verdict == "CORROBORATED", f"Reconciliation failed: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert not rep.coverage.homomorphism_mismatches

        # 确认公开门户通过 USCC 仍可准确查出华泰状态且零余额泄露
        gw = build_gateway(rt)
        pub_res = gw.invoke_service(
            dom.PublicClearingPortal, "query_account_public_status", org_id=SEED_USCC_HUATAI
        ).result
        assert pub_res["是否已开户"] is True and pub_res["统一社会信用代码"] == SEED_USCC_HUATAI
        assert "2200000" not in json.dumps(pub_res, ensure_ascii=False)
    finally:
        rt.close()
