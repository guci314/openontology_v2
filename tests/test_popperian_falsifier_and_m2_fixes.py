"""Tests for Track A (Ref.where filtering, non-leaking purchase/sales Ref prices, readonly Ref enrichment,
Mailbox auto-refresh) & Track B (v4 Popperian DifferentialFalsifier, ΔS_ext SQLiteFootprintProbe,
CallableSnapshotProbe homomorphism diff, Outbox zero-failure gate, and FDE MCP tool).
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology.dsl import (
    Actor,
    AgentInterface,
    Entity,
    Ontology,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    op,
)
from openontology.mcp.fde_tools import create_fde_mcp_server
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime import (
    CallableSnapshotProbe,
    DifferentialFalsifier,
    OntologyRuntime,
    SQLiteFootprintProbe,
    ServiceAdapter,
    analyze_ledger_coverage,
)


def test_ref_where_filtering_context_price_isolation_and_readonly_ref_dropdown(tmp_path: Path) -> None:
    mod_file = tmp_path / "erp_ref_demo.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from openontology.dsl import Actor, Entity, Ontology, Ref, Role, Service, TxContext, field, op
from openontology.runtime import OntologyRuntime

onto = Ontology("erp_ref_demo", description="采销主数据演示")

@onto.entity
class Partner(Entity):
    """往来单位"""
    partner_id: str = field(primary_key=True, description="往来单位编号")
    name: str = field(description="单位名称")
    partner_type: str = field(default="supplier", description="类型")

@onto.entity
class Product(Entity):
    """商品档案"""
    sku_id: str = field(primary_key=True, description="商品编号")
    name: str = field(description="商品名称")
    purchase_price: Decimal = field(default=Decimal("10.00"), description="参考采购价")
    min_sale_price: Decimal = field(default=Decimal("13.00"), description="最低售价")
    retail_price: Decimal = field(default=Decimal("20.00"), description="参考销售价")
    secret_cost_price: Decimal = field(default=Decimal("8.50"), masked=True, description="内部底价")

@onto.role
class TraderRole(Role):
    """业务专员"""

@onto.service
class TradeService(Service):
    @op(roles=("TraderRole",), description="创建采购单")
    def create_purchase_order(
        self,
        tx: TxContext,
        supplier_id: Ref.where(Partner, partner_type="supplier"),
        sku_id: Ref[Product],
        qty: int = 1,
    ) -> str:
        return f"PO:{supplier_id}:{sku_id}:{qty}"

    @op(roles=("TraderRole",), description="创建销售单")
    def create_sales_order(
        self,
        tx: TxContext,
        customer_id: Ref.where(Partner, partner_type="customer"),
        sku_id: Ref[Product],
        qty: int = 1,
    ) -> str:
        return f"SO:{customer_id}:{sku_id}:{qty}"

    @op(roles=("TraderRole",), readonly=True, description="查询往来对账单")
    def partner_statement(self, tx: TxContext, partner_id: str) -> dict:
        p = tx.get(Partner, partner_id)
        return {"partner_id": partner_id, "name": p.name if p else ""}

@onto.action(roles=("admin",), description="初始化演示主数据")
def seed_demo(tx: TxContext) -> str:
    if not tx.query(Partner):
        tx.add(Partner(partner_id="SUP-1", name="华强供应商", partner_type="supplier"))
        tx.add(Partner(partner_id="CUST-1", name="大润发客户", partner_type="customer"))
        tx.add(Product(sku_id="SKU-1", name="蓝牙耳机"))
    return "ok"

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    sdk = rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True))
    if not sdk.objects(Partner).all():
        sdk.actions.invoke("seed_demo")
    return rt
''',
        encoding="utf-8",
    )

    db_file = tmp_path / "ref_demo.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True)
    try:
        r = srv.call_tool(
            "open_session",
            {
                "runtime_module": str(mod_file),
                "role": "TraderRole",
                "actor_id": "human:trader_1",
                "mode": "live",
                "db_path": str(db_file),
            },
        )
        assert r["ok"] is True, r
        sid = r["data"]["session_id"]

        # 1. Purchase form: supplier_id filtered to SUP-1 ONLY; sku_id picks purchase_price=10.00 (NOT retail 20 or min 13 or masked 8.50!)
        po_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "TradeService.create_purchase_order", "params": {}, "form_only": True},
        )
        po_props = po_form["data"]["card"]["payload"]["input_schema"]["properties"]
        sup_vals = [o["value"] for o in po_props["supplier_id"]["x-oo-options"]]
        assert sup_vals == ["SUP-1"]
        po_sku_opt = po_props["sku_id"]["x-oo-options"][0]
        assert po_sku_opt["meta"]["unit_price"] == "10.00"
        assert "¥10.00" in po_sku_opt["label"]
        assert "20.00" not in po_sku_opt["label"] and "8.50" not in po_sku_opt["label"]

        # 2. Sales form: customer_id filtered to CUST-1 ONLY; sku_id picks retail_price=20.00 (NEVER min_sale_price=13 or purchase_price=10!)
        so_form = srv.call_tool(
            "dry_run_action",
            {"session_id": sid, "action": "TradeService.create_sales_order", "params": {}, "form_only": True},
        )
        so_props = so_form["data"]["card"]["payload"]["input_schema"]["properties"]
        cust_vals = [o["value"] for o in so_props["customer_id"]["x-oo-options"]]
        assert cust_vals == ["CUST-1"]
        so_sku_opt = so_props["sku_id"]["x-oo-options"][0]
        assert so_sku_opt["meta"]["unit_price"] == "20.00"
        assert "¥20.00" in so_sku_opt["label"]
        assert "13.00" not in so_sku_opt["label"] and "10.00" not in so_sku_opt["label"]

        # 3. Readonly service form automatically enriches partner_id with Ref dropdown options (without bogus price suffix)
        ro_form = srv.call_tool(
            "call_readonly_service",
            {
                "session_id": sid,
                "service": "TradeService",
                "operation": "partner_statement",
                "params": {},
                "form_only": True,
            },
        )
        ro_props = ro_form["data"]["card"]["payload"]["input_schema"]["properties"]
        assert set(o["value"] for o in ro_props["partner_id"]["x-oo-options"]) == {"SUP-1", "CUST-1"}
    finally:
        srv.session_manager.close_all()


def test_popperian_differential_falsifier_homomorphism_delta_s_ext_and_outbox_gate(tmp_path: Path) -> None:
    ext_db = tmp_path / "external_erp.sqlite3"
    conn = sqlite3.connect(str(ext_db))
    conn.execute("CREATE TABLE erp_orders (order_no TEXT PRIMARY KEY, status TEXT, amount TEXT)")
    conn.execute("CREATE TABLE erp_ledger (order_no TEXT PRIMARY KEY, posted_amount TEXT)")
    conn.execute("CREATE TABLE draft_staging (order_no TEXT PRIMARY KEY)")
    conn.commit()
    conn.close()

    onto = Ontology("popper_demo", description="波普尔差分测试订单")

    @onto.entity
    class Order(Entity):
        """销售订单"""
        __transitions__ = {
            "draft": ("approved", "cancelled"),
            "approved": ("draft",),
            "cancelled": (),
        }
        __state_labels__ = {"draft": "草稿", "approved": "已审核", "cancelled": "已作废"}

        order_id: str = field(primary_key=True, auto_generate=True, id_prefix="ORD", description="订单号")
        amount: Decimal = field(default=Decimal("100.00"), description="金额")
        status: str = field(default="draft", description="状态")
        sync_status: str = field(default="pending", description="同步状态")

        @action(roles=("SalesRole",), description="审核订单")
        def approve(self, tx: TxContext) -> str:
            self.status = "approved"
            self.sync_status = "synced"
            tx.emit_service_call(ErpApi, "push_order", params={"order_id": self.order_id, "amount": str(self.amount)})
            return self.order_id

        @action(roles=("SalesRole",), description="反审核订单")
        def unaudit(self, tx: TxContext) -> str:
            self.status = "draft"
            self.sync_status = "pending"
            return self.order_id

        @action(roles=("SalesRole",), description="作废订单")
        def cancel(self, tx: TxContext) -> str:
            self.status = "cancelled"
            return self.order_id

    @onto.action(roles=("SalesRole",), description="创建销售订单")
    def create_order(tx: TxContext, order_id: str = "", amount: Decimal = Decimal("100.00")) -> str:
        oid = order_id.strip() or "ORD-1"
        tx.add(Order(order_id=oid, amount=amount))
        return oid

    @onto.role
    class SalesRole(Role):
        """销售专员"""

    @onto.role
    class ViewerRole(Role):
        """只读访客"""

    @onto.service_interface
    class ErpApi(ServiceInterface):
        """外部 ERP 推单接口"""
        @op(description="推送审核订单")
        def push_order(self, order_id: str, amount: str) -> dict[str, Any]: ...

    # Case 1: Healthy adapter writes BOTH erp_orders & erp_ledger -> CORROBORATED!
    class GoodErpImpl:
        def push_order(self, order_id: str, amount: str) -> dict[str, Any]:
            c = sqlite3.connect(str(ext_db))
            c.execute("INSERT OR REPLACE INTO erp_orders VALUES (?, 'approved', ?)", (order_id, amount))
            c.execute("INSERT OR REPLACE INTO erp_ledger VALUES (?, ?)", (order_id, amount))
            c.commit()
            c.close()
            return {"ok": True}

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    rt.bind("ErpApi", ServiceAdapter(GoodErpImpl()))

    def _snap_sqlite(c: sqlite3.Connection) -> dict[str, Any]:
        rows = [
            {"order_id": r["order_no"], "status": r["status"], "amount": Decimal(r["amount"])}
            for r in c.execute("SELECT order_no, status, amount FROM erp_orders").fetchall()
        ]
        return {"Order": rows}

    probe = SQLiteFootprintProbe(
        ext_db,
        snapshot_m0_fn=_snap_sqlite,
        expected_tables=("erp_orders", "erp_ledger"),
    )
    falsifier = DifferentialFalsifier(min_action_coverage=0.5, min_transition_coverage=0.3)
    rep = falsifier.evaluate(
        rt,
        seed_steps=[
            {"role": "SalesRole", "action": "create_order", "params": {"order_id": "ORD-100", "amount": "250.00"}},
            {"role": "SalesRole", "action": "Order.approve", "params": {"order_id": "ORD-100"}},
        ],
        probe=probe,
        run_bfs_exploration=False,
        run_adversarial=True,
    )
    assert rep.verdict == "CORROBORATED", rep.to_dict()
    assert rep.adversarial_cases_executed >= 4
    assert rep.adversarial_escapes == 0
    assert rep.dirty_external_writes == 0
    assert "erp_orders" in rep.physical_table_deltas and "erp_ledger" in rep.physical_table_deltas
    # Business gap hints mention uncovered transitions in pure Chinese (zero English class names!)
    assert any("已作废" in h for h in rep.coverage.business_gap_hints)
    assert all("Order." not in h for h in rep.coverage.business_gap_hints)

    # Case 2: Tamper external ERP amount (250.00 -> 199.00) -> Popperian dual-world diff MUST return FALSIFIED!
    c = sqlite3.connect(str(ext_db))
    c.execute("UPDATE erp_orders SET amount='199.00' WHERE order_no='ORD-100'")
    c.commit()
    c.close()
    rep_mismatch = falsifier.evaluate(rt, probe=probe, run_bfs_exploration=False, run_adversarial=False)
    assert rep_mismatch.verdict == "FALSIFIED"
    assert any(ce.kind == "HOMOMORPHISM_MISMATCH" for ce in rep_mismatch.counterexamples)

    # Case 3: Truncated multi-step write (writes erp_orders + draft_staging, forgets erp_ledger) -> ΔS_ext catches BOTH!
    ext_db2 = tmp_path / "external_bad.sqlite3"
    c2 = sqlite3.connect(str(ext_db2))
    c2.execute("CREATE TABLE erp_orders (order_no TEXT PRIMARY KEY, status TEXT, amount TEXT)")
    c2.execute("CREATE TABLE erp_ledger (order_no TEXT PRIMARY KEY, posted_amount TEXT)")
    c2.execute("CREATE TABLE draft_staging (order_no TEXT PRIMARY KEY)")
    c2.commit()
    c2.close()

    class TruncatedImpl:
        def push_order(self, order_id: str, amount: str) -> dict[str, Any]:
            cc = sqlite3.connect(str(ext_db2))
            cc.execute("INSERT OR REPLACE INTO erp_orders VALUES (?, 'approved', ?)", (order_id, amount))
            cc.execute("INSERT OR REPLACE INTO draft_staging VALUES (?)", (order_id,))
            cc.commit()
            cc.close()
            return {"ok": True}

    rt2 = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    rt2.bind("ErpApi", ServiceAdapter(TruncatedImpl()))
    probe2 = SQLiteFootprintProbe(
        ext_db2,
        snapshot_m0_fn=_snap_sqlite,
        expected_tables=("erp_orders", "erp_ledger"),
    )
    rep_trunc = DifferentialFalsifier().evaluate(
        rt2,
        seed_steps=[
            {"role": "SalesRole", "action": "create_order", "params": {"order_id": "ORD-200", "amount": "300.00"}},
            {"role": "SalesRole", "action": "Order.approve", "params": {"order_id": "ORD-200"}},
        ],
        probe=probe2,
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert rep_trunc.verdict == "FALSIFIED"
    kinds = {ce.kind for ce in rep_trunc.counterexamples}
    assert "TRUNCATED_MULTISTEP" in kinds
    assert "STAGING_TABLE_POLLUTION" in kinds

    # Case 4: Aggregate reconciliation via CallableSnapshotProbe (e.g. ERP total inventory mismatch)
    agg_probe = CallableSnapshotProbe(
        snapshot_m0_fn=lambda: {"__aggregates__": {"total_stock": Decimal("52.00")}},
        brain_aggregates_fn=lambda _rt: {"total_stock": Decimal("48.00")},
    )
    cov_agg = analyze_ledger_coverage(rt, probe=agg_probe)
    assert len(cov_agg.homomorphism_mismatches) == 1
    assert cov_agg.homomorphism_mismatches[0]["metric"] == "total_stock"

    # Case 5: Silent Outbox failure (e.g. Huaxia ERP 8500018 error) -> FALSIFIED with OUTBOX_SILENT_FAILURE!
    class FailingErpImpl:
        def push_order(self, order_id: str, amount: str) -> dict[str, Any]:
            raise RuntimeError("8500018: price below min sale floor")

    rt3 = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    rt3.bind("ErpApi", ServiceAdapter(FailingErpImpl()))
    rep_ob = DifferentialFalsifier().evaluate(
        rt3,
        seed_steps=[
            {"role": "SalesRole", "action": "create_order", "params": {"order_id": "ORD-300", "amount": "22.00"}},
            {"role": "SalesRole", "action": "Order.approve", "params": {"order_id": "ORD-300"}},
        ],
        run_bfs_exploration=False,
        run_adversarial=False,
    )
    assert rep_ob.verdict == "FALSIFIED"
    assert any(ce.kind == "OUTBOX_SILENT_FAILURE" for ce in rep_ob.counterexamples)

    rt.close()
    rt2.close()
    rt3.close()


def test_fde_mcp_verify_differential_falsification_end_to_end(monkeypatch) -> None:
    monkeypatch.setenv("OO_JSHERP_MODE", "fake")
    fde = create_fde_mcp_server(isolated=False)
    res = fde.call_tool(
        "verify_differential_falsification",
        {
            "runtime_module": "examples.erp_procurement.runtime.jsherp_runtime",
            "max_bfs_steps": 25,
        },
    )
    assert res["ok"] is True, res
    data = res["data"]
    assert data["verdict"] == "CORROBORATED"
    assert data["adversarial_cases_executed"] > 0
    assert data["adversarial_escapes"] == 0
    assert data["dirty_external_writes"] == 0
    assert data["coverage"]["outbox_failure_count"] == 0

    # require_probe=True enforces hard gate when runtime lacks build_reconciliation_probe()
    res_req = fde.call_tool(
        "verify_differential_falsification",
        {
            "runtime_module": "examples.erp_procurement.runtime.jsherp_runtime",
            "require_probe": True,
        },
    )
    assert res_req["ok"] is True
    assert res_req["data"]["verdict"] == "FALSIFIED"
    assert res_req["data"]["counterexamples"][0]["kind"] == "MISSING_RECONCILIATION_PROBE"
