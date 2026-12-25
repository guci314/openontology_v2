"""企业物料管理、采购与三单校验（ERP MM）运行态接线、双世界总账/WMS/银企对账与零死信回归测试。"""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path

import pytest

from examples.erp_mm.domain import erp_mm_domain as dom
from examples.erp_mm.runtime import (
    ErpExternalLedgerStore,
    build_gateway,
    build_reconciliation_probe,
    build_runtime,
)
from openontology import Actor
from openontology.errors import NotFoundError, PermissionDeniedError
from openontology.runtime.falsifier import DifferentialFalsifier

ORG_RLS = {"org_code": dom.DEFAULT_ORG_CODE}
RUNTIME_FILE = Path(__file__).resolve().parents[1] / "runtime" / "erp_mm_runtime.py"


def _actor(role: str, actor_id: str | None = None) -> Actor:
    return Actor(actor_id=actor_id or f"test:{role}", role=role, rls_tags=ORG_RLS)


def test_runtime_wiring_outbox_relay_and_persisted_reconciliation(tmp_path: Path) -> None:
    db_file = tmp_path / "brain.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        # 1) Verify default Chinese roster covers all internal roles & organ terminals (2 directors for isolation)
        assert rt.actors.get("human:buyer_chen") is not None
        assert rt.actors.get("human:manager_wang") is not None
        assert rt.actors.get("human:warehouse_zhao") is not None
        assert rt.actors.get("human:ap_li") is not None
        assert rt.actors.get("human:compliance_sun") is not None
        assert rt.actors.get("organ:director_zhou") is not None
        assert rt.actors.get("organ:director_lin") is not None
        assert rt.actors.get("organ:auditor_xu") is not None

        comp = rt.osdk(_actor("MmComplianceRole", "human:compliance_sun"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole", "human:manager_wang"))
        buyer = rt.osdk(_actor("MmBuyerRole", "human:buyer_chen"))
        wh = rt.osdk(_actor("MmWarehouseRole", "human:warehouse_zhao"))
        ap = rt.osdk(_actor("MmApAccountantRole", "human:ap_li"))
        dir_zhou = rt.osdk(Actor(actor_id="organ:director_zhou", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))
        dir_lin = rt.osdk(Actor(actor_id="organ:director_lin", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))

        pol_id = comp.services.invoke(
            dom.MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
            split_po_window_days=30,
        ).return_value["内控政策编号"]
        sup_id = mgr.services.invoke(
            dom.MmProcurementService,
            "register_supplier",
            name="华东精密供应链有限公司",
            credit_limit=Decimal("5000000.00"),
            bank_account="6222021001999988881",
        ).return_value["供应商编号"]
        mat_id = buyer.services.invoke(
            dom.MmProcurementService,
            "register_material",
            material_code="RM-320",
            name="精密合金棒材",
            standard_price=Decimal("30.00"),
        ).return_value["物料主档编号"]

        # 2) Large PO (600,000 >= 500,000) -> DirectorApprovalTerminal Post-Commit relay auto-approves!
        po_large = buyer.services.invoke(
            dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            warehouse_code="W01",
            ordered_qty=20000,
            unit_price=Decimal("30.00"),
        ).return_value["采购订单编号"]
        sub_res = buyer.services.invoke(
            dom.MmProcurementService,
            "submit_purchase_order",
            po_id=po_large,
            director_actor_id="organ:director_zhou",
        ).return_value
        wi_po = sub_res["总监特批工单号"]

        # Personal real-name isolation on DirectorApprovalTerminal
        with pytest.raises(PermissionDeniedError):
            dir_lin.work_items.start(wi_po)

        dir_zhou.work_items.start(wi_po)
        dir_zhou.work_items.complete(
            wi_po,
            resolution="大额战略采购同意放行",
            result_payload={"approved": True, "comment": "核验年度框架协议通过"},
        )
        # Post-Commit relay MUST have auto-approved PO without manual compliance invocation!
        po_after = buyer.objects(dom.MmPurchaseOrder).get(po_large)
        assert po_after.status == "APPROVED"
        assert po_after.approved_by == "organ:director_zhou"

        # 3) MIGO Receipt (500) + MIGO Return (50) + Stock Transfer (W01 -> W02: 100)
        wh.services.invoke(
            dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po_large,
            quantity=500,
            accounting_period="2026-11",
            qc_certificate_no="QC-RT-01",
        )
        wh.services.invoke(
            dom.MmProcurementService,
            "post_return_to_supplier",
            po_id=po_large,
            quantity=50,
            accounting_period="2026-11",
            reason="抽检50件外观划伤退货",
        )
        wh.services.invoke(
            dom.MmProcurementService,
            "post_stock_transfer",
            material_id=mat_id,
            from_warehouse="W01",
            to_warehouse="W02",
            quantity=100,
        )

        # 4) MIRO Invoice #1 within tolerance (250 @ 30.00 = 7,500.00) -> auto-clears GR/IR & creates AP
        iv1_res = ap.services.invoke(
            dom.MmProcurementService,
            "verify_invoice",
            po_id=po_large,
            invoice_no="FP-RT-001",
            invoice_qty=250,
            invoice_unit_price=Decimal("30.00"),
            accounting_period="2026-12",
        ).return_value
        ap1_id = iv1_res["应付分录编号"]

        # 5) MIRO Invoice #2 over tolerance (200 @ 31.50 = 6,300.00, +5% > 2%) -> BLOCKED -> Director relay auto-posts!
        iv2_res = ap.services.invoke(
            dom.MmProcurementService,
            "verify_invoice",
            po_id=po_large,
            invoice_no="FP-RT-002",
            invoice_qty=200,
            invoice_unit_price=Decimal("31.50"),
            accounting_period="2026-12",
            director_actor_id="organ:director_zhou",
        ).return_value
        assert iv2_res["校验状态"] == "超容差冻结待批"
        wi_iv = iv2_res["总监特批工单号"]

        dir_zhou.work_items.start(wi_iv)
        dir_zhou.work_items.complete(
            wi_iv,
            resolution="同意超容差价差300元入账PPV",
            result_payload={"approved": True, "comment": "特种合金市场调价已核实"},
        )
        # Post-Commit relay auto-posted IV2, cleared remaining GR/IR to 0.00, and created AP2!
        assert ap.objects(dom.MmInvoiceVerification).get(iv2_res["发票校验单号"]).status == "POSTED"
        assert ap.objects(dom.MmGrIrLedger).filter(po_id=po_large)[0].open_balance == Decimal("0.00")

        # 6) PaymentGatewayApi partial + full payment on AP1
        ap.services.invoke(dom.MmProcurementService, "pay_payable", payable_id=ap1_id, pay_amount=Decimal("3000.00"))
        ap.services.invoke(dom.MmProcurementService, "pay_payable", payable_id=ap1_id, pay_amount=Decimal("4500.00"))
        assert ap.objects(dom.MmPayableLedger).get(ap1_id).status == "PAID"

        # 7) Public RuntimeGateway returns orders & payables cleanly without privilege escalation
        gw = build_gateway(rt)
        pub_orders = gw.invoke_service(dom.MmSupplierPortalService, "list_supplier_orders", supplier_id=sup_id).result
        pub_payables = gw.invoke_service(dom.MmSupplierPortalService, "list_supplier_payables", supplier_id=sup_id).result
        assert len(pub_orders) == 1 and pub_orders[0]["已核销发票数量"] == 450
        assert len(pub_payables) == 2

        # 8) Verify all 6 external tables in adapters.sqlite3 have physical writes
        store: ErpExternalLedgerStore = getattr(rt, "_erp_ext_store")
        phys = store.physical_tables_snapshot()
        for tbl in ErpExternalLedgerStore.EXPECTED_TABLES:
            assert tbl in phys and phys[tbl]["row_count"] > 0, f"External table {tbl} missing writes: {phys}"

        # 9) Popperian Dual-World Homomorphism & ΔS_ext zero-mismatch verification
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

    # 10) Persisted db_path X-ray via openontology_fde MCP tool clones sibling adapters.sqlite3 and stays CORROBORATED!
    from openontology.mcp.fde_tools import verify_differential_falsification as mcp_verify_df

    xray = mcp_verify_df(
        runtime_module=str(RUNTIME_FILE),
        db_path=str(db_file),
        require_probe=True,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert xray["verdict"] == "CORROBORATED", f"Persisted db_path X-ray mismatch: {xray['counterexamples']}"
    assert xray["coverage"]["homomorphism_mismatch_count"] == 0
    assert xray["coverage"]["outbox_failure_count"] == 0


def test_toctou_dry_run_timestamps_sod_and_m0_friendly_rendering(tmp_path: Path) -> None:
    """验证 dry_run->sleep->commit 无时间戳 TOCTOU 误报、二道防线越权拦截与中文 M0 渲染。"""
    from openontology.mcp._m0_worker_helpers import format_object_label, friendly_error
    from openontology.mcp.fde_tools import list_unbound_targets, verify_wiring

    wiring = verify_wiring(runtime_module=str(RUNTIME_FILE))
    assert wiring["ok"] is True
    unbound = list_unbound_targets(runtime_module=str(RUNTIME_FILE))
    assert unbound["unbound_count"] == 0 and unbound["ready"] is True

    db_file = tmp_path / "brain_reg.sqlite3"
    rt = build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        comp = rt.osdk(_actor("MmComplianceRole"))

        dry_create = comp.actions.dry_run(
            "MmProcurementService.create_policy",
            policy_name="防TOCTOU回归政策",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
        )
        time.sleep(0.02)
        committed = comp.actions.invoke(
            "MmProcurementService.create_policy",
            expected_diff_hash=dry_create.diff_hash,
            policy_name="防TOCTOU回归政策",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
        )
        assert committed.status == "COMMITTED"
        pol_id = committed.return_value["内控政策编号"]

        dry_retire = comp.actions.dry_run("MmProcurementService.retire_policy", policy_id=pol_id)
        time.sleep(0.02)
        retired = comp.actions.invoke(
            "MmProcurementService.retire_policy",
            expected_diff_hash=dry_retire.diff_hash,
            policy_id=pol_id,
        )
        assert retired.status == "COMMITTED"

        # Friendly Chinese NotFoundError rendering
        code, msg = friendly_error(
            NotFoundError("MmPurchaseOrder:PO-999 not found"),
            entity_labels={"MmPurchaseOrder": "采购订单单据"},
        )
        assert code == "NOT_FOUND"
        assert "MmPurchaseOrder" not in msg
        assert "PO-999" in msg and "采购订单单据" in msg

        # Object label renders material_name cleanly without timestamp truncation or raw actor_id
        lbl = format_object_label(
            dom.MmPurchaseOrder,
            {
                "id": "PO-001",
                "material_name": "精密合金棒材",
                "order_label": "总额¥600,000.00",
                "created_by": "human:buyer_chen",
                "submitted_at": "2026-12-25T03:00:00+00:00",
                "status": "APPROVED",
            },
            {},
        )
        assert "精密合金棒材" in lbl
        assert "总额¥600,000.00" in lbl
        assert "human:" not in lbl
        assert "+00:0" not in lbl
        assert "T03:00" not in lbl
    finally:
        rt.close()


def test_r1_ratchet_m0_director_dropdown_isolation_chinese_ui_and_100pct_reachability(tmp_path: Path) -> None:
    """R1 全量棘轮回归：
    1) 总监特批下拉框严格仅含采购总监（零许建国/审计员泄露）+ 运行态 ActorDirectory 白名单硬拦截任意跨终端账号；
    2) 5 岗位 × 24 动作 100% M0 UI 可达性 + 多状态 Ref.where 下拉过滤精确生效；
    3) 全工作台零英文内部账号/类名/字段名/状态码外露，顶栏标题零截断，公开服务台零泄露已否决/未生效订单。
    """
    import re

    from openontology.errors import InvariantError
    from openontology.mcp._m0_worker import M0SessionWorker
    from openontology.mcp._m0_worker_helpers import available_entity_actions
    from openontology.runtime.loader import load_fresh_runtime_module

    db_file = tmp_path / "r1_ratchet.sqlite3"
    role_roster = (
        ("MmBuyerRole", "human:buyer_chen"),
        ("MmProcurementManagerRole", "human:manager_wang"),
        ("MmWarehouseRole", "human:warehouse_zhao"),
        ("MmApAccountantRole", "human:ap_li"),
        ("MmComplianceRole", "human:compliance_sun"),
    )

    # 1) 运行态 ActorDirectory 白名单硬拦截 + 构建多状态数据集（经 load_fresh_runtime_module 加载，确保与前序 verify_wiring 同进程执行顺序无关）
    rt_mod = load_fresh_runtime_module(RUNTIME_FILE)
    fresh_dom = rt_mod.dom
    rt = rt_mod.build_runtime(db_url=f"sqlite:///{db_file}", adapter_state_dir=tmp_path)
    try:
        admin = Actor(actor_id="system:test", role="admin")
        rt.actors.register(
            display_name="匿名审计员",
            actor_id="organ:neutral_watcher",
            target_name="AuditSupervisionTerminal",
            target_kind="organ",
            rls_tags=ORG_RLS,
            by_actor=admin,
        )
        comp = rt.osdk(_actor("MmComplianceRole", "human:compliance_sun"))
        mgr = rt.osdk(_actor("MmProcurementManagerRole", "human:manager_wang"))
        buyer = rt.osdk(_actor("MmBuyerRole", "human:buyer_chen"))
        wh = rt.osdk(_actor("MmWarehouseRole", "human:warehouse_zhao"))
        ap = rt.osdk(_actor("MmApAccountantRole", "human:ap_li"))
        dir_zhou = rt.osdk(Actor(actor_id="organ:director_zhou", role="DirectorApprovalTerminal", rls_tags=ORG_RLS))

        pol_id = comp.services.invoke(
            fresh_dom.MmProcurementService,
            "create_policy",
            price_tolerance_pct=Decimal("2.00"),
            large_po_threshold=Decimal("500000.00"),
        ).return_value["内控政策编号"]
        sup_id = mgr.services.invoke(
            fresh_dom.MmProcurementService,
            "register_supplier",
            name="上海精密轴承制造有限公司",
            credit_limit=Decimal("5000000.00"),
            bank_account="6222021001888877776",
        ).return_value["供应商编号"]
        sup_unfreeze_id = mgr.services.invoke(
            fresh_dom.MmProcurementService,
            "register_supplier",
            name="待复核解冻测试供应商",
            credit_limit=Decimal("1000000.00"),
        ).return_value["供应商编号"]
        comp.services.invoke(fresh_dom.MmProcurementService, "freeze_supplier", supplier_id=sup_unfreeze_id, reason="质检抽查冻结")
        mgr.services.invoke(
            fresh_dom.MmProcurementService,
            "request_supplier_unfreeze",
            supplier_id=sup_unfreeze_id,
            rectification_note="整改验收通过申请解冻",
        )
        mat_id = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "register_material",
            material_code="MAT-BRG-6205",
            name="深沟球轴承6205-2RS",
            unit="套",
            standard_price=Decimal("100.00"),
        ).return_value["物料主档编号"]

        # 建多笔不同状态订单用于下拉过滤与公开台口径验证
        po_draft = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=100,
            unit_price=Decimal("100.00"),
        ).return_value["采购订单编号"]

        po_large_approved = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=6000,
            unit_price=Decimal("100.00"),
        ).return_value["采购订单编号"]

        # 运行态白名单拦截不含 "audit" 字样的跨终端账号 & 不存在的总监账号
        for bad_dir in ("organ:auditor_xu", "organ:neutral_watcher", "organ:director_ghost"):
            with pytest.raises(InvariantError) as exc_rt:
                buyer.services.invoke(
                    fresh_dom.MmProcurementService,
                    "submit_purchase_order",
                    po_id=po_large_approved,
                    director_actor_id=bad_dir,
                )
            assert exc_rt.value.code == "INVALID_DIRECTOR_ASSIGNEE"

        # 合法派发给周志远 -> 办结放行
        wi_ok = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "submit_purchase_order",
            po_id=po_large_approved,
            director_actor_id="organ:director_zhou",
        ).return_value["总监特批工单号"]
        dir_zhou.work_items.start(wi_ok)
        dir_zhou.work_items.complete(wi_ok, resolution="同意放行", result_payload={"approved": True, "comment": "同意"})

        # 再建一笔 55 万大额订单并由周志远否决（验证公开台零泄露）
        po_large_rejected = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "create_purchase_order",
            supplier_id=sup_id,
            material_id=mat_id,
            policy_id=pol_id,
            ordered_qty=5500,
            unit_price=Decimal("100.00"),
        ).return_value["采购订单编号"]
        wi_rej = buyer.services.invoke(
            fresh_dom.MmProcurementService,
            "submit_purchase_order",
            po_id=po_large_rejected,
            director_actor_id="organ:director_zhou",
        ).return_value["总监特批工单号"]
        dir_zhou.work_items.start(wi_rej)
        dir_zhou.work_items.reject(wi_rej, reason="预算否决")

        # 收货 200 套 + 容差内开票 100 套（剩余 100 套未开票，便于测试发票校验与预演）
        wh.services.invoke(
            fresh_dom.MmProcurementService,
            "post_goods_receipt",
            po_id=po_large_approved,
            quantity=200,
            qc_certificate_no="QC-6205",
        )
        iv_ok = ap.services.invoke(
            fresh_dom.MmProcurementService,
            "verify_invoice",
            po_id=po_large_approved,
            invoice_no="INV-2026-RATCHET",
            invoice_qty=100,
            invoice_unit_price=Decimal("101.50"),
        ).return_value
        ap_id = iv_ok["应付分录编号"]

        # 验证对外公开服务台严格仅展示已生效订单 po_large_approved，彻底过滤草稿与总监已否决订单
        gw = rt_mod.build_gateway(rt)
        pub_orders = gw.invoke_service(fresh_dom.MmSupplierPortalService, "list_supplier_orders", supplier_id=sup_id).result
        assert [r["采购订单编号"] for r in pub_orders] == [po_large_approved]
    finally:
        rt.close()

    def _open_worker(role: str, actor_id: str, *, surface: str = "role", mode: str = "live") -> M0SessionWorker:
        return M0SessionWorker(
            {
                "session_id": f"ratchet_{role}_{mode}",
                "runtime_module": str(RUNTIME_FILE),
                "mode": mode,
                "db_url": f"sqlite:///{db_file}",
                "adapter_state_dir": str(tmp_path),
                "surface": surface,
                "role": role,
                "actor_id": actor_id,
                "allow_admin": True,
            }
        )

    # 2) 5 岗位 × 全实体 100% M0 UI 动作可达性 + 顶栏业务名零截断
    for rname, aid in role_roster:
        w = _open_worker(rname, aid)
        try:
            hb = w.get_role_handbook()
            card_payload = hb["card"]["payload"]
            onto_lbl = card_payload["ontology_label"]
            assert onto_lbl == "企业物料管理、采购与三单校验"
            assert "…" not in onto_lbl and "..." not in onto_lbl
            reachable = {x["name"] for x in card_payload["shortcuts"]["write_ops"]}
            for ename, ecls in w.runtime.ontology.entities.items():
                if ename == "WorkItem":
                    continue
                states = list(ecls.__oo_transitions__.keys()) if ecls.__oo_transitions__ else [""]
                for st in states:
                    fake_item = {ecls.primary_key_name(): "DUMMY-1", "status": st}
                    for act in available_entity_actions(w, ecls, "DUMMY-1", fake_item):
                        reachable.add(act["action"])
            declared = set(w.runtime.ontology.roles[rname].allowed_actions)
            unreachable = sorted(declared - reachable)
            assert not unreachable, f"Role {rname} has UI-unreachable actions: {unreachable}"
        finally:
            w.runtime.close()

    # 3) 验证「提交采购订单送审」与「执行供应商发票三单校验」总监下拉框严格只含采购总监（零许建国/零匿名审计员！）
    for rname, aid, action_name in (
        ("MmBuyerRole", "human:buyer_chen", "MmProcurementService.submit_purchase_order"),
        ("MmApAccountantRole", "human:ap_li", "MmProcurementService.verify_invoice"),
    ):
        w = _open_worker(rname, aid)
        try:
            form = w.dry_run_action({"action": action_name, "params": {}, "form_only": True})
            opts = form["input_schema"]["properties"]["director_actor_id"]["x-oo-options"]
            opt_vals = {o["value"] for o in opts}
            opt_labels = " | ".join(o["label"] for o in opts)
            assert opt_vals == {"organ:director_zhou", "organ:director_lin"}, f"{action_name} leaked options: {opts}"
            assert "organ:auditor_xu" not in opt_vals
            assert "organ:neutral_watcher" not in opt_vals
            assert "许建国" not in opt_labels
            assert "周志远" in opt_labels and "林海峰" in opt_labels
        finally:
            w.runtime.close()

    # 4) 验证采购经理审批表单文案已修正「职责分离」（绝无「证照分离」错别字）
    w_mgr_chk = _open_worker("MmProcurementManagerRole", "human:manager_wang")
    try:
        approve_form = w_mgr_chk.dry_run_action(
            {"action": "MmProcurementService.approve_purchase_order", "params": {}, "form_only": True}
        )
        desc = approve_form["card"]["payload"]["target"]["description"]
        assert "职责分离" in desc and "证照分离" not in desc
    finally:
        w_mgr_chk.runtime.close()

    # 5) 真实 M0 会话巡检：下拉过滤、摘要零英文账号、执行结果零英文键/状态码、沙盘预演纯中文
    forbidden_ui_tokens = (
        "human:",
        "organ:",
        "DIRECTOR:",
        "MmBuyerRole",
        "MmComplianceRole",
        "invoice_id",
        "payable_id",
        "gr_ir_open_balance",
        "po_status",
        "stock_on_hand",
        "supplier_id",
        "audit_work_item_id",
        "review_compliance_alert",
        "review_procurement_exception",
        "FULLY_RECEIVED",
        "PARTIALLY_RECEIVED",
        "BLOCKED_FOR_PAYMENT",
    )

    # 采购员：撤销下拉只包含草稿/未收货订单（不含已否决与已部分收货订单！）
    w_buyer = _open_worker("MmBuyerRole", "human:buyer_chen")
    try:
        cancel_form = w_buyer.dry_run_action({"action": "MmProcurementService.cancel_purchase_order", "params": {}, "form_only": True})
        cancel_opts = cancel_form["input_schema"]["properties"]["po_id"]["x-oo-options"]
        assert {o["value"] for o in cancel_opts} == {po_draft}
    finally:
        w_buyer.runtime.close()

    # 仓库岗：收货与退货下拉过滤 + PO 摘要显示「总额¥」且零 human:buyer_chen
    w_wh = _open_worker("MmWarehouseRole", "human:warehouse_zhao")
    try:
        gr_form = w_wh.dry_run_action({"action": "MmProcurementService.post_goods_receipt", "params": {}, "form_only": True})
        gr_opts = gr_form["input_schema"]["properties"]["po_id"]["x-oo-options"]
        assert {o["value"] for o in gr_opts} == {po_large_approved}
        for o in gr_opts:
            assert "总额¥600,000.00" in o["label"]
            assert "¥100.00" not in o["label"]
            for tok in forbidden_ui_tokens:
                assert tok not in o["label"], f"PO dropdown leaked {tok!r}: {o['label']}"

        ret_form = w_wh.dry_run_action({"action": "MmProcurementService.post_return_to_supplier", "params": {}, "form_only": True})
        ret_opts = ret_form["input_schema"]["properties"]["po_id"]["x-oo-options"]
        assert {o["value"] for o in ret_opts} == {po_large_approved}
    finally:
        w_wh.runtime.close()

    # 财务岗：三单校验预演卡片执行结果区零英文程序字段/状态码 + 付款结果状态为「待付款」而非「待处理」 + 全景看板无 GR_IR 下划线
    w_ap = _open_worker("MmApAccountantRole", "human:ap_li", mode="sandbox")
    try:
        iv_prev = w_ap.dry_run_action(
            {
                "action": "MmProcurementService.verify_invoice",
                "params": {
                    "po_id": po_large_approved,
                    "invoice_no": "INV-SB-PREVIEW-01",
                    "invoice_qty": 100,
                    "invoice_unit_price": "101.50",
                    "accounting_period": "2026-12",
                },
            }
        )
        iv_ret = iv_prev["card"]["payload"]["return_value"]
        assert iv_ret["校验状态"] == "已过账清减"
        assert iv_ret["采购订单状态"] == "部分收货"
        for k, v in iv_ret.items():
            assert not re.match(r"^[a-z_]+$", str(k)), f"English key leaked in verify_invoice return_value: {k}"
            for tok in forbidden_ui_tokens + ("CLOSED", "OPEN", "POSTED"):
                assert str(v) != tok and tok not in str(k), f"Leaked {tok!r} in {k}={v}"

        pay_prev = w_ap.dry_run_action(
            {
                "action": "MmProcurementService.pay_payable",
                "params": {"payable_id": ap_id, "pay_amount": "6000.00"},
            }
        )
        pay_ret = pay_prev["card"]["payload"]["return_value"]
        assert pay_ret["应付状态"] == "待付款"
        assert pay_ret["当前应付余额（元）"] == "4,150.00"
        for k, v in pay_ret.items():
            assert not re.match(r"^[a-z_]+$", str(k)), f"English key leaked in pay_payable return_value: {k}"
            for tok in forbidden_ui_tokens + ("CLOSED", "OPEN", "POSTED"):
                assert str(v) != tok and tok not in str(k), f"Leaked {tok!r} in {k}={v}"

        ov = w_ap.call_readonly_service(
            {"service": "MmProcurementService", "operation": "inspect_order_overview", "params": {"po_id": po_large_approved}}
        )
        ov_ret = ov["card"]["payload"]["return_value"]
        assert "货到票未到暂估未清余额（GR/IR）" in ov_ret
        assert "GR_IR未清挂账余额" not in ov_ret

        # 验证详情页 PO 关联链接不含 human:buyer_chen，且审批放行人映射为「周志远」
        po_detail = w_ap.query_objects({"entity": "MmPurchaseOrder", "where": {"id": po_large_approved}})
        assert po_detail["card"]["payload"]["actor_labels"]["organ:director_zhou"] == "周志远"
        ap_detail = w_ap.query_objects({"entity": "MmPayableLedger", "where": {"id": ap_id}})
        for fld in ap_detail["card"]["payload"]["fields"]:
            if fld["name"] == "po_id":
                assert "human:" not in str(fld.get("display_value") or "")
                assert "总额¥600,000.00" in str(fld.get("display_value") or "")
            if fld["name"] == "payable_amount":
                assert fld["label"] == "入账应付金额（元）"
    finally:
        w_ap.runtime.close()

    # 合规岗：核销特批工单下拉严格过滤已核销记录；解冻复核供应商下拉零 human:manager_wang；冻结供应商 diff 零 review_compliance_alert
    w_comp = _open_worker("MmComplianceRole", "human:compliance_sun")
    try:
        apply_form = w_comp.dry_run_action(
            {"action": "MmProcurementService.apply_director_approval_receipt", "params": {}, "form_only": True}
        )
        assert apply_form["input_schema"]["properties"]["item_id"]["x-oo-options"] == []

        unfrz_form = w_comp.dry_run_action(
            {"action": "MmProcurementService.approve_supplier_unfreeze", "params": {}, "form_only": True}
        )
        unfrz_opts = unfrz_form["input_schema"]["properties"]["supplier_id"]["x-oo-options"]
        assert {o["value"] for o in unfrz_opts} == {sup_unfreeze_id}
        for o in unfrz_opts:
            assert "human:" not in o["label"], f"Supplier UNFREEZE_PENDING dropdown leaked actor_id: {o['label']}"

        # 验证 WorkItem 对象摘要格式：无 MmBuyerRole / MmComplianceRole
        wi_cls = w_comp.runtime.ontology.entities["MmDirectorApprovalWorkItem"]
        wi_lbl = w_comp._format_object_label(
            wi_cls,
            {
                "item_id": "DAW-001",
                "title": "大额采购特批·PO-004",
                "amount_label": "总额¥600,000.00",
                "from_role": "MmBuyerRole",
                "reply_role": "MmComplianceRole",
                "status": "COMPLETED",
            },
        )
        assert "大额采购特批·PO-004" in wi_lbl and "总额¥600,000.00" in wi_lbl
        assert "MmBuyerRole" not in wi_lbl and "MmComplianceRole" not in wi_lbl

        # 预演冻结供应商：执行结果零英文程序字段，数据变更对比中协作动作为纯中文「内控合规预警备案」且岗位经 role_labels 汉化
        frz_prev = w_comp.dry_run_action(
            {
                "action": "MmProcurementService.freeze_supplier",
                "params": {"supplier_id": sup_id, "reason": "抽检预警冻结测试"},
            }
        )
        frz_payload = frz_prev["card"]["payload"]
        serialized_ret = str(frz_payload["return_value"])
        serialized_diffs = str(frz_payload["diffs"])
        for tok in forbidden_ui_tokens:
            assert tok not in serialized_ret, f"freeze_supplier return_value leaked {tok!r}: {serialized_ret}"
        assert "review_compliance_alert" not in serialized_diffs
        assert "内控合规预警备案" in serialized_diffs
        assert frz_payload["role_labels"]["MmComplianceRole"] == "内控合规复核专员"
        assert frz_payload["role_labels"]["AuditSupervisionTerminal"] == "内控审计监管终端"
    finally:
        w_comp.runtime.close()
