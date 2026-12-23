"""Offline falsification + LIVE Docker jshERP end-to-end integration tests for huaxia_erp (RFC-0004 PSM Transparent).

Permanent regression ratchets:
- Constitution #6 (PSM Transparency): Zero sync fields/actions in PIM, zero ERP leakage in M0 cards / dry_run.
- P1-A: Per-depot stock sync & live ERP stock check use unified /material/getListWithStock (zero missing stock).
- P1-B: SettlementAccount sync & live ERP balance check use /account/list dynamic real-time balances.
- P1-C: Full declarative SyncRule push -> Crosswalk auto-bind -> unaudit (status="0", NOT_SYNCED keeping external_id)
        -> re-audit (status="1", SYNCED, zero duplicate bills).
- R2-P1: Special-price sales-out discount reporting (no 8500018, never mutates ERP lowDecimal).
- All 7 AI-FDE MCP gates including inspect_sync_links & verify_differential_falsification(require_probe=True).
"""

from __future__ import annotations

import json
import time
from decimal import Decimal
from pathlib import Path

import pytest

from openontology import Actor
from openontology.mcp.fde_tools import create_fde_mcp_server
from openontology.mcp.m0_tools import create_m0_mcp_server

from examples.huaxia_erp import domain as dom
from examples.huaxia_erp.runtime.huaxia_erp_runtime import (
    FakeHuaxiaErpClient,
    HuaxiaErpHttpClient,
    build_reconciliation_probe,
    build_runtime,
    fetch_live_erp_balances,
    fetch_live_erp_stock,
    sync_all_master_data,
)

RUNTIME_PATH = str(Path(__file__).resolve().parents[1] / "runtime" / "huaxia_erp_runtime.py")


def _sync_link_for(rt, entity_type: str, entity_id: str, *, target: str = "huaxia_erp_sync") -> dict:
    rows = rt.sync_links(target=target, entity_type=entity_type, entity_id=entity_id, unmasked=True)
    assert rows, f"Missing PSM sync_link for {target}:{entity_type}:{entity_id}"
    return rows[0]


def _assert_probe_homomorphic(rt) -> None:
    probe = build_reconciliation_probe(rt)
    ext_snap = probe.snapshot_m0()
    brain_aggs = probe.brain_aggregates(rt)
    assert ext_snap["__aggregates__"] == brain_aggs, (
        f"Popperian dual-world mismatch: ext={ext_snap['__aggregates__']} != brain={brain_aggs}"
    )


