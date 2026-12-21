"""Offline + LIVE Docker jshERP integration tests for OpenOntology v4."""

from __future__ import annotations

from pathlib import Path

import pytest

from openontology import Actor
from openontology.mcp.fde_tools import verify_wiring
from openontology.mcp.m0_tools import create_m0_mcp_server

from examples.erp_procurement.domain import procurement_domain as dom
from examples.erp_procurement.runtime.jsherp_runtime import (
    FakeJshErpClient,
    JshErpHttpClient,
    build_runtime,
    sync_all_master_data,
)

RUNTIME_PATH = str(Path(__file__).resolve().parents[1] / "runtime" / "jsherp_runtime.py")


def test_offline_jsherp_full_bidirectional_and_outbox_flow(tmp_path: Path) -> None:
    fake = FakeJshErpClient()
    rt = build_runtime(
        brain_db_url=f"sqlite:///{tmp_path / 'brain.sqlite3'}",
        adapter_state_dir=tmp_path / "state",
        client=fake,
        auto_sync_master_data=True,
    )
    try:
        # 1. Echo suppression on repeated pull
        rep2 = sync_all_master_data(rt)
        assert rep2["suppliers_synced"] == 0
        assert rep2["suppliers_skipped_echo"] == 2

        buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="BuyerRole"))
        admin_sdk = rt.osdk(Actor(actor_id="human:admin_chen", role="ProcurementAdminRole"))
        director_sdk = rt.osdk(Actor(actor_id="organ:director_wang", role="ApprovalMailboxOrgan"))

        # 2. Readonly live stock & accounts (zero ledger writes) + unified all-warehouse scope
        ledger_before = len(rt.ledger(limit=100))
        stock_one = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_live_stock", barcode="1014")
        stock_all = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_live_stock")
        accts = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_accounts")
        assert stock_one.query_scope == "全仓汇总库存"
        assert stock_one.total_skus == 1 and stock_one.items[0].product_name == "衣服"
        all_1014 = next(x for x in stock_all.items if x.barcode == "1014")
        assert stock_one.items[0].stock == all_1014.stock
        assert accts.account_count == 1
        assert len(rt.ledger(limit=100)) == ledger_before

        # 2b. P0 regression: colliding PO ID with different supplier/amount must NOT misbind legacy ERP order!
        fake.purchase_orders.append({
            "id": 699,
            "number": "CGDD00000000699",
            "organId": 68,
            "depotId": 14,
            "totalPrice": 60.0,
            "lines": [],
            "status": "1",
            "remark": "遗留旧单 [OO:PO-2026-001]",
        })

        # 3. Bidirectional supplier contact write-back + zero echo on next pull
        buyer_sdk.objects(dom.Supplier).call(
            "SUP-JSHERP-74",
            "update_contact",
            contact_name="季经理",
            description="OpenOntology v4 治理写回",
        )
        assert fake.get_supplier(74)["contacts"] == "季经理"
        rep3 = sync_all_master_data(rt)
        assert rep3["suppliers_synced"] == 0
        assert rep3["suppliers_skipped_echo"] == 2

        # 4. Large PO (> 5000) -> Mailbox approval -> auto-relay -> ServiceOutbox push -> ERP order no write-back
        created = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"sku_id": "SKU-JSHERP-619", "qty": "500", "unit_price": "12.00"}],
            remark="大额采购联调",
        ).return_value
        po_id = created["po_id"]
        task_id = buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit").return_value
        assert buyer_sdk.objects(dom.PurchaseOrder).get(po_id).status == "pending_approval"

        director_sdk.work_items.start(task_id)
        director_sdk.work_items.complete(
            task_id,
            resolution="批准采购",
            result_payload={"approved": True, "comment": "同意向供应商5下单"},
        )
        # Auto-relay flipped PO to approved
        assert admin_sdk.objects(dom.PurchaseOrder).get(po_id).status == "approved"

        # dry_run previews staged_outbox without writing to ERP
        dr = admin_sdk.actions.dry_run("PurchaseOrder.push_to_erp", po_id=po_id)
        assert dr.status == "DRY_RUN"
        assert len(dr.staged_outbox) == 1
        assert dr.staged_outbox[0]["operation"] == "create_purchase_order"
        assert len(fake.purchase_orders) == 1

        # Commit push_to_erp -> creates brand new ERP order (does NOT misbind legacy CGDD00000000699!)
        admin_sdk.actions.invoke("PurchaseOrder.push_to_erp", po_id=po_id, expected_diff_hash=dr.diff_hash)
        po = admin_sdk.objects(dom.PurchaseOrder).get(po_id)
        assert po.status == "synced_to_erp"
        assert po.erp_order_no.startswith("CGDD")
        assert po.erp_order_no != "CGDD00000000699"
        assert len(fake.purchase_orders) == 2
        assert fake.purchase_orders[-1]["number"] == po.erp_order_no
        assert fake.purchase_orders[-1]["totalPrice"] == 6000.0
    finally:
        rt.close()


