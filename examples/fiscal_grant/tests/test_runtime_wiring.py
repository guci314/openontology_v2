"""政府财政专项资金运行态接线、Post-Commit 回执中继、双世界国库对账与 M0 卡片感官防回归测试。"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from examples.fiscal_grant.domain import fiscal_grant_domain as dom
from examples.fiscal_grant.runtime import (
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import PermissionDeniedError
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime.falsifier import DifferentialFalsifier

AGENCY_RLS = {"agency_org": dom.DEFAULT_AGENCY_ORG}
RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "fiscal_grant_runtime.py"

FIVE_EXPERTS: tuple[tuple[str, str], ...] = (
    ("孙教授", "organ:expert_sun"),
    ("吴专家", "organ:expert_wu"),
    ("张高工", "organ:expert_zhang"),
    ("陈高工", "organ:expert_chen"),
    ("林教授", "organ:expert_lin"),
)


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=AGENCY_RLS)


def test_runtime_wiring_outbox_push_relay_and_reconciliation(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) 验证默认预置全部 9 个内部岗位与全部 7 名独立实名评审专家（满足法定 5 人 + 替补冗余）
        for expected_actor in (
            "human:policy_zhao",
            "human:acceptance_qian",
            "human:organizer_chen",
            "human:approval_zhou",
            "human:maker_li",
            "human:reviewer_wang",
            "human:perf_liu",
            "human:recovery_zheng",
            "human:compliance_lin",
            "organ:expert_sun",
            "organ:expert_wu",
            "organ:expert_zhang",
            "organ:expert_chen",
            "organ:expert_lin",
            "organ:expert_he",
            "organ:expert_gao",
        ):
            rec = rt.actors.get(expected_actor)
            assert rec is not None, f"Missing default actor: {expected_actor}"
            assert rec.rls_tags.get("agency_org") == dom.DEFAULT_AGENCY_ORG

        policy_admin = rt.osdk(_actor("PolicyAdminRole", "human:policy_zhao"))
        acceptance = rt.osdk(_actor("AcceptanceRole", "human:acceptance_qian"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", "human:organizer_chen"))
        approval = rt.osdk(_actor("ApprovalRole", "human:approval_zhou"))
        maker = rt.osdk(_actor("TreasuryMakerRole", "human:maker_li"))
        reviewer = rt.osdk(_actor("TreasuryReviewerRole", "human:reviewer_wang"))
        perf = rt.osdk(_actor("PerformanceRole", "human:perf_liu"))
        recovery = rt.osdk(_actor("RecoveryRole", "human:recovery_zheng"))
        compliance = rt.osdk(_actor("ComplianceRole", "human:compliance_lin"))
        expert_wu = rt.osdk(Actor(actor_id="organ:expert_wu", role="ExpertTerminal", rls_tags=AGENCY_RLS))

        # 2) 验证只读外部服务 ExpertPoolApi 接线畅通且返回强类型中文结构化名册（含实名账号）
        drawn = organizer.call_readonly_service(dom.ExpertPoolApi, "draw_experts", specialty="财政资金评审", count=5)
        assert isinstance(drawn, dom.ExpertDrawResult)
        assert len(drawn.experts) == 5
        assert all(item.expert_actor_id.startswith("organ:expert_") for item in drawn.experts)

        # 3) 全生命周期跑通：政策生效 -> 受理 -> 暗标双人解封 -> 5名实名专家本人签报(中继自动核销)并独立评分 ->
        #    批复公示(GovPortalApi) -> 制单复核拨付(TreasuryPaymentApi) -> 退回零出账 ->
        #    绩效冻结/解冻 -> 追缴入库(TreasuryPaymentApi + GovPortalApi) -> 批复公示岗结项公示(GovPortalApi)
        pol_id = policy_admin.services.invoke(
            dom.GrantService,
            "create_policy",
            name="2026年财政科技与制造专项资金政策",
            min_experts=5,
            max_single_payment=Decimal("4000000.00"),
            matching_ratio=Decimal("0.30"),
        ).return_value["policy_id"]
        policy_admin.services.invoke(dom.GrantService, "publish_policy", policy_id=pol_id)

        proj_id = acceptance.services.invoke(
            dom.GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="某市工信局智能制造中心",
            title="工业母机核心部件攻关专项",
            requested_amount=Decimal("6000000.00"),
            matching_amount=Decimal("3000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(dom.GrantService, "accept_project", proj_id=proj_id)
        organizer.services.invoke(
            dom.GrantService,
            "seal_bid",
            proj_id=proj_id,
            submitter_org="某市工信局智能制造中心",
            quote_amount=Decimal("6000000.00"),
        )
        compliance.services.invoke(
            dom.GrantService, "authorize_bid_opening", proj_id=proj_id, supervisor_token="DUAL-RT-2026"
        )
        organizer.services.invoke(dom.GrantService, "open_bids", proj_id=proj_id, dual_token="DUAL-RT-2026")

        for idx, (exp_name, exp_actor) in enumerate(FIVE_EXPERTS):
            ea_i = organizer.services.invoke(
                dom.GrantService,
                "invite_expert",
                proj_id=proj_id,
                expert_id=exp_name,
                expert_actor_id=exp_actor,
            ).return_value["assignment_id"]
            organizer.services.invoke(dom.GrantService, "accept_expert_invitation", assignment_id=ea_i)
            rec_i = organizer.services.invoke(
                dom.GrantService,
                "create_recusal_workitem",
                assignment_id=ea_i,
                assignee_actor_id=exp_actor,
            ).return_value["item_id"]
            if idx == 0:
                # 孙教授的回避待办吴专家严禁认领
                with pytest.raises(PermissionDeniedError):
                    expert_wu.work_items.start(rec_i)
            exp_sdk = rt.osdk(Actor(actor_id=exp_actor, role="ExpertTerminal", rls_tags=AGENCY_RLS))
            exp_sdk.work_items.start(rec_i)
            exp_sdk.work_items.complete(
                rec_i,
                resolution="无利害关系",
                result_payload={"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
            )
            # ExpertTerminal Post-Commit 回执中继自动触发 ComplianceRole.apply_recusal_receipt！
            rec_after = compliance.objects(dom.ExpertRecusalWorkItem).get(rec_i)
            assert rec_after is not None and rec_after.declared_clear is True and rec_after.relation_hit is False
            organizer.services.invoke(
                dom.GrantService, "record_score", proj_id=proj_id, expert_id=exp_name, score=Decimal("94.00")
            )

        approval.services.invoke(
            dom.GrantService, "approve_project", proj_id=proj_id, approved_amount=Decimal("6000000.00")
        )
        approval.services.invoke(dom.GrantService, "publish_project", proj_id=proj_id)

        # 第一期 300 万拨付 + 一笔 50 万退回（不触发国库外发）
        pay1 = maker.services.invoke(
            dom.GrantService,
            "submit_payment",
            proj_id=proj_id,
            amount=Decimal("3000000.00"),
            batch_no="BATCH-RT-01",
            invoice_no="INV-RT-01",
        ).return_value["payment_id"]
        reviewer.services.invoke(dom.GrantService, "confirm_payment", payment_id=pay1)

        pay_rej = maker.services.invoke(
            dom.GrantService,
            "submit_payment",
            proj_id=proj_id,
            amount=Decimal("500000.00"),
            batch_no="BATCH-RT-REJ",
            invoice_no="INV-RT-REJ",
        ).return_value["payment_id"]
        reviewer.services.invoke(dom.GrantService, "reject_payment", payment_id=pay_rej, reason="发票要素缺失退回")

        # 绩效冻结 100 万 -> 全部解冻 -> 追缴 40 万 -> 批复与公示管理岗结项公示
        perf.services.invoke(
            dom.GrantService,
            "freeze_budget",
            proj_id=proj_id,
            amount=Decimal("1000000.00"),
            report_no="PERF-RT-01",
        )
        perf.services.invoke(
            dom.GrantService,
            "unfreeze_budget",
            proj_id=proj_id,
            amount=Decimal("1000000.00"),
            report_no="PERF-RT-02",
            rectification_note="整改达标全额解冻",
        )
        rc_id = recovery.services.invoke(
            dom.GrantService,
            "open_recovery_case",
            proj_id=proj_id,
            decision_no="CF-RT-2026-01",
            target_amount=Decimal("400000.00"),
            reason="审计核减违规支出40万元",
        ).return_value["case_id"]
        recovery.services.invoke(
            dom.GrantService,
            "recover_funds",
            case_id=rc_id,
            amount=Decimal("400000.00"),
            bank_receipt_no="BK-RT-2026-01",
        )
        approval.services.invoke(dom.GrantService, "close_project", proj_id=proj_id)
        overview = compliance.services.invoke(dom.GrantService, "inspect_project_overview", proj_id=proj_id)
        assert overview["当前阶段"] == "已结项"
        assert overview["累计已拨付金额"] == "2600000.00"
        assert overview["已核销无利害专家数"] == 5

        # 4) 验证公开门户网关无提权、零英文键名且准确返回终态公开结果
        gw = build_gateway(rt)
        pub_list = gw.invoke_service(dom.PublicPortal, "list_public_projects").result
        assert len(pub_list) == 1
        assert pub_list[0]["累计已拨付金额"] == "2600000.00"
        pub_one = gw.invoke_service(dom.PublicPortal, "query_project", proj_id=proj_id).result
        assert pub_one["是否已公开公示"] is True and pub_one["当前阶段"] == "已结项"
        assert "found" not in pub_one

        # 5) 验证独立外部库 adapters.sqlite3 实际落盘与波普尔双世界同态对账 CORROBORATED
        store = getattr(rt, "_treasury_store")
        agg = store.aggregate_snapshot()
        assert agg == {
            "confirmed_payment_count": 1,
            "gross_paid_total": "3000000.00",
            "recovery_count": 1,
            "recovered_total": "400000.00",
            "net_paid_total": "2600000.00",
            "published_notice_projects": 1,
            "closed_notice_projects": 1,
        }

        probe = build_reconciliation_probe(rt)
        rep = DifferentialFalsifier().evaluate(
            rt,
            probe=probe,
            run_bfs_exploration=False,
            run_adversarial=True,
        )
        assert rep.verdict == "CORROBORATED", f"Falsified: {rep.counterexamples}"
        assert not rep.coverage.outbox_failures
        assert rep.adversarial_escapes == 0
        assert rep.dirty_external_writes == 0
        assert not rep.coverage.homomorphism_mismatches
    finally:
        rt.close()

    # 6) 持久化 db_path 双世界 X 光对账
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


def test_m0_card_payment_diff_labels_and_sensory_ratchets(tmp_path: Path) -> None:
    """R1-P1#5 & R1-P2 永久回归：经真实隔离 M0 MCP 会话验证状态标签无追缴错配、无黑话截断、专家抽取收敛与下拉可读性。"""
    db_file = tmp_path / "m0_card_ratchet.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")

    def _open(role: str, actor_id: str, *, surface: str = "role") -> str:
        res = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(RUNTIME_FILE),
                "mode": "live",
                "db_path": str(db_file),
                "surface": surface,
                "role": role,
                "actor_id": actor_id,
                "emit_cards": True,
            },
        )
        assert res["ok"], f"open_session failed for {role}/{actor_id}: {res}"
        return res["data"]["session_id"]

    def _invoke(sid: str, action: str, params: dict[str, object]) -> dict[str, object]:
        res = srv.call_tool("invoke_action", {"session_id": sid, "action": action, "params": params})
        assert res["ok"], f"invoke_action failed for {action}: {res}"
        return res["data"]

    try:
        sid_pol = _open("PolicyAdminRole", "human:policy_zhao")
        sid_acc = _open("AcceptanceRole", "human:acceptance_qian")
        sid_org = _open("ReviewOrganizerRole", "human:organizer_chen")
        sid_app = _open("ApprovalRole", "human:approval_zhou")
        sid_mak = _open("TreasuryMakerRole", "human:maker_li")
        sid_rev = _open("TreasuryReviewerRole", "human:reviewer_wang")
        sid_cmp = _open("ComplianceRole", "human:compliance_lin")

        # 1) 标题去黑话且不超 20 字避免截断；政策制定岗工作台不再混入无关的 ExpertPoolApi 按钮
        pol_card = srv.call_tool("get_role_handbook", {"session_id": sid_pol})["data"]["card"]
        onto_lbl = pol_card["payload"]["ontology_label"]
        assert "本体" not in onto_lbl and len(onto_lbl) <= 20
        pol_ro = {f"{x['service']}.{x['operation']}" for x in pol_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "ExpertPoolApi.draw_experts" not in pol_ro

        org_card = srv.call_tool("get_role_handbook", {"session_id": sid_org})["data"]["card"]
        org_ro = {f"{x['service']}.{x['operation']}" for x in org_card["payload"]["shortcuts"]["readonly_ops"]}
        assert "ExpertPoolApi.draw_experts" in org_ro

        # 2) 专家抽取只读卡片返回字段标签全部汉化，无英文列名泄露
        draw_res = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid_org,
                "service": "ExpertPoolApi",
                "operation": "draw_experts",
                "params": {"specialty": "财政资金评审", "count": 5},
            },
        )
        assert draw_res["ok"]
        ret_lbls = draw_res["data"]["card"]["payload"]["return_field_labels"]
        for en_k in ("specialty", "requested_count", "experts", "expert_code", "expert_name", "expert_actor_id"):
            assert en_k in ret_lbls and any("\u4e00" <= ch <= "\u9fff" for ch in ret_lbls[en_k])

        # 3) 走到国库支付复核，验证 PaymentReviewWorkItem 变更对比原状态为「待处理」而非「追缴执行中」
        pol_id = _invoke(sid_pol, "GrantService.create_policy", {"name": "感官回归政策"})["result"]["return_value"]["policy_id"]
        _invoke(sid_pol, "GrantService.publish_policy", {"policy_id": pol_id})
        proj_id = _invoke(
            sid_acc,
            "GrantService.create_project",
            {
                "policy_id": pol_id,
                "applicant_org": "市公交集团",
                "title": "充换电基础设施升级专项",
                "requested_amount": "5000000.00",
                "matching_amount": "2500000.00",
            },
        )["result"]["return_value"]["proj_id"]
        _invoke(sid_acc, "GrantService.accept_project", {"proj_id": proj_id})
        _invoke(
            sid_org,
            "GrantService.seal_bid",
            {"proj_id": proj_id, "submitter_org": "市公交集团", "quote_amount": "5000000.00"},
        )
        _invoke(
            sid_cmp,
            "GrantService.authorize_bid_opening",
            {"proj_id": proj_id, "supervisor_token": "SUP-CARD-2026"},
        )
        _invoke(sid_org, "GrantService.open_bids", {"proj_id": proj_id, "dual_token": "SUP-CARD-2026"})

        for exp_name, exp_actor in FIVE_EXPERTS:
            ea_i = _invoke(
                sid_org,
                "GrantService.invite_expert",
                {"proj_id": proj_id, "expert_id": exp_name, "expert_actor_id": exp_actor},
            )["result"]["return_value"]["assignment_id"]
            _invoke(sid_org, "GrantService.accept_expert_invitation", {"assignment_id": ea_i})
            rec_i = _invoke(
                sid_org,
                "GrantService.create_recusal_workitem",
                {"assignment_id": ea_i, "assignee_actor_id": exp_actor},
            )["result"]["return_value"]["item_id"]
            sid_exp = _open("ExpertTerminal", exp_actor, surface="mailbox")
            assert srv.call_tool("work_items", {"session_id": sid_exp, "op": "start", "item_id": rec_i})["ok"]
            assert srv.call_tool(
                "work_items",
                {
                    "session_id": sid_exp,
                    "op": "complete",
                    "item_id": rec_i,
                    "resolution": "无利害关系",
                    "result_payload": {"declared_clear": True, "relation_hit": False, "relation_note": "自查清白"},
                },
            )["ok"]
            _invoke(sid_org, "GrantService.record_score", {"proj_id": proj_id, "expert_id": exp_name, "score": "92.00"})

        # 4) 验证合规岗「核销回避声明回执」下拉选项展示专家姓名与项目名称，零英文角色名
        rec_form_res = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_cmp, "action": "GrantService.apply_recusal_receipt", "form_only": True},
        )
        assert rec_form_res["ok"]
        rec_opts = rec_form_res["data"]["card"]["payload"]["input_schema"]["properties"]["item_id"]["x-oo-options"]
        assert len(rec_opts) == 5
        assert all("ReviewOrganizerRole" not in o["label"] and "ComplianceRole" not in o["label"] for o in rec_opts)
        assert any("孙教授" in o["label"] and "充换电基础设施升级专项" in o["label"] for o in rec_opts)

        # 5) 批复公示 -> 制单 -> 复核预演卡片检查 PaymentReviewWorkItem 的 OPEN 状态映射绝不为「追缴执行中」
        _invoke(sid_app, "GrantService.approve_project", {"proj_id": proj_id, "approved_amount": "5000000.00"})
        _invoke(sid_app, "GrantService.publish_project", {"proj_id": proj_id})
        pay_id = _invoke(
            sid_mak,
            "GrantService.submit_payment",
            {
                "proj_id": proj_id,
                "amount": "2000000.00",
                "batch_no": "BATCH-CARD-01",
                "invoice_no": "INV-CARD-01",
            },
        )["result"]["return_value"]["payment_id"]

        preview_res = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_rev, "action": "GrantService.confirm_payment", "params": {"payment_id": pay_id}},
        )
        assert preview_res["ok"]
        preview_card = preview_res["data"]["card"]
        assert preview_card["payload"]["state_labels"].get("OPEN") == "待处理"
        assert preview_card["payload"]["state_labels"].get("OPEN") != "追缴执行中"
        prw_diffs = [d for d in preview_card["payload"]["diffs"] if d["entity_type"] == "PaymentReviewWorkItem"]
        assert len(prw_diffs) == 1
        assert prw_diffs[0]["state_labels"]["OPEN"] == "待处理"
        assert prw_diffs[0]["state_labels"]["COMPLETED"] == "已完成"

        # 6) 销毁密封件按钮具备二次确认门禁
        shred_res = srv.call_tool(
            "dry_run_action",
            {"session_id": sid_org, "action": "GrantService.shred_bid", "form_only": True},
        )
        assert shred_res["ok"]
        assert shred_res["data"]["card"]["payload"]["requires_confirm"] is True
    finally:
        srv.session_manager.close_all()