# =====================================================================
# 1. 离线隔离测试：零孪生主数据净化、同口径分仓库存、Crosswalk 镜像、防回声与跨重启持久化
# =====================================================================
def test_offline_master_data_sync_sanitization_stock_parity_and_idempotence(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    fake.accounts[1]["currentAmount"] = -1681.0
    db_url = f"sqlite:///{tmp_path / 'brain.sqlite3'}"
    state_dir = tmp_path / "state"

    rt = build_runtime(
        db_url=db_url,
        adapter_state_dir=state_dir,
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        ops_sdk = rt.osdk(Actor(actor_id="human:ops_chen", role="OperationsManager"))

        # 1) 验证脏数据净化结果严格满足领域全局红线
        acc2 = ops_sdk.objects(dom.SettlementAccount).get("ACC-JSHERP-18")
        assert acc2 is not None
        assert Decimal(str(acc2.current_balance)) == Decimal("0.00")

        p619 = ops_sdk.objects(dom.Product).get("PRD-JSHERP-619")
        assert p619 is not None
        assert Decimal(str(p619.ref_purchase_cost)) == Decimal("12.00")
        assert Decimal("0.00") < Decimal(str(p619.min_sale_price)) <= Decimal(str(p619.ref_sale_price))

        p588 = ops_sdk.objects(dom.Product).get("PRD-JSHERP-588")
        assert p588 is not None
        assert Decimal(str(p588.min_sale_price)) == Decimal("22.00")

        # 2) PSM Crosswalk 自动写入 ontology_sync_links 且非特权读取脱敏
        assert rt.crosswalk_external_id("huaxia_partners", "Partner", "PRT-JSHERP-74") == "74"
        assert rt.crosswalk_external_id("huaxia_warehouses", "Warehouse", "WH-JSHERP-14") == "14"
        assert rt.crosswalk_external_id("huaxia_products", "Product", "PRD-JSHERP-619") == "619"
        assert rt.crosswalk_external_id("huaxia_accounts", "SettlementAccount", "ACC-JSHERP-17") == "17"
        redacted_links = json.dumps(rt.sync_links(unmasked=False), ensure_ascii=False)
        assert "15806283912" not in redacted_links

        # P1-A 回归：衣服 (PRD-JSHERP-619) 在仓库1=3、仓库2=1 全部同步零漏货，且与实时 ERP 同口径
        q_clothes = ops_sdk.services.invoke(dom.ErpQueryService, "query_product_stock", product_id="PRD-JSHERP-619")
        assert Decimal(q_clothes.total_qty) == Decimal("4.00")
        by_wh = {it.warehouse_id: Decimal(it.available_qty) for it in q_clothes.items}
        assert by_wh["WH-JSHERP-14"] == Decimal("3.00")
        assert by_wh["WH-JSHERP-15"] == Decimal("1.00")

        live_clothes = fetch_live_erp_stock(rt, barcode="1014")
        live_by_wh = {it["warehouse_name"]: Decimal(it["available_qty"]) for it in live_clothes["items"]}
        assert live_by_wh["仓库1"] == Decimal("3.00")
        assert live_by_wh["仓库2"] == Decimal("1.00")
        assert all(Decimal(it["ref_purchase_cost"]) == Decimal("12.00") for it in live_clothes["items"])

        # 负库存不破坏 NEGATIVE_STOCK 红线，且波普尔对账探针 100% 匹配
        all_stocks = ops_sdk.objects(dom.WarehouseStock).all()
        assert all(Decimal(str(st.available_qty)) >= Decimal("0.00") for st in all_stocks)
        _assert_probe_homomorphic(rt)

        # 3) 二次同步 100% 防回声跳过
        rep2 = sync_all_master_data(rt)
        assert rep2["warehouses_synced"] == 0 and rep2["warehouses_skipped"] == 3
        assert rep2["products_synced"] == 0 and rep2["products_skipped"] == 4
        assert rep2["partners_synced"] == 0 and rep2["partners_skipped"] == 4
        assert rep2["accounts_synced"] == 0 and rep2["accounts_skipped"] == 2
        assert rep2["stocks_synced"] == 0 and rep2["stocks_skipped"] == 6
    finally:
        rt.close()

    # 4) 重启后复用同一 db_url + adapter_state_dir，Crosswalk 与 Shadow 从 adapters.sqlite3 恢复
    rt2 = build_runtime(db_url=db_url, adapter_state_dir=state_dir, client=fake)
    try:
        rep_after_restart = sync_all_master_data(rt2)
        assert rep_after_restart["partners_synced"] == 0
        assert rep_after_restart["partners_skipped"] == 4
        assert (state_dir / "adapters.sqlite3").exists()
    finally:
        rt2.close()


# =====================================================================
# 2. 离线隔离测试：FDE 实时核查（零账本写入）+ P1-B 动态账户余额联动
# =====================================================================
def test_offline_live_diagnostics_and_dynamic_balance_updates(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'ro.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        fin_sdk = rt.osdk(Actor(actor_id="human:finance_sun", role="FinanceAccountant"))
        ledger_before = len(rt.ledger(limit=200))

        stock_one = fetch_live_erp_stock(rt, barcode="1014")
        stock_all = fetch_live_erp_stock(rt)
        balances = fetch_live_erp_balances(rt)

        assert stock_one["total_records"] == 3
        assert any(it["warehouse_name"] == "仓库1" and it["available_qty"] == "3.00" for it in stock_one["items"])
        assert any(it["warehouse_name"] == "仓库2" and it["available_qty"] == "1.00" for it in stock_one["items"])
        assert stock_all["total_records"] >= 4

        assert balances["account_count"] == 2
        assert Decimal(balances["total_balance"]) == Decimal("8502.00")
        assert Decimal(str(fin_sdk.objects(dom.SettlementAccount).get("ACC-JSHERP-17").current_balance)) == Decimal("8290.00")
        assert Decimal(str(fin_sdk.objects(dom.SettlementAccount).get("ACC-JSHERP-18").current_balance)) == Decimal("212.00")
        assert len(rt.ledger(limit=200)) == ledger_before

        # P1-B 回归：审核客户收款单后，PSM 静默推送 SK 单并实时更新华夏 ERP 账户余额
        rcpt_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="PRT-JSHERP-71",
            account_id="ACC-JSHERP-17",
            amount="150.00",
            remark="实时余额变动验证",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")

        bal_after = fetch_live_erp_balances(rt)
        acc1_snap = next(a for a in bal_after["accounts"] if a["account_name"] == "账户1")
        assert Decimal(acc1_snap["current_balance"]) == Decimal("8440.00")
        assert Decimal(bal_after["total_balance"]) == Decimal("8652.00")
        _assert_probe_homomorphic(rt)
    finally:
        rt.close()


# =====================================================================
# 3. 离线隔离测试：6 大类 10 子类单据经声明式 SyncRule 自动推送、Crosswalk 回绑、严格幂等与失败可重试
# =====================================================================
def test_offline_all_six_document_categories_push_idempotency_and_retry(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'docs.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="ProcurementSpecialist"))
        sales_sdk = rt.osdk(Actor(actor_id="human:sales_zhou", role="SalesSpecialist"))
        wh_sdk = rt.osdk(Actor(actor_id="human:warehouse_zhao", role="WarehouseKeeper"))
        fin_sdk = rt.osdk(Actor(actor_id="human:finance_sun", role="FinanceAccountant"))

        # --- 类1：采购订单 (CGDD) ---
        po_id = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "10", "buy_rate": "12.00"}],
            remark="离线采购订单",
        ).return_value["doc_id"]
        sub_res = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert sub_res.staged_outbox == ()  # 宪法 #6：业务动作返回值零 PSM 泄露
        po_link = _sync_link_for(rt, "PurchaseOrder", po_id)
        assert po_link["sync_status"] == "SYNCED"
        assert po_link["external_id"].startswith("CGDD")

        # 幂等防重测试：对同一采购订单重复调用 push_document 不得在 ERP 重复建单
        sync_adapter = getattr(rt, "_huaxia_erp_sync_adapter")
        bills_before_dup = len(fake.depot_bills)
        dup_outbox = [r for r in rt.outbox_records(mode="async_outbox", limit=50) if r["params"].get("doc_id") == po_id][0]
        dup_res = sync_adapter.invoke_sync("push_document", dup_outbox["params"], idempotency_key=dup_outbox["call_id"])
        assert dup_res["deduped"] is True
        assert dup_res["external_doc_no"] == po_link["external_id"]
        assert len(fake.depot_bills) == bills_before_dup

        # --- 类2a：采购入库单 (CGRK) + 失败可重试测试 ---
        fake.fail_next_push_times = 1
        pin_id = wh_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            po_id=po_id,
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "10", "buy_rate": "12.00"}],
            remark="离线采购入库",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.PurchaseStockDoc).call(pin_id, "audit")
        pin_link_fail = _sync_link_for(rt, "PurchaseStockDoc", pin_id)
        assert pin_link_fail["sync_status"] in ("FAILED", "PENDING_SYNC")
        assert not pin_link_fail["external_id"]

        rt.dispatch_pending_outbox()
        pin_link = _sync_link_for(rt, "PurchaseStockDoc", pin_id)
        assert pin_link["sync_status"] == "SYNCED"
        assert pin_link["external_id"].startswith("CGRK")

        # --- 类2b：采购退货单 (CGTH) ---
        pret_id = wh_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_return",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "2", "buy_rate": "12.00"}],
            remark="离线采购退货",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.PurchaseStockDoc).call(pret_id, "audit")
        pret_link = _sync_link_for(rt, "PurchaseStockDoc", pret_id)
        assert pret_link["sync_status"] == "SYNCED"
        assert pret_link["external_id"].startswith("CGTH")

        # --- 类3：销售订单 (XSDD) ---
        so_id = sales_sdk.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "5", "unit_price": "14.00"}],
            remark="离线销售订单",
        ).return_value["doc_id"]
        sales_sdk.objects(dom.SalesOrder).call(so_id, "submit")
        so_link = _sync_link_for(rt, "SalesOrder", so_id)
        assert so_link["sync_status"] == "SYNCED"
        assert so_link["external_id"].startswith("XSDD")

        # --- 类4a：销售出库单 (XSCK) ---
        sout_id = wh_sdk.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            so_id=so_id,
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "5", "unit_price": "14.00"}],
            remark="离线销售出库",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.SalesStockDoc).call(sout_id, "audit")
        sout_link = _sync_link_for(rt, "SalesStockDoc", sout_id)
        assert sout_link["sync_status"] == "SYNCED"
        assert sout_link["external_id"].startswith("XSCK")

        # --- 类4b：销售退货单 (XSTH) ---
        sret_id = wh_sdk.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_return",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "1", "unit_price": "14.00"}],
            remark="离线销售退货",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.SalesStockDoc).call(sret_id, "audit")
        sret_link = _sync_link_for(rt, "SalesStockDoc", sret_id)
        assert sret_link["sync_status"] == "SYNCED"
        assert sret_link["external_id"].startswith("XSTH")

        # --- 类5：仓间调拨单 (DBCK) ---
        trf_id = wh_sdk.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-JSHERP-14",
            to_warehouse_id="WH-JSHERP-15",
            product_id="PRD-JSHERP-619",
            qty="3",
            remark="离线仓间调拨",
        ).return_value["transfer_id"]
        wh_sdk.objects(dom.StockTransferDoc).call(trf_id, "audit")
        trf_link = _sync_link_for(rt, "StockTransferDoc", trf_id)
        assert trf_link["sync_status"] == "SYNCED"
        assert trf_link["external_id"].startswith("DBCK")
        assert fake.depot_bills[-1]["lines"][0]["another_depot_id"] == 15

        # --- 类6a：客户收款单 (SK) ---
        rcpt_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="PRT-JSHERP-71",
            account_id="ACC-JSHERP-17",
            amount="70.00",
            related_sales_doc_id=sout_id,
            remark="离线客户收款核销",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")
        rcpt_link = _sync_link_for(rt, "FinanceVoucher", rcpt_id)
        assert rcpt_link["sync_status"] == "SYNCED"
        assert rcpt_link["external_id"].startswith("SK")

        # --- 类6b：供应商付款单 (FK) ---
        pay_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_supplier_payment",
            supplier_id="PRT-JSHERP-74",
            account_id="ACC-JSHERP-17",
            amount="120.00",
            related_purchase_doc_id=pin_id,
            remark="离线供应商付款核销",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(pay_id, "audit")
        pay_link = _sync_link_for(rt, "FinanceVoucher", pay_id)
        assert pay_link["sync_status"] == "SYNCED"
        assert pay_link["external_id"].startswith("FK")

        # --- 类6c：账户内部转账单 (ZZ) ---
        xfer_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_internal_transfer",
            account_id="ACC-JSHERP-17",
            target_account_id="ACC-JSHERP-18",
            amount="100.00",
            remark="离线内部调拨资金",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(xfer_id, "audit")
        xfer_link = _sync_link_for(rt, "FinanceVoucher", xfer_id)
        assert xfer_link["sync_status"] == "SYNCED"
        assert xfer_link["external_id"].startswith("ZZ")
        assert fake.account_bills[-1]["targetAccountId"] == 18

        assert len(fake.depot_bills) == 7
        assert len(fake.account_bills) == 3
        _assert_probe_homomorphic(rt)
    finally:
        rt.close()