def test_fde_verify_wiring_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    res = verify_wiring(RUNTIME_PATH, factory="build_runtime")
    assert res["ok"] is True, res


def test_live_docker_jsherp_end_to_end(tmp_path: Path) -> None:
    """Runs against the REAL running Docker jshERP at http://127.0.0.1:19999/jshERP-boot."""
    live_client = JshErpHttpClient(base_url="http://127.0.0.1:19999/jshERP-boot")
    if not live_client.ping():
        pytest.skip("Local Docker jshERP (127.0.0.1:19999) is not running")

    db_path = tmp_path / "live_jsherp_brain.sqlite3"
    rt = build_runtime(
        brain_db_url=f"sqlite:///{db_path}",
        adapter_state_dir=tmp_path / "adapters",
        client=live_client,
        auto_sync_master_data=True,
    )
    try:
        assert getattr(rt, "_is_live_jsherp") is True

        # 1. Verify real master data synced from live Docker jshERP
        buyer_sdk = rt.osdk(Actor(actor_id="human:buyer_lin", role="BuyerRole"))
        admin_sdk = rt.osdk(Actor(actor_id="human:admin_chen", role="ProcurementAdminRole"))

        summary = buyer_sdk.services.invoke(dom.ProcurementService, "inspect_local_summary")
        assert summary.supplier_count >= 3
        assert summary.warehouse_count >= 3
        assert summary.sku_count >= 9

        # 2. Verify echo suppression = 0 on second live sync
        rep_echo = sync_all_master_data(rt)
        assert rep_echo["suppliers_synced"] == 0
        assert rep_echo["suppliers_skipped_echo"] >= 3

        # 3. Verify live readonly stock & accounts query (zero ledger writes, consistent stock scope)
        ledger_before = len(rt.ledger(limit=200))
        live_stock = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_live_stock", barcode="1014")
        live_stock_all = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_live_stock")
        live_accts = buyer_sdk.call_readonly(dom.LegacyErpApi, "query_accounts")
        assert live_stock.total_skus == 1
        assert live_stock.items[0].product_name == "衣服"
        all_1014 = next(x for x in live_stock_all.items if x.barcode == "1014")
        assert live_stock.items[0].stock == all_1014.stock
        assert live_accts.account_count >= 1
        assert len(rt.ledger(limit=200)) == ledger_before

        # 4. Create real purchase order -> approve -> dry_run preview -> push to LIVE jshERP!
        created = buyer_sdk.services.invoke(
            dom.ProcurementService,
            "create_purchase_order",
            supplier_id="SUP-JSHERP-74",
            warehouse_id="WH-JSHERP-14",
            lines=[{"sku_id": "SKU-JSHERP-619", "qty": "5", "unit_price": "12.00", "remark": "OpenOntology v4 联调测试"}],
            remark="OpenOntology v4 实时对接华夏 ERP 采购单",
        ).return_value
        po_id = created["po_id"]
        assert created["total_amount"] == "60.00"
        buyer_sdk.objects(dom.PurchaseOrder).call(po_id, "submit")
        assert admin_sdk.objects(dom.PurchaseOrder).get(po_id).status == "approved"

        dr = admin_sdk.actions.dry_run("PurchaseOrder.push_to_erp", po_id=po_id)
        assert dr.status == "DRY_RUN"
        assert len(dr.staged_outbox) == 1

        # Commit -> real HTTP POST /depotHead/addDepotHeadAndDetail into Docker jshERP
        admin_sdk.actions.invoke("PurchaseOrder.push_to_erp", po_id=po_id, expected_diff_hash=dr.diff_hash)
        po = admin_sdk.objects(dom.PurchaseOrder).get(po_id)
        assert po.status == "synced_to_erp"
        assert po.erp_order_no.startswith("CGDD")

        # 5. Independently read back from live jshERP REST API to verify the PO really exists in Docker jshERP!
        live_pos = live_client.list_purchase_orders(number=po.erp_order_no)
        assert len(live_pos) == 1
        assert live_pos[0]["number"] == po.erp_order_no
        assert float(live_pos[0]["totalPrice"]) == 60.0

        # 6. Verify M0 Sandbox mode circuit-breaker blocks fake writes to LIVE Docker jshERP!
        pos_before_sandbox = len(live_client.list_purchase_orders())
        srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "m0_sessions.json")
        try:
            sb = srv.call_tool(
                "open_session",
                {
                    "runtime_module": RUNTIME_PATH,
                    "role": "ProcurementAdminRole",
                    "actor_id": "human:admin_chen",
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
                        "supplier_id": "SUP-JSHERP-74",
                        "warehouse_id": "WH-JSHERP-14",
                        "lines": [{"sku_id": "SKU-JSHERP-619", "qty": "2", "unit_price": "12.00"}],
                        "remark": "沙盘测试单-严禁写入真ERP",
                    },
                },
            )
            assert sb_po["ok"]
            sb_po_id = sb_po["data"]["result"]["return_value"]["po_id"]
            assert srv.call_tool("invoke_action", {"session_id": sbid, "action": "PurchaseOrder.submit", "params": {"po_id": sb_po_id}})["ok"]
            assert srv.call_tool("invoke_action", {"session_id": sbid, "action": "PurchaseOrder.push_to_erp", "params": {"po_id": sb_po_id}})["ok"]

            intercepts = srv.call_tool("world_ops", {"session_id": sbid, "op": "sandbox_intercepts"})
            assert intercepts["ok"]
            assert intercepts["data"]["sandbox_isolated"] is True
            assert intercepts["data"]["count"] >= 1
            assert len(intercepts["data"]["intercepted"]) >= 1
            assert len(live_client.list_purchase_orders()) == pos_before_sandbox
            print(f"\n[LIVE jshERP] Synced & verified real PO in Docker jshERP: {po.erp_order_no} (sandbox blocked fake writes cleanly)")
        finally:
            srv.session_manager.close_all()
    finally:
        rt.close()