def test_negative_recusal_relay_and_toctou_timestamp_safety(tmp_path: Path) -> None:
    """验证利害关系回避回执 Post-Commit 自动退席，以及 dry_run -> commit 时间戳防误报。"""
    db_file = tmp_path / "brain_reg.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        policy_admin = rt.osdk(_actor("PolicyAdminRole", "human:policy_zhao"))
        acceptance = rt.osdk(_actor("AcceptanceRole", "human:acceptance_qian"))
        organizer = rt.osdk(_actor("ReviewOrganizerRole", "human:organizer_chen"))
        compliance = rt.osdk(_actor("ComplianceRole", "human:compliance_lin"))
        expert_wu = rt.osdk(Actor(actor_id="organ:expert_wu", role="ExpertTerminal", rls_tags=AGENCY_RLS))

        # dry_run -> sleep -> commit with expected_diff_hash 不因 effective_from/retired_at 时间戳漂移失败
        pol_id = policy_admin.services.invoke(dom.GrantService, "create_policy", name="TOCTOU回归政策").return_value["policy_id"]
        dry_pub = policy_admin.actions.dry_run("GrantService.publish_policy", policy_id=pol_id)
        time.sleep(0.02)
        pub_res = policy_admin.actions.invoke(
            "GrantService.publish_policy",
            expected_diff_hash=dry_pub.diff_hash,
            policy_id=pol_id,
        )
        assert pub_res.status == "COMMITTED"

        proj_id = acceptance.services.invoke(
            dom.GrantService,
            "create_project",
            policy_id=pol_id,
            applicant_org="关联企业测试单位",
            title="回避中继测试项目",
            requested_amount=Decimal("2000000.00"),
            matching_amount=Decimal("1000000.00"),
        ).return_value["proj_id"]
        acceptance.services.invoke(dom.GrantService, "accept_project", proj_id=proj_id)
        ea_wu = organizer.services.invoke(
            dom.GrantService,
            "invite_expert",
            proj_id=proj_id,
            expert_id="吴专家",
            expert_actor_id="organ:expert_wu",
        ).return_value["assignment_id"]
        organizer.services.invoke(dom.GrantService, "accept_expert_invitation", assignment_id=ea_wu)

        rec_id = organizer.services.invoke(
            dom.GrantService,
            "create_recusal_workitem",
            assignment_id=ea_wu,
            assignee_actor_id="organ:expert_wu",
        ).return_value["item_id"]
        expert_wu.work_items.start(rec_id)
        expert_wu.work_items.complete(
            rec_id,
            resolution="存在亲属任职需回避",
            result_payload={"declared_clear": False, "relation_hit": True, "relation_note": "直系亲属在申报单位任职"},
        )
        # Post-Commit 回执中继自动将 ExpertAssignment 置为 RECUSED！
        assert compliance.objects(dom.ExpertAssignment).get(ea_wu).status == "RECUSED"
        assert compliance.objects(dom.ExpertRecusalWorkItem).get(rec_id).relation_hit is True
    finally:
        rt.close()

    # 零参 build_runtime() 离线隔离冒烟验证
    rt_zero = build_runtime()
    try:
        assert rt_zero.actors.get("human:compliance_lin") is not None
        for aid in (
            "organ:expert_sun",
            "organ:expert_wu",
            "organ:expert_zhang",
            "organ:expert_chen",
            "organ:expert_lin",
            "organ:expert_he",
            "organ:expert_gao",
        ):
            assert rt_zero.actors.get(aid) is not None
    finally:
        rt_zero.close()