# =====================================================================
# 4. P1-C 离线永久回归：审核同步 -> 外部反审核回滚 -> 重审复审（经 PSM Crosswalk，绝不建双单）
# =====================================================================
def test_offline_p1c_unaudit_and_reaudit_roundtrip_depot_and_finance(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'p1c.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        wh_sdk = rt.osdk(Actor(actor_id="human:warehouse_zhao", role="WarehouseKeeper"))
        fin_sdk = rt.osdk(Actor(actor_id="human:finance_sun", role="FinanceAccountant"))
        sync_adapter = getattr(rt, "_huaxia_erp_sync_adapter")

        # --- 4A: 进销存类单据（仓间调拨单） ---
        trf_id = wh_sdk.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-JSHERP-14",
            to_warehouse_id="WH-JSHERP-15",
            product_id="PRD-JSHERP-619",
            qty="2",
            remark="P1-C调拨反审重审闭环",
        ).return_value["transfer_id"]
        wh_sdk.objects(dom.StockTransferDoc).call(trf_id, "audit")
        orig_ext_no = rt.crosswalk_external_id("huaxia_erp_sync", "StockTransferDoc", trf_id)
        assert orig_ext_no and orig_ext_no.startswith("DBCK")
        assert _sync_link_for(rt, "StockTransferDoc", trf_id)["sync_status"] == "SYNCED"
        assert fake.get_depot_bill_by_number(orig_ext_no)["status"] == "1"
        assert fake.depot_stocks[(14, "1014")] == Decimal("1.00")
        assert fake.depot_stocks[(15, "1014")] == Decimal("3.00")
        _assert_probe_homomorphic(rt)

        # 反审核 -> 自动触发 unaudit_stock_transfer -> 外部 status="0" + PSM Crosswalk 置 NOT_SYNCED 且保留原单号
        wh_sdk.objects(dom.StockTransferDoc).call(trf_id, "unaudit")
        assert wh_sdk.objects(dom.StockTransferDoc).get(trf_id).status == "draft"
        trf_link_un = _sync_link_for(rt, "StockTransferDoc", trf_id)
        assert trf_link_un["sync_status"] == "NOT_SYNCED"
        assert trf_link_un["external_id"] == orig_ext_no
        assert fake.get_depot_bill_by_number(orig_ext_no)["status"] == "0"
        assert fake.depot_stocks[(14, "1014")] == Decimal("3.00")
        assert fake.depot_stocks[(15, "1014")] == Decimal("1.00")
        _assert_probe_homomorphic(rt)

        # 幂等重放 unaudit_document 不得报错
        replay_un = sync_adapter.invoke_sync(
            "unaudit_document",
            {
                "doc_category": "stock_transfer",
                "doc_id": trf_id,
                "external_doc_no": orig_ext_no,
                "reason": "重复回放验证",
                "sync_key": f"unaudit:stock_transfer:{trf_id}:v2",
            },
        )
        assert replay_un["ok"] is True

        # 重审 -> 直接复审原单 status="1"，不建第二张双单，Crosswalk 恢复 SYNCED
        bills_before_reaudit = len(fake.depot_bills)
        wh_sdk.objects(dom.StockTransferDoc).call(trf_id, "audit")
        assert wh_sdk.objects(dom.StockTransferDoc).get(trf_id).status == "audited"
        trf_link_re = _sync_link_for(rt, "StockTransferDoc", trf_id)
        assert trf_link_re["sync_status"] == "SYNCED"
        assert trf_link_re["external_id"] == orig_ext_no
        assert len(fake.depot_bills) == bills_before_reaudit
        assert fake.get_depot_bill_by_number(orig_ext_no)["status"] == "1"
        assert fake.depot_stocks[(14, "1014")] == Decimal("1.00")
        _assert_probe_homomorphic(rt)

        # --- 4B: 财务单据（客户收款单） ---
        rcpt_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="PRT-JSHERP-71",
            account_id="ACC-JSHERP-17",
            amount="200.00",
            remark="P1-C财务反审重审闭环",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")
        orig_sk = rt.crosswalk_external_id("huaxia_erp_sync", "FinanceVoucher", rcpt_id)
        assert orig_sk and orig_sk.startswith("SK")
        assert _sync_link_for(rt, "FinanceVoucher", rcpt_id)["sync_status"] == "SYNCED"
        assert fake.get_account_bill_by_number(orig_sk)["status"] == "1"
        assert Decimal(str(fake.accounts[0]["currentAmount"])) == Decimal("8490.00")

        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "unaudit")
        assert fin_sdk.objects(dom.FinanceVoucher).get(rcpt_id).status == "draft"
        rcpt_link_un = _sync_link_for(rt, "FinanceVoucher", rcpt_id)
        assert rcpt_link_un["sync_status"] == "NOT_SYNCED"
        assert rcpt_link_un["external_id"] == orig_sk
        assert fake.get_account_bill_by_number(orig_sk)["status"] == "0"
        assert Decimal(str(fake.accounts[0]["currentAmount"])) == Decimal("8290.00")

        fin_bills_before = len(fake.account_bills)
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")
        assert fin_sdk.objects(dom.FinanceVoucher).get(rcpt_id).status == "audited"
        rcpt_link_re = _sync_link_for(rt, "FinanceVoucher", rcpt_id)
        assert rcpt_link_re["sync_status"] == "SYNCED"
        assert rcpt_link_re["external_id"] == orig_sk
        assert len(fake.account_bills) == fin_bills_before
        assert fake.get_account_bill_by_number(orig_sk)["status"] == "1"
        assert Decimal(str(fake.accounts[0]["currentAmount"])) == Decimal("8490.00")
        _assert_probe_homomorphic(rt)
    finally:
        rt.close()