def test_m0_card_editable_defaults_and_service_interface_return_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 regression ratchet:
    1. Entity detail action prefills editable current values into ``suggested_params`` (NOT locked ``prefill``).
    2. Readonly ``ServiceInterface.@op`` cards extract nested ``Value`` return field labels via ``output_type``.
    """
    db_path = tmp_path / "r2_cards.sqlite3"
    monkeypatch.setenv("JSHERP_FAKE_MODE", "1")
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "m0_r2_sessions.json")
    try:
        # Seed master data into sqlite via FakeJshErpClient
        rt = build_runtime(
            brain_db_url=f"sqlite:///{db_path}",
            adapter_state_dir=tmp_path / "state",
            client=FakeJshErpClient(),
            auto_sync_master_data=True,
        )
        rt.close()

        opened = srv.call_tool(
            "open_session",
            {
                "runtime_module": RUNTIME_PATH,
                "role": "BuyerRole",
                "actor_id": "human:buyer_lin",
                "mode": "live",
                "db_path": str(db_path),
                "emit_cards": True,
            },
        )
        assert opened["ok"]
        sid = opened["data"]["session_id"]

        # 1. Supplier detail card -> Supplier.update_contact keeps ONLY supplier_id locked in prefill,
        #    and puts contact_name in suggested_params so the inline input remains visible & editable.
        q = srv.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "Supplier", "where": {"supplier_id": "SUP-JSHERP-74"}, "limit": 1},
        )
        assert q["ok"]
        actions = q["data"]["card"]["payload"]["available_actions"]
        upd = next(a for a in actions if a["action"] == "Supplier.update_contact")
        assert upd["prefill"] == {"supplier_id": "SUP-JSHERP-74"}
        assert upd["suggested_params"]["contact_name"] == "小季"

        # 2. Readonly ServiceInterface.@op cards carry full Chinese return_field_labels
        st = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid, "service": "LegacyErpApi", "operation": "query_live_stock", "params": {}},
        )
        assert st["ok"]
        st_lbls = st["data"]["card"]["payload"]["return_field_labels"]
        for k in ("query_scope", "total_skus", "items", "barcode", "product_name", "unit", "stock", "purchase_price"):
            assert k in st_lbls and st_lbls[k] != k

        ac = srv.call_tool(
            "call_readonly_service",
            {"session_id": sid, "service": "LegacyErpApi", "operation": "query_accounts", "params": {}},
        )
        assert ac["ok"]
        ac_lbls = ac["data"]["card"]["payload"]["return_field_labels"]
        for k in ("account_count", "accounts", "account_id", "name", "current_amount", "enabled"):
            assert k in ac_lbls and ac_lbls[k] != k
    finally:
        srv.session_manager.close_all()


def test_week1_unscripted_customer_fixes_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ratchet all Week-1 unscripted customer findings:
    1. Zero-price line rejected at creation (no ¥0.00 dead drafts).
    2. WorkItem.reject ('拒单退回') immediately transitions PO from pending_approval -> rejected.
    3. revise_purchase_order edits draft/rejected PO lines, transitions back to draft, and allows resubmit.
    4. ui_hidden hides apply_approval_receipt from human homepage; base WorkItem hidden from entity list;
       SKU ref options carry price hint + meta.unit_price; child receipt summary formats Chinese bools.
    5. sync_master_data_from_erp refreshes master data via Outbox.
    """
    db_path = tmp_path / "w1_fixes.sqlite3"
    monkeypatch.setenv("JSHERP_FAKE_MODE", "1")
    rt = build_runtime(
        brain_db_url=f"sqlite:///{db_path}",
        adapter_state_dir=tmp_path / "state",
        client=FakeJshErpClient(),
        auto_sync_master_data=True,
    )
    rt.close()

    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "w1_sessions.json")
    try:
        buyer_sid = srv.call_tool(
            "open_session",
            {
                "runtime_module": RUNTIME_PATH,
                "role": "BuyerRole",
                "actor_id": "human:buyer_lin",
                "mode": "live",
                "db_path": str(db_path),
                "emit_cards": True,
            },
        )["data"]["session_id"]
        admin_sid = srv.call_tool(
            "open_session",
            {
                "runtime_module": RUNTIME_PATH,
                "role": "ProcurementAdminRole",
                "actor_id": "human:admin_chen",
                "mode": "live",
                "db_path": str(db_path),
                "emit_cards": True,
            },
        )["data"]["session_id"]
        mb_sid = srv.call_tool(
            "open_session",
            {
                "runtime_module": RUNTIME_PATH,
                "role": "ApprovalMailboxOrgan",
                "actor_id": "organ:director_wang",
                "mode": "live",
                "surface": "mailbox",
                "db_path": str(db_path),
                "emit_cards": True,
            },
        )["data"]["session_id"]

        # 4a. Admin homepage hides ui_hidden apply_approval_receipt & base WorkItem; exposes manual sync
        hb = srv.call_tool("get_role_handbook", {"session_id": admin_sid})
        assert hb["ok"]
        shortcuts = hb["data"]["card"]["payload"]["shortcuts"]
        write_names = {op["name"] for op in shortcuts["write_ops"]}
        assert "ProcurementService.apply_approval_receipt" not in write_names
        assert "ProcurementService.revise_purchase_order" not in write_names
        assert "ProcurementService.sync_master_data_from_erp" in write_names
        assert "WorkItem" not in shortcuts["entities"]
        assert "PurchaseApprovalTask" in shortcuts["entities"]

        # 4b. SKU ref options include reference price + meta.unit_price
        create_op = next(op for op in shortcuts["write_ops"] if op["name"] == "ProcurementService.create_purchase_order")
        sku_opts = create_op["input_schema"]["$defs"]["PurchaseLineInput"]["properties"]["sku_id"]["x-oo-options"]
        assert sku_opts and any("¥" in o["label"] and o.get("meta", {}).get("unit_price") for o in sku_opts)

        # 1. Zero unit_price rejected at creation time
        bad = srv.call_tool(
            "invoke_action",
            {
                "session_id": buyer_sid,
                "action": "ProcurementService.create_purchase_order",
                "params": {
                    "supplier_id": "SUP-JSHERP-74",
                    "warehouse_id": "WH-JSHERP-14",
                    "lines": [{"sku_id": "SKU-JSHERP-619", "qty": "2", "unit_price": "0"}],
                },
            },
        )
        assert not bad["ok"]

        # 2. Large PO -> submit -> Director clicks reject ('拒单退回') -> PO immediately rejected (NOT stuck!)
        po_res = srv.call_tool(
            "invoke_action",
            {
                "session_id": buyer_sid,
                "action": "ProcurementService.create_purchase_order",
                "params": {
                    "supplier_id": "SUP-JSHERP-74",
                    "warehouse_id": "WH-JSHERP-14",
                    "lines": [{"sku_id": "SKU-JSHERP-619", "qty": "300", "unit_price": "20.00"}],
                    "remark": "超额测试单",
                },
            },
        )
        assert po_res["ok"]
        po_id = po_res["data"]["result"]["return_value"]["po_id"]
        assert srv.call_tool("invoke_action", {"session_id": buyer_sid, "action": "PurchaseOrder.submit", "params": {"po_id": po_id}})["ok"]

        inbox = srv.call_tool("work_items", {"session_id": mb_sid, "op": "inbox"})
        assert inbox["ok"] and len(inbox["data"]["items"]) == 1
        task_id = inbox["data"]["items"][0]["item_id"]

        rej = srv.call_tool(
            "work_items",
            {"session_id": mb_sid, "op": "reject", "item_id": task_id, "reason": "预算超标，直接拒单退回"},
        )
        assert rej["ok"]

        po_after_rej = srv.call_tool(
            "query_objects",
            {"session_id": buyer_sid, "entity": "PurchaseOrder", "where": {"po_id": po_id}, "limit": 1},
        )
        assert po_after_rej["ok"]
        po_row = po_after_rej["data"]["items"][0]
        assert po_row["status"] == "rejected"
        assert "预算超标" in po_row["approval_comment"]

        # 3. Rejected PO detail card exposes revise_purchase_order WITH existing supplier/warehouse/lines prefilled!
        avail_actions = {a["action"]: a for a in po_after_rej["data"]["card"]["payload"]["available_actions"]}
        assert "ProcurementService.revise_purchase_order" in avail_actions
        rev_sug = avail_actions["ProcurementService.revise_purchase_order"].get("suggested_params") or {}
        assert rev_sug.get("supplier_id") == "SUP-JSHERP-74"
        assert rev_sug.get("warehouse_id") == "WH-JSHERP-14"
        assert isinstance(rev_sug.get("lines"), list) and len(rev_sug["lines"]) == 1
        assert rev_sug["lines"][0]["sku_id"] == "SKU-JSHERP-619"

        # Revise to ¥5,400 (still > ¥5,000) -> committed card primary button MUST jump back to PurchaseOrder (NOT line)!
        rev = srv.call_tool(
            "invoke_action",
            {
                "session_id": buyer_sid,
                "action": "ProcurementService.revise_purchase_order",
                "params": {
                    "po_id": po_id,
                    "lines": [{"sku_id": "SKU-JSHERP-619", "qty": "300", "unit_price": "18.00"}],
                    "remark": "已砍价至18元重报",
                },
            },
        )
        assert rev["ok"]
        assert rev["data"]["result"]["return_value"]["status"] == "draft"
        assert rev["data"]["result"]["return_value"]["total_amount"] == "5400.00"
        primary_inter = rev["data"]["card"]["interactions"][0]
        assert primary_inter["execution"]["params"]["entity"] == "PurchaseOrder"
        assert primary_inter["execution"]["params"]["where"] == {"po_id": po_id}

        # Resubmit -> Director approves 2nd task (I-002) -> latest receipt banner MUST show I-002 (NOT stale I-001)!
        assert srv.call_tool("invoke_action", {"session_id": buyer_sid, "action": "PurchaseOrder.submit", "params": {"po_id": po_id}})["ok"]
        inbox2 = srv.call_tool("work_items", {"session_id": mb_sid, "op": "inbox"})
        assert inbox2["ok"] and len(inbox2["data"]["items"]) == 1
        task2_id = inbox2["data"]["items"][0]["item_id"]
        assert srv.call_tool("work_items", {"session_id": mb_sid, "op": "start", "item_id": task2_id})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": mb_sid,
                "op": "complete",
                "item_id": task2_id,
                "result_payload": {"approved": True, "comment": "18元价格合理，同意批准"},
            },
        )["ok"]
        po_final_q = srv.call_tool("query_objects", {"session_id": buyer_sid, "entity": "PurchaseOrder", "where": {"po_id": po_id}, "limit": 1})
        assert po_final_q["ok"]
        assert po_final_q["data"]["items"][0]["status"] == "approved"
        receipts_after = po_final_q["data"]["card"]["payload"]["work_item_receipts"]
        assert len(receipts_after) == 1
        assert receipts_after[0]["item_id"] == task2_id
        assert receipts_after[0]["status"] == "COMPLETED"
        rel_tasks = next(
            (t for t in po_final_q["data"]["card"]["payload"].get("related_tables", []) if t.get("entity_type") == "PurchaseApprovalTask"),
            None,
        )
        assert rel_tasks is not None and len(rel_tasks.get("rows") or []) == 2

        # 5. Manual master-data sync button works via Outbox
        sync_res = srv.call_tool(
            "invoke_action",
            {"session_id": admin_sid, "action": "ProcurementService.sync_master_data_from_erp", "params": {}},
        )
        assert sync_res["ok"]
    finally:
        srv.session_manager.close_all()