# =====================================================================
# 5. 离线隔离测试：外部审批收件箱「同意」与「驳回」双向自动中继 + 以销定购待办
# =====================================================================
def test_offline_approval_mailbox_approve_and_reject_relay_and_replenishment(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'appr.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="ProcurementSpecialist"))
        sales_sdk = rt.osdk(Actor(actor_id="human:sales_zhou", role="SalesSpecialist"))
        director_sdk = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalDirectorOrgan"))

        # --- 5A: 大额采购订单 (>= 5000) -> 驳回 -> 修改重提 -> 同意自动中继 + 静默推单 ---
        po_id = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "500", "buy_rate": "12.00"}],
            remark="大额采购首提",
        ).return_value["doc_id"]
        task1_id = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        assert buyer_sdk.objects(dom.PurchaseOrder).get(po_id).status == "pending_approval"
        assert director_sdk.work_items.get(task1_id).target_doc_id == po_id

        director_sdk.work_items.reject(task1_id, reason="单价偏高请重谈")
        po_rej = buyer_sdk.objects(dom.PurchaseOrder).get(po_id)
        assert po_rej.status == "rejected"
        assert "单价偏高" in po_rej.approval_comment
        assert len(fake.depot_bills) == 0

        buyer_sdk.services.invoke(
            dom.ProcurementService,
            "revise_purchase_order",
            po_id=po_id,
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "500", "buy_rate": "10.50"}],
            remark="议价后重提",
        )
        task2_id = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        director_sdk.work_items.start(task2_id)
        director_sdk.work_items.complete(
            task2_id,
            resolution="议价合理，批准采购",
            result_payload={"approved": True, "comment": "同意按 10.50 元下单"},
        )
        assert buyer_sdk.objects(dom.PurchaseOrder).get(po_id).status == "approved"
        po_link = _sync_link_for(rt, "PurchaseOrder", po_id)
        assert po_link["sync_status"] == "SYNCED" and po_link["external_id"].startswith("CGDD")

        # --- 5B: 销售破价特批 -> 驳回 -> 重提 -> 同意自动中继 + 静默推单 ---
        so_id = sales_sdk.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-588", "qty": "30", "unit_price": "18.00"}],
            remark="大客户破价申请",
        ).return_value["doc_id"]
        assert sales_sdk.objects(dom.SalesOrder).get(so_id).needs_special_approval is True
        so_task1 = sales_sdk.objects(dom.SalesOrder).call(so_id, "submit").return_value

        director_sdk.work_items.reject(so_task1, reason="18元过低，底线19.5元")
        assert sales_sdk.objects(dom.SalesOrder).get(so_id).status == "rejected"

        sales_sdk.services.invoke(
            dom.SalesService,
            "revise_sales_order",
            so_id=so_id,
            lines=[{"product_id": "PRD-JSHERP-588", "qty": "30", "unit_price": "19.50"}],
            remark="调整至19.5元申请特批",
        )
        so_task2 = sales_sdk.objects(dom.SalesOrder).call(so_id, "submit").return_value
        director_sdk.work_items.complete(
            so_task2,
            resolution="同意特批",
            result_payload={"approved": True, "comment": "19.5元特批放行"},
        )
        so_ok = sales_sdk.objects(dom.SalesOrder).get(so_id)
        assert so_ok.status == "approved" and so_ok.special_price_approved is True
        so_link = _sync_link_for(rt, "SalesOrder", so_id)
        assert so_link["sync_status"] == "SYNCED" and so_link["external_id"].startswith("XSDD")

        # --- 5C: 缺货发起以销定购补货待办 ---
        rep_task_id = sales_sdk.objects(dom.SalesOrder).call(so_id, "request_replenishment", note="急需补货").return_value
        wi = buyer_sdk.work_items.get(rep_task_id)
        assert wi is not None and wi.status == "OPEN"
        buyer_sdk.work_items.start(rep_task_id)
        mts_po = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_from_sales_order",
            so_id=so_id,
            supplier_id="PRT-JSHERP-74",
        ).return_value
        assert Decimal(mts_po["total_qty"]) == Decimal("15.00")
        buyer_sdk.work_items.complete(rep_task_id, resolution=f"已按缺口生单 {mts_po['doc_id']}")
        assert buyer_sdk.work_items.get(rep_task_id).status == "COMPLETED"
        _assert_probe_homomorphic(rt)
    finally:
        rt.close()


# =====================================================================
# 5B. R2 P1 离线永久回归：破价特批销售出库单按整单折让上报（绝不触发 8500018，且不篡改 lowDecimal）
# =====================================================================
def test_offline_r2_p1_special_price_sales_out_discount_and_unaudit_cycle(tmp_path: Path) -> None:
    fake = FakeHuaxiaErpClient()
    with pytest.raises(RuntimeError, match="8500018"):
        fake.create_depot_bill(
            bill_type="出库",
            sub_type="销售",
            prefix="XSCK",
            organ_id=71,
            account_id=17,
            total_amount="22.00",
            lines=[{"barcode": "1003", "depot_id": 14, "qty": "2.00", "unit_price": "11.00", "line_amount": "22.00"}],
            remark="裸推破价必拦截",
            marker="[TEST:RAW:8500018]",
        )

    rt = build_runtime(
        db_url=f"sqlite:///{tmp_path / 'sp_out.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        sales_sdk = rt.osdk(Actor(actor_id="human:sales_zhou", role="SalesSpecialist"))
        wh_sdk = rt.osdk(Actor(actor_id="human:warehouse_zhao", role="WarehouseKeeper"))
        director_sdk = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalDirectorOrgan"))

        so_id = sales_sdk.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-570", "qty": "2", "unit_price": "11.00"}],
            remark="老客户破价特批",
        ).return_value["doc_id"]
        task_id = sales_sdk.objects(dom.SalesOrder).call(so_id, "submit").return_value
        director_sdk.work_items.complete(
            task_id,
            resolution="同意破价",
            result_payload={"approved": True, "comment": "老客户战略让利11元放行"},
        )
        so = sales_sdk.objects(dom.SalesOrder).get(so_id)
        assert so.status == "approved" and so.special_price_approved is True

        sout_id = wh_sdk.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            so_id=so_id,
            lines=[{"product_id": "PRD-JSHERP-570", "qty": "2", "unit_price": "11.00"}],
            remark="特批出库",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.SalesStockDoc).call(sout_id, "audit")
        sout_link = _sync_link_for(rt, "SalesStockDoc", sout_id)
        assert sout_link["sync_status"] == "SYNCED"
        ext_no = sout_link["external_id"]
        assert ext_no.startswith("XSCK")

        erp_bill = fake.get_depot_bill_by_number(ext_no)
        assert erp_bill is not None
        assert erp_bill["totalPrice"] == 26.0
        assert erp_bill["discountMoney"] == 4.0
        assert erp_bill["discountLastMoney"] == 22.0
        assert erp_bill["debt"] == 22.0
        assert "破价特批折让 4.00 元" in erp_bill["remark"]
        assert "老客户战略让利11元放行" in erp_bill["remark"]
        assert fake.get_material_by_barcode("1003")["lowDecimal"] == 13.0
        assert fake.depot_stocks[(14, "1003")] == Decimal("4.00")

        # 反审核 -> 回滚华夏 ERP status="0" & 库存 -> 重审复审恢复 status="1" & SYNCED（不建双单）
        wh_sdk.objects(dom.SalesStockDoc).call(sout_id, "unaudit")
        assert wh_sdk.objects(dom.SalesStockDoc).get(sout_id).status == "draft"
        assert _sync_link_for(rt, "SalesStockDoc", sout_id)["sync_status"] == "NOT_SYNCED"
        assert fake.get_depot_bill_by_number(ext_no)["status"] == "0"
        assert fake.depot_stocks[(14, "1003")] == Decimal("6.00")

        bills_before = len(fake.depot_bills)
        wh_sdk.objects(dom.SalesStockDoc).call(sout_id, "audit")
        assert wh_sdk.objects(dom.SalesStockDoc).get(sout_id).status == "audited"
        sout_re_link = _sync_link_for(rt, "SalesStockDoc", sout_id)
        assert sout_re_link["sync_status"] == "SYNCED" and sout_re_link["external_id"] == ext_no
        assert len(fake.depot_bills) == bills_before
        assert fake.get_depot_bill_by_number(ext_no)["status"] == "1"
        assert fake.depot_stocks[(14, "1003")] == Decimal("4.00")
        _assert_probe_homomorphic(rt)
    finally:
        rt.close()


# =====================================================================
# 5C. 宪法 #6（PSM 透明）+ 往来单位联系人防回声双向写回永久门禁
# =====================================================================
def test_offline_psm_transparency_and_partner_contact_writeback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OO_HUAXIA_ERP_MODE", "fake")
    fake = FakeHuaxiaErpClient()
    db_path = tmp_path / "psm_transparent.sqlite3"
    state_dir = tmp_path / "state"
    rt = build_runtime(
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=state_dir,
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        buyer_actor = Actor(actor_id="human:buyer_lin", role="ProcurementSpecialist")
        buyer_sdk = rt.osdk(buyer_actor)

        # 1) 沙盘试算 dry_run 与正式提交 invoke 均严禁向业务操作员暴露 PSM 同步 Outbox
        po_id = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "2", "buy_rate": "12.00"}],
            remark="宪法6透明度验证",
        ).return_value["doc_id"]
        dry = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit", dry_run=True)
        assert dry.staged_outbox == ()
        res = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert res.staged_outbox == ()
        # 非管理员视角 outbox_records 自动过滤 origin="psm_sync"
        assert rt.outbox_records(actor=buyer_actor, limit=50) == []
        # 但 FDE / admin 视角可见后台已静默推送并自动绑定外部单号
        po_ext = rt.crosswalk_external_id("huaxia_erp_sync", "PurchaseOrder", po_id)
        assert po_ext and po_ext.startswith("CGDD")

        # 2) 往来单位联系人双向写回 + 0 回声 + 电话脱敏
        buyer_sdk.objects(dom.Partner).call(
            "PRT-JSHERP-74",
            "update_contact",
            contact_name="林新对接人",
            contact_phone="13899990001",
        )
        ext_sup = fake.get_partner(74)
        assert ext_sup is not None
        assert ext_sup["contacts"] == "林新对接人"
        assert ext_sup["telephone"] == "13899990001"

        # 写回自动刷新 Shadow -> 下一次拉取同步 0 回声
        rep_after_wb = sync_all_master_data(rt)
        assert rep_after_wb["partners_synced"] == 0
        assert rep_after_wb["partners_skipped"] == 4

        # 非管理员读取 sync_links / outbox 严禁泄露新手机号明文
        assert "13899990001" not in json.dumps(rt.sync_links(unmasked=False), ensure_ascii=False)
    finally:
        rt.close()

    # 3) M0 原生交互卡片载荷对业务操作员 100% 透明：严禁泄露 CGDD/huaxia_erp_sync/external_doc_no/sync_status
    srv = create_m0_mcp_server(allow_admin=False, session_store_path=tmp_path / "m0_sessions.json")
    try:
        sess = srv.call_tool(
            "open_session",
            {
                "runtime_module": RUNTIME_PATH,
                "role": "ProcurementSpecialist",
                "actor_id": "human:buyer_lin",
                "mode": "live",
                "db_path": str(db_path),
                "emit_cards": True,
            },
        )
        assert sess["ok"]
        sid = sess["data"]["session_id"]
        q = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "PurchaseOrder", "emit_cards": True},
        )
        assert q["ok"]
        card_json = json.dumps(q["data"], ensure_ascii=False)
        for leaked_token in ("CGDD", "huaxia_erp_sync", "external_doc_no", "sync_status", "ExternalErpGateway"):
            assert leaked_token not in card_json, f"M0 业务卡片泄露 PSM 技术标识: {leaked_token}"
    finally:
        srv.session_manager.close_all()


# =====================================================================
# 6. AI-FDE 全部 7 项独立子进程门禁离线回归（含 inspect_sync_links 与波普尔差分证伪）
# =====================================================================
def test_offline_fde_seven_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OO_HUAXIA_ERP_MODE", "fake")
    fde_srv = create_fde_mcp_server(isolated=True)

    # 1) list_unbound_targets
    u = fde_srv.call_tool("list_unbound_targets", {"runtime_module": RUNTIME_PATH, "factory": "build_runtime"})
    assert u["ok"] and u["data"]["unbound_count"] == 0 and u["data"]["ready"] is True

    # 2) verify_wiring (验证 5 个 PSM Sync Channels 与 13 条声明式 SyncRule)
    w = fde_srv.call_tool("verify_wiring", {"runtime_module": RUNTIME_PATH, "factory": "build_runtime"})
    assert w["ok"] and w["data"]["ok"] is True
    assert set(w["data"]["bound_sync_channels"]) == {
        "huaxia_accounts",
        "huaxia_erp_sync",
        "huaxia_partners",
        "huaxia_products",
        "huaxia_warehouses",
    }
    assert len(w["data"]["sync_rules"]) == 13

    # 3) verify_sync_adapter (零孪生往来单位防回声双向同步)
    s = fde_srv.call_tool(
        "verify_sync_adapter",
        {
            "runtime_module": RUNTIME_PATH,
            "service_name": "huaxia_partners",
            "sample_rows": [
                {"id": 74, "supplier": "供应商5", "type": "供应商", "contacts": "小季", "telephone": "15806283912", "allNeedPay": 5.0, "enabled": True},
                {"id": 71, "supplier": "客户3", "type": "客户", "contacts": "小周", "telephone": "13900139071", "allNeedGet": 12.0, "enabled": True},
            ],
            "external_id_field": "id",
            "factory": "build_runtime",
        },
    )
    assert s["ok"] and s["data"]["passed"] is True and s["data"]["idempotent_echo_suppression_ok"] is True

    # 4) verify_push_flow (纯业务单据驱动 PSM 静默推单，零 ERP 同步动作入参)
    p = fde_srv.call_tool(
        "verify_push_flow",
        {
            "runtime_module": RUNTIME_PATH,
            "steps": [
                {
                    "action": "ProcurementService.create_purchase_order",
                    "role": "ProcurementSpecialist",
                    "actor_id": "human:buyer_lin",
                    "params": {
                        "po_id": "PO-GATE-001",
                        "supplier_id": "PRT-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "lines": [{"product_id": "PRD-JSHERP-619", "qty": "5", "buy_rate": "12.00"}],
                    },
                },
                {
                    "action": "PurchaseOrder.submit",
                    "role": "ProcurementSpecialist",
                    "actor_id": "human:buyer_lin",
                    "params": {"po_id": "PO-GATE-001"},
                },
            ],
            "factory": "build_offline_runtime",
        },
    )
    assert p["ok"] and p["data"]["passed"] is True and p["data"]["failed_outbox"] == []

    # 5) inspect_ledger
    led = fde_srv.call_tool("inspect_ledger", {"runtime_module": RUNTIME_PATH, "factory": "build_offline_runtime", "limit": 20})
    assert led["ok"] and led["data"]["count"] >= 6

    # 6) inspect_sync_links
    links = fde_srv.call_tool("inspect_sync_links", {"runtime_module": RUNTIME_PATH, "factory": "build_offline_runtime", "limit": 50})
    assert links["ok"] and links["data"]["count"] >= 13

    # 7) verify_differential_falsification (强制加载 build_reconciliation_probe + 红队对抗 + 波普尔双世界同态 -> CORROBORATED!)
    diff_res = fde_srv.call_tool(
        "verify_differential_falsification",
        {
            "runtime_module": RUNTIME_PATH,
            "factory": "build_offline_runtime",
            "require_probe": True,
            "run_bfs_exploration": False,
            "run_adversarial": True,
            "steps": [
                {
                    "action": "ProcurementService.create_purchase_order",
                    "role": "ProcurementSpecialist",
                    "actor_id": "human:buyer_lin",
                    "params": {
                        "po_id": "PO-FALSIFY-001",
                        "supplier_id": "PRT-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "lines": [{"product_id": "PRD-JSHERP-619", "qty": "4", "buy_rate": "12.00"}],
                    },
                },
                {
                    "action": "PurchaseOrder.submit",
                    "role": "ProcurementSpecialist",
                    "actor_id": "human:buyer_lin",
                    "params": {"po_id": "PO-FALSIFY-001"},
                },
                {
                    "action": "ProcurementService.create_purchase_stock_doc",
                    "role": "WarehouseKeeper",
                    "actor_id": "human:warehouse_zhao",
                    "params": {
                        "purchase_doc_id": "PIN-FALSIFY-001",
                        "purchase_doc_type": "purchase_in",
                        "supplier_id": "PRT-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "po_id": "PO-FALSIFY-001",
                        "lines": [{"product_id": "PRD-JSHERP-619", "qty": "4", "buy_rate": "12.00"}],
                    },
                },
                {
                    "action": "PurchaseStockDoc.audit",
                    "role": "WarehouseKeeper",
                    "actor_id": "human:warehouse_zhao",
                    "params": {"purchase_doc_id": "PIN-FALSIFY-001"},
                },
                {
                    "action": "FinanceService.create_supplier_payment",
                    "role": "FinanceAccountant",
                    "actor_id": "human:finance_sun",
                    "params": {
                        "voucher_id": "FIN-FALSIFY-001",
                        "supplier_id": "PRT-JSHERP-74",
                        "account_id": "ACC-JSHERP-17",
                        "amount": "48.00",
                        "related_purchase_doc_id": "PIN-FALSIFY-001",
                    },
                },
                {
                    "action": "FinanceVoucher.audit",
                    "role": "FinanceAccountant",
                    "actor_id": "human:finance_sun",
                    "params": {"voucher_id": "FIN-FALSIFY-001"},
                },
            ],
        },
    )
    assert diff_res["ok"], diff_res
    assert diff_res["data"]["verdict"] == "CORROBORATED", diff_res["data"]["counterexamples"]
    assert diff_res["data"]["passed"] is True
    assert diff_res["data"]["adversarial_escapes"] == 0
    assert diff_res["data"]["dirty_external_writes"] == 0


# =====================================================================
# 7. 真机联调测试：本机 Docker 华夏 ERP（含 P1-A / P1-B / P1-C 全实测核账 + 波普尔同态 + 沙盘隔离）
# =====================================================================
def test_live_docker_huaxia_erp_end_to_end_with_p1_regressions(tmp_path: Path) -> None:
    """直连本机 Docker 运行中的华夏 ERP（http://127.0.0.1:19999/jshERP-boot）实测全闭环与 3 大 P1 回归。"""
    live_client = HuaxiaErpHttpClient(base_url="http://127.0.0.1:19999/jshERP-boot")
    if not live_client.ping():
        pytest.skip("本机 Docker 华夏 ERP (127.0.0.1:19999) 未启动")

    db_path = tmp_path / "live_huaxia_erp.sqlite3"
    rt = build_runtime(
        db_url=f"sqlite:///{db_path}",
        adapter_state_dir=tmp_path / "adapters",
        client=live_client,
        auto_sync_master_data=True,
    )
    try:
        assert getattr(rt, "_is_live_huaxia_erp") is True

        ops_sdk = rt.osdk(Actor(actor_id="human:ops_chen", role="OperationsManager"))
        buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="ProcurementSpecialist"))
        sales_sdk = rt.osdk(Actor(actor_id="human:sales_zhou", role="SalesSpecialist"))
        wh_sdk = rt.osdk(Actor(actor_id="human:warehouse_zhao", role="WarehouseKeeper"))
        fin_sdk = rt.osdk(Actor(actor_id="human:finance_sun", role="FinanceAccountant"))

        # --- P1-A 真机校验：分仓库存与 /material/getListWithStock 100% 一致 ---
        local_clothes = ops_sdk.services.invoke(dom.ErpQueryService, "query_product_stock", product_id="PRD-JSHERP-619")
        live_clothes = fetch_live_erp_stock(rt, barcode="1014")
        live_clothes_total = sum((Decimal(it["available_qty"]) for it in live_clothes["items"]), Decimal("0.00"))
        assert Decimal(local_clothes.total_qty) == live_clothes_total
        assert Decimal(local_clothes.total_qty) > Decimal("0.00")

        local_all_stock = ops_sdk.services.invoke(dom.ErpQueryService, "query_product_stock")
        live_all_stock = fetch_live_erp_stock(rt)
        live_all_total = sum((Decimal(it["available_qty"]) for it in live_all_stock["items"]), Decimal("0.00"))
        assert Decimal(local_all_stock.total_qty) == live_all_total

        # --- P1-B 真机校验：初始三头余额完全一致 ---
        live_bal_before = fetch_live_erp_balances(rt)
        local_accounts = ops_sdk.objects(dom.SettlementAccount).all()
        local_bal_map = {a.name: Decimal(str(a.current_balance)) for a in local_accounts}
        live_bal_map = {a["account_name"]: Decimal(a["current_balance"]) for a in live_bal_before["accounts"]}
        assert local_bal_map == live_bal_map
        assert all(v >= Decimal("0.00") for v in local_bal_map.values())
        acc1_bal_before = live_bal_map["账户1"]

        # 二次同步 0 回声 + 初始波普尔探针同态
        rep2 = sync_all_master_data(rt)
        assert rep2["warehouses_synced"] == 0
        assert rep2["products_synced"] == 0
        assert rep2["partners_synced"] == 0
        assert rep2["accounts_synced"] == 0
        assert rep2["stocks_synced"] == 0
        _assert_probe_homomorphic(rt)

        # --- 实推 6 大类单据并独立核账 ---
        tag = f"RFC4-{int(time.time())}"

        # 1) 采购订单 (CGDD) + P1-C 真机反审核与重审复审验证
        po_id = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "4", "buy_rate": "12.00"}],
            remark=f"真机RFC4采购订单-{tag}",
        ).return_value["doc_id"]
        buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit")
        orig_po_ext = rt.crosswalk_external_id("huaxia_erp_sync", "PurchaseOrder", po_id)
        assert orig_po_ext and orig_po_ext.startswith("CGDD")
        assert _sync_link_for(rt, "PurchaseOrder", po_id)["sync_status"] == "SYNCED"
        assert live_client.get_depot_bill_by_number(orig_po_ext)["status"] == "1"

        ops_sdk.objects(dom.PurchaseOrder).call(po_id, "unaudit")
        assert ops_sdk.objects(dom.PurchaseOrder).get(po_id).status == "draft"
        po_un_link = _sync_link_for(rt, "PurchaseOrder", po_id)
        assert po_un_link["sync_status"] == "NOT_SYNCED" and po_un_link["external_id"] == orig_po_ext
        assert live_client.get_depot_bill_by_number(orig_po_ext)["status"] == "0"

        pos_count_before_reaudit = len(live_client.list_depot_bills(bill_type="其它", sub_type="采购订单"))
        buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert buyer_sdk.objects(dom.PurchaseOrder).get(po_id).status == "approved"
        po_re_link = _sync_link_for(rt, "PurchaseOrder", po_id)
        assert po_re_link["sync_status"] == "SYNCED" and po_re_link["external_id"] == orig_po_ext
        assert live_client.get_depot_bill_by_number(orig_po_ext)["status"] == "1"
        assert len(live_client.list_depot_bills(bill_type="其它", sub_type="采购订单")) == pos_count_before_reaudit

        # 2) 采购入库单 (CGRK)
        pin_id = wh_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_stock_doc",
            purchase_doc_type="purchase_in",
            supplier_id="PRT-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            po_id=po_id,
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "4", "buy_rate": "12.00"}],
            remark=f"真机RFC4采购入库-{tag}",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.PurchaseStockDoc).call(pin_id, "audit")
        pin_ext = rt.crosswalk_external_id("huaxia_erp_sync", "PurchaseStockDoc", pin_id)
        assert pin_ext and pin_ext.startswith("CGRK")
        assert live_client.get_depot_bill_by_number(pin_ext)["status"] == "1"

        # 3) 销售订单 (XSDD) & 4) 销售出库单 (XSCK)
        so_id = sales_sdk.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "1", "unit_price": "14.00"}],
            remark=f"真机RFC4销售订单-{tag}",
        ).return_value["doc_id"]
        sales_sdk.objects(dom.SalesOrder).call(so_id, "submit")
        so_ext = rt.crosswalk_external_id("huaxia_erp_sync", "SalesOrder", so_id)
        assert so_ext and so_ext.startswith("XSDD")

        sout_id = wh_sdk.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            so_id=so_id,
            lines=[{"product_id": "PRD-JSHERP-619", "qty": "1", "unit_price": "14.00"}],
            remark=f"真机RFC4销售出库-{tag}",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.SalesStockDoc).call(sout_id, "audit")
        sout_ext = rt.crosswalk_external_id("huaxia_erp_sync", "SalesStockDoc", sout_id)
        assert sout_ext and sout_ext.startswith("XSCK")

        # 4b) R2 P1 真机回归：破价特批销售出库（若真机库存已耗尽，先正常采购补货 4 件确保可重复实测）
        director_sdk = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalDirectorOrgan"))
        stock_1003_before = next(
            (Decimal(it["available_qty"]) for it in fetch_live_erp_stock(rt, barcode="1003")["items"] if it["warehouse_name"] == "仓库1"),
            Decimal("0.00"),
        )
        if stock_1003_before < Decimal("2.00"):
            repl_pin = wh_sdk.services.invoke(
                dom.ProcurementService,
                "create_purchase_stock_doc",
                purchase_doc_type="purchase_in",
                supplier_id="PRT-JSHERP-74",
                warehouse_id="WH-JSHERP-14",
                lines=[{"product_id": "PRD-JSHERP-570", "qty": "4", "buy_rate": "10.00"}],
                remark=f"真机RFC4特批前补货-{tag}",
            ).return_value["doc_id"]
            wh_sdk.objects(dom.PurchaseStockDoc).call(repl_pin, "audit")
            stock_1003_before = next(
                (Decimal(it["available_qty"]) for it in fetch_live_erp_stock(rt, barcode="1003")["items"] if it["warehouse_name"] == "仓库1"),
                Decimal("0.00"),
            )
        sp_so_id = sales_sdk.services.invoke(
            dom.SalesService,
            "create_sales_order",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            lines=[{"product_id": "PRD-JSHERP-570", "qty": "2", "unit_price": "11.00"}],
            remark=f"真机RFC4破价特批销售单-{tag}",
        ).return_value["doc_id"]
        sp_task_id = sales_sdk.objects(dom.SalesOrder).call(sp_so_id, "submit").return_value
        director_sdk.work_items.complete(
            sp_task_id,
            resolution="同意破价特批",
            result_payload={"approved": True, "comment": "真机同意商品3按11元破价出库"},
        )
        sp_so = sales_sdk.objects(dom.SalesOrder).get(sp_so_id)
        assert sp_so.status == "approved" and sp_so.special_price_approved is True

        sp_sout_id = wh_sdk.services.invoke(
            dom.SalesService,
            "create_sales_stock_doc",
            sales_doc_type="sales_out",
            customer_id="PRT-JSHERP-71",
            warehouse_id="WH-JSHERP-14",
            so_id=sp_so_id,
            lines=[{"product_id": "PRD-JSHERP-570", "qty": "2", "unit_price": "11.00"}],
            remark=f"真机RFC4破价特批销售出库-{tag}",
        ).return_value["doc_id"]
        wh_sdk.objects(dom.SalesStockDoc).call(sp_sout_id, "audit")
        sp_ext_no = rt.crosswalk_external_id("huaxia_erp_sync", "SalesStockDoc", sp_sout_id)
        assert sp_ext_no and sp_ext_no.startswith("XSCK")

        sp_erp = live_client.get_depot_bill_by_number(sp_ext_no)
        assert sp_erp is not None and str(sp_erp.get("status")) == "1"
        assert Decimal(str(sp_erp.get("discountLastMoney"))) == Decimal("22.00")
        assert Decimal(str(sp_erp.get("discountMoney"))) == Decimal("4.00")
        assert Decimal(str(sp_erp.get("debt"))) == Decimal("22.00")
        assert "破价特批折让 4.00 元" in str(sp_erp.get("remark") or "")

        stock_1003_after = next(
            (Decimal(it["available_qty"]) for it in fetch_live_erp_stock(rt, barcode="1003")["items"] if it["warehouse_name"] == "仓库1"),
            Decimal("0.00"),
        )
        assert stock_1003_after == stock_1003_before - Decimal("2.00")

        wh_sdk.objects(dom.SalesStockDoc).call(sp_sout_id, "unaudit")
        assert _sync_link_for(rt, "SalesStockDoc", sp_sout_id)["sync_status"] == "NOT_SYNCED"
        assert str(live_client.get_depot_bill_by_number(sp_ext_no).get("status")) == "0"

        xsck_before_re = len(live_client.list_depot_bills(bill_type="出库", sub_type="销售"))
        wh_sdk.objects(dom.SalesStockDoc).call(sp_sout_id, "audit")
        assert _sync_link_for(rt, "SalesStockDoc", sp_sout_id)["sync_status"] == "SYNCED"
        assert str(live_client.get_depot_bill_by_number(sp_ext_no).get("status")) == "1"
        assert len(live_client.list_depot_bills(bill_type="出库", sub_type="销售")) == xsck_before_re

        # 5) 仓间调拨单 (DBCK)
        trf_id = wh_sdk.services.invoke(
            dom.WarehouseService,
            "create_stock_transfer",
            from_warehouse_id="WH-JSHERP-14",
            to_warehouse_id="WH-JSHERP-15",
            product_id="PRD-JSHERP-619",
            qty="1",
            remark=f"真机RFC4仓间调拨-{tag}",
        ).return_value["transfer_id"]
        wh_sdk.objects(dom.StockTransferDoc).call(trf_id, "audit")
        trf_ext = rt.crosswalk_external_id("huaxia_erp_sync", "StockTransferDoc", trf_id)
        assert trf_ext and trf_ext.startswith("DBCK")

        # 6) 财务单据：客户收款单 (SK) + P1-B 实时余额 + P1-C 反审复审
        rcpt_id = fin_sdk.services.invoke(
            dom.FinanceService,
            "create_customer_receipt",
            customer_id="PRT-JSHERP-71",
            account_id="ACC-JSHERP-17",
            amount="14.00",
            related_sales_doc_id=sout_id,
            remark=f"真机RFC4客户收款-{tag}",
        ).return_value["voucher_id"]
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")
        orig_sk_ext = rt.crosswalk_external_id("huaxia_erp_sync", "FinanceVoucher", rcpt_id)
        assert orig_sk_ext and orig_sk_ext.startswith("SK")
        assert live_client.get_account_bill_by_number(orig_sk_ext)["status"] == "1"

        live_bal_after_sk = fetch_live_erp_balances(rt)
        acc1_bal_after_sk = next(Decimal(a["current_balance"]) for a in live_bal_after_sk["accounts"] if a["account_name"] == "账户1")
        assert acc1_bal_after_sk == acc1_bal_before + Decimal("14.00")

        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "unaudit")
        assert _sync_link_for(rt, "FinanceVoucher", rcpt_id)["sync_status"] == "NOT_SYNCED"
        assert live_client.get_account_bill_by_number(orig_sk_ext)["status"] == "0"

        sk_count_before_reaudit = len(live_client.list_account_bills(bill_type="收款"))
        fin_sdk.objects(dom.FinanceVoucher).call(rcpt_id, "audit")
        assert _sync_link_for(rt, "FinanceVoucher", rcpt_id)["sync_status"] == "SYNCED"
        assert live_client.get_account_bill_by_number(orig_sk_ext)["status"] == "1"
        assert len(live_client.list_account_bills(bill_type="收款")) == sk_count_before_reaudit

        # 真机全闭环后波普尔双世界同态 100% 一致
        _assert_probe_homomorphic(rt)

        # M0 沙盘隔离验证：沙盘下提交订单静默熔断、严禁污染真机华夏 ERP，且非管理员视角零 PSM 泄露
        pos_before_sb = len(live_client.list_depot_bills(bill_type="其它", sub_type="采购订单"))
        srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "m0_sessions.json")
        try:
            sb = srv.call_tool(
                "open_session",
                {
                    "runtime_module": RUNTIME_PATH,
                    "role": "ProcurementSpecialist",
                    "actor_id": "human:buyer_lin",
                    "mode": "sandbox",
                    "db_path": str(db_path),
                    "emit_cards": False,
                },
            )
            assert sb["ok"]
            sbid = sb["data"]["session_id"]
            sb_po = srv.call_tool(
                "invoke_action",
                {
                    "session_id": sbid,
                    "action": "ProcurementService.create_purchase_order",
                    "params": {
                        "supplier_id": "PRT-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "lines": [{"product_id": "PRD-JSHERP-619", "qty": "2", "buy_rate": "12.00"}],
                        "remark": "沙盘隔离验证-严禁写入真ERP",
                    },
                },
            )
            assert sb_po["ok"]
            sb_po_id = sb_po["data"]["result"]["return_value"]["doc_id"]
            assert srv.call_tool("invoke_action", {"session_id": sbid, "action": "PurchaseOrder.submit", "params": {"po_id": sb_po_id}})["ok"]

            # 宪法 #6：普通业务员沙盘视角不可见 PSM 同步拦截明细，但物理华夏 ERP 零新增单据
            buyer_intercepts = srv.call_tool("world_ops", {"session_id": sbid, "op": "sandbox_intercepts"})
            assert buyer_intercepts["ok"] and buyer_intercepts["data"]["sandbox_isolated"] is True
            assert buyer_intercepts["data"]["count"] == 0
            assert len(live_client.list_depot_bills(bill_type="其它", sub_type="采购订单")) == pos_before_sb

            # 管理员沙盘会话视角可见 PSM 静默拦截记录，且物理华夏 ERP 依然零新增单据
            adm_sb = srv.call_tool(
                "open_session",
                {
                    "runtime_module": RUNTIME_PATH,
                    "role": "admin",
                    "actor_id": "system:admin",
                    "mode": "sandbox",
                    "db_path": str(db_path),
                    "emit_cards": False,
                },
            )
            assert adm_sb["ok"]
            adm_sid = adm_sb["data"]["session_id"]
            adm_po = srv.call_tool(
                "invoke_action",
                {
                    "session_id": adm_sid,
                    "action": "ProcurementService.create_purchase_order",
                    "params": {
                        "supplier_id": "PRT-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "lines": [{"product_id": "PRD-JSHERP-619", "qty": "2", "buy_rate": "12.00"}],
                        "remark": "管理员沙盘拦截核验-严禁写入真ERP",
                    },
                },
            )
            assert adm_po["ok"]
            adm_po_id = adm_po["data"]["result"]["return_value"]["doc_id"]
            assert srv.call_tool("invoke_action", {"session_id": adm_sid, "action": "PurchaseOrder.submit", "params": {"po_id": adm_po_id}})["ok"]
            adm_intercepts = srv.call_tool("world_ops", {"session_id": adm_sid, "op": "sandbox_intercepts"})
            assert adm_intercepts["ok"] and adm_intercepts["data"]["sandbox_isolated"] is True
            assert adm_intercepts["data"]["count"] >= 1
            assert len(live_client.list_depot_bills(bill_type="其它", sub_type="采购订单")) == pos_before_sb
        finally:
            srv.session_manager.close_all()

        print(
            f"\n[LIVE RFC-0004 VERIFIED] clothes_stock={local_clothes.total_qty} "
            f"acc1={acc1_bal_before}->{acc1_bal_after_sk} "
            f"PO(un+re)={orig_po_ext} PIN={pin_ext} SO={so_ext} "
            f"SOUT={sout_ext} SP_SOUT(22.00,un+re)={sp_ext_no} "
            f"1003_stock={stock_1003_before}->{stock_1003_after} "
            f"TRF={trf_ext} SK(un+re)={orig_sk_ext}"
        )
    finally:
        rt.close()
