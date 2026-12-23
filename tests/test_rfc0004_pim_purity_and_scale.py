"""Permanent TDD Regression Suite for RFC-0004:
1. Pillar 1: PSM Declarative Transactional Sync (SyncRule) + Crosswalk auto-bind + PSM Transparency (Constitution #6)
   + Zero-Twin BidirectionalSyncAdapter (create_action/update_action) + FDE inspect_sync_links + Popperian Falsifier
2. Pillar 2: Closed Entity Archetypes (@onto.entity(kind=...)) + Static Modularization (onto.module(...), multi-file Gate 1)
   + Gate3_PIM_Sync_Pollution_Advisory + Gate_Ledger_Invariant_Advisory
3. Pillar 3: Mermaid Collaboration Denoising + L1 Value Stream Overview + L2 Process Flows (auto & @onto.flow)
   + L1/L2 Module Class Diagrams + M0 Role Card module/kind metadata
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import pytest

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    WorkItem,
    action,
    field,
    infer_entity_kind,
    op,
    skill,
    sop,
)
from openontology.mcp.builder_tools import check_pim_gates, inspect_ontology
from openontology.mcp.fde_tools import inspect_sync_links, verify_differential_falsification
from openontology.mcp.m0_tools import create_m0_mcp_server
from openontology.runtime import (
    BidirectionalSyncAdapter,
    CallableSnapshotProbe,
    DifferentialFalsifier,
    OntologyRuntime,
    ServiceAdapter,
    SyncRule,
)


# ---------------------------------------------------------------------------
# Pillar 1: Pure PIM + PSM SyncRule + PSM Transparency (Constitution #6)
# ---------------------------------------------------------------------------
def _build_pure_pim_trade_ontology() -> tuple[Ontology, dict[str, Any]]:
    onto = Ontology("pure_trade_demo", description="纯净商贸与库存业务本体")
    m_master = onto.module("master_data", label="基础档案", description="商品与往来单位基础档案")
    m_order = onto.module("orders", label="订单履约", description="采购下单与审批履约")
    m_ledger = onto.module("inventory", label="库存台账", description="实时库存余额台账")

    class BankPaymentApi(ServiceInterface):
        """外部银行支付网关（真实商业外部承诺）。"""

        @op
        def pay_supplier(self, order_id: str, amount: str) -> dict: ...

    onto.use(BankPaymentApi)

    @m_master.entity(kind="master")
    class CatalogItem(Entity):
        """商品目录档案"""

        item_id: str = field(primary_key=True, auto_generate=True, id_prefix="ITM-", description="商品编号")
        name: str = field(description="商品名称")
        unit_cost: Decimal = field(default=Decimal("0.00"), description="参考成本")
        supplier_secret_code: str = field(default="", masked=True, description="供应商保密结算号")
        status: str = field(default="active", description="状态")

        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "active": ("disabled", "archived"),
            "disabled": ("active", "archived"),
            "archived": (),
        }

        @action(roles=("OpsRole", "admin"))
        def update_profile(self, tx: TxContext, name: str = "", unit_cost: Decimal | None = None) -> None:
            """维护商品档案"""
            if name.strip():
                self.name = name.strip()
            if unit_cost is not None:
                self.unit_cost = unit_cost

        @action(roles=("OpsRole", "admin"))
        def disable(self, tx: TxContext) -> None:
            """停用商品"""
            self.status = "disabled"

        @action(roles=("OpsRole", "admin"))
        def enable(self, tx: TxContext) -> None:
            """启用商品"""
            self.status = "active"

        @action(roles=("OpsRole", "admin"))
        def archive(self, tx: TxContext) -> None:
            """归档商品"""
            self.status = "archived"

    @m_ledger.entity(kind="ledger")
    class StockLedger(Entity):
        """库存余额台账"""

        ledger_id: str = field(primary_key=True, description="台账编号")
        item_id: Ref[CatalogItem] = field(description="商品")
        qty_on_hand: Decimal = field(default=Decimal("0.00"), description="当前库存")

    @m_order.entity(kind="document")
    class TradeOrder(Entity):
        """贸易采购单（零外部同步字段！）"""

        order_id: str = field(primary_key=True, auto_generate=True, id_prefix="TO-", description="单据编号")
        item_id: Ref[CatalogItem] = field(description="采购商品")
        qty: Decimal = field(description="数量")
        total_amount: Decimal = field(description="总额")
        status: str = field(default="draft", description="状态")

        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("approved", "cancelled"),
            "approved": ("draft", "paid", "cancelled"),
            "paid": (),
            "cancelled": (),
        }

        @action(roles=("BuyerRole", "admin"))
        def approve(self, tx: TxContext) -> None:
            """审核采购单"""
            if self.status != "draft":
                raise InvariantError("仅草稿可审核", code="NOT_DRAFT")
            self.status = "approved"
            led = tx.get(StockLedger, f"LED-{self.item_id}")
            if led is None:
                tx.add(StockLedger(ledger_id=f"LED-{self.item_id}", item_id=self.item_id, qty_on_hand=self.qty))
            else:
                led.qty_on_hand = led.qty_on_hand + self.qty

        @action(roles=("BuyerRole", "admin"))
        def unaudit(self, tx: TxContext) -> None:
            """反审核采购单"""
            if self.status != "approved":
                raise InvariantError("仅已审核可反审核", code="NOT_APPROVED")
            self.status = "draft"
            led = tx.require(StockLedger, f"LED-{self.item_id}")
            led.qty_on_hand = led.qty_on_hand - self.qty

        @action(roles=("BuyerRole", "admin"))
        def settle_payment(self, tx: TxContext) -> None:
            """发起银行打款（真实商业外部承诺）"""
            if self.status != "approved":
                raise InvariantError("仅已审核可打款", code="NOT_APPROVED")
            self.status = "paid"
            tx.emit_service_call(
                BankPaymentApi,
                "pay_supplier",
                params={"order_id": self.order_id, "amount": str(self.total_amount)},
                idempotency_key=f"PAY:{self.order_id}",
                dead_letter_role="OpsRole",
            )

        @action(roles=("BuyerRole", "admin"))
        def cancel(self, tx: TxContext) -> None:
            """作废采购单"""
            if self.status not in ("draft", "approved"):
                raise InvariantError("不可作废", code="CANNOT_CANCEL")
            self.status = "cancelled"

    @m_master.service
    class MasterService(Service):
        """基础档案管理服务"""

        @op(roles=("OpsRole", "admin"))
        def register_item(
            self,
            tx: TxContext,
            name: str,
            unit_cost: Decimal = Decimal("0.00"),
            supplier_secret_code: str = "",
            item_id: str = "",
        ) -> str:
            """登记新商品"""
            iid = item_id or tx.generate_id(CatalogItem)
            tx.add(
                CatalogItem(
                    item_id=iid,
                    name=name,
                    unit_cost=unit_cost,
                    supplier_secret_code=supplier_secret_code,
                    status="active",
                )
            )
            return iid

    @m_order.service
    class OrderService(Service):
        """贸易订单服务"""

        @op(roles=("BuyerRole", "admin"))
        def create_order(self, tx: TxContext, item_id: Ref[CatalogItem], qty: Decimal, total_amount: Decimal) -> str:
            """创建采购单"""
            tx.require(CatalogItem, item_id)
            oid = tx.generate_id(TradeOrder)
            tx.add(TradeOrder(order_id=oid, item_id=item_id, qty=qty, total_amount=total_amount, status="draft"))
            return oid

    @m_ledger.invariant(code="NON_NEGATIVE_STOCK")
    def stock_non_negative(tx: ReadContext) -> None:
        """库存余额严禁为负数"""
        for led in tx.query(StockLedger):
            if led.qty_on_hand < Decimal("0.00"):
                raise InvariantError("库存为负", code="NON_NEGATIVE_STOCK")

    @m_order.role
    class BuyerRole(Role):
        """采购专员"""

        allowed_actions = (
            OrderService.create_order,
            TradeOrder.approve,
            TradeOrder.unaudit,
            TradeOrder.settle_payment,
            TradeOrder.cancel,
        )

        @sop(trigger="收到采购需求")
        def run_buy(self) -> str:
            """下单并审核"""

    @m_master.role
    class OpsRole(Role):
        """运维与主数据专员"""

        allowed_actions = (
            MasterService.register_item,
            CatalogItem.update_profile,
            CatalogItem.disable,
            CatalogItem.enable,
            CatalogItem.archive,
            WorkItem.start,
            WorkItem.complete,
            WorkItem.reject,
        )

        @sop(trigger="维护基础档案或处理死信告警")
        def run_ops(self) -> str:
            """维护商品档案并处理系统同步告警"""

    return onto, {
        "CatalogItem": CatalogItem,
        "StockLedger": StockLedger,
        "TradeOrder": TradeOrder,
        "MasterService": MasterService,
        "OrderService": OrderService,
        "BankPaymentApi": BankPaymentApi,
        "BuyerRole": BuyerRole,
        "OpsRole": OpsRole,
    }


def test_pillar1_psm_sync_rule_transparency_crosswalk_revert_and_sandbox() -> None:
    onto, refs = _build_pure_pim_trade_ontology()
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=True)
    ext_erp_docs: dict[str, dict[str, Any]] = {}
    bank_payments: list[dict[str, Any]] = []
    seq = {"n": 0}

    def _push_po(order_id: str, total_amount: str) -> dict[str, Any]:
        seq["n"] += 1
        ext_no = f"ERP-PO-{seq['n']:04d}"
        ext_erp_docs[ext_no] = {"external_id": ext_no, "order_id": order_id, "total_amount": total_amount, "status": "approved"}
        return {"external_doc_no": ext_no}

    def _unaudit_po(order_id: str, external_doc_no: str) -> dict[str, Any]:
        if external_doc_no in ext_erp_docs:
            ext_erp_docs[external_doc_no]["status"] = "draft"
        return {"reverted": True, "external_doc_no": external_doc_no}

    rt.bind_human_role(refs["BuyerRole"])
    rt.bind_human_role(refs["OpsRole"])
    rt.bind(
        refs["BankPaymentApi"],
        ServiceAdapter({"pay_supplier": lambda order_id, amount: bank_payments.append({"order_id": order_id, "amount": amount}) or {"paid": True}}),
    )
    # Pure PSM sync channel (ZERO ServiceInterface in PIM!)
    rt.bind_sync_channel("legacy_erp_sync", ServiceAdapter({"push_po": _push_po, "unaudit_po": _unaudit_po}))
    rt.bind_sync_rule(
        SyncRule(
            rule_id="erp_push_order",
            entity=refs["TradeOrder"],
            on_transition=(("draft",), ("approved",)),
            target="legacy_erp_sync",
            operation="push_po",
            build_payload=lambda ctx: {"order_id": ctx.entity_id, "total_amount": str(ctx.after.get("total_amount") or ctx.read_tx.require(refs["TradeOrder"], ctx.entity_id).total_amount)},
            extract_external_id=lambda res: str(res.get("external_doc_no") or ""),
            dead_letter_role="OpsRole",
        )
    )
    rt.bind_sync_rule(
        SyncRule(
            rule_id="erp_unaudit_order",
            entity=refs["TradeOrder"],
            on_transition=(("approved",), ("draft",)),
            when=lambda ctx: bool(ctx.external_id),
            target="legacy_erp_sync",
            operation="unaudit_po",
            build_payload=lambda ctx: {"order_id": ctx.entity_id, "external_doc_no": ctx.external_id},
            on_acknowledged="mark_unsynced",
            dead_letter_role="OpsRole",
        )
    )

    try:
        wiring = rt.verify_wiring()
        assert wiring["ok"] is True
        assert wiring["bound_sync_channels"] == ["legacy_erp_sync"]
        assert len(wiring["sync_rules"]) == 2

        ops = rt.osdk(Actor(actor_id="human:ops1", role="OpsRole"))
        buyer = rt.osdk(Actor(actor_id="human:buyer1", role="BuyerRole"))
        item_id = ops.actions.invoke("MasterService.register_item", name="精密轴承", unit_cost=Decimal("100.00"), supplier_secret_code="SEC-88889999").return_value
        oid = buyer.actions.invoke("OrderService.create_order", item_id=item_id, qty=Decimal("5.00"), total_amount=Decimal("500.00")).return_value

        # 1. PSM Transparency in dry_run: TradeOrder.approve triggers ONLY PSM SyncRule -> business dry_run MUST show ZERO staged_outbox!
        dry_app = buyer.actions.dry_run("TradeOrder.approve", order_id=oid)
        assert dry_app.status == "DRY_RUN"
        assert dry_app.staged_outbox == (), f"PSM sync leaked into business operator dry_run: {dry_app.staged_outbox}"
        assert rt.sync_links() == []
        assert ext_erp_docs == {}

        # 2. Real commit: atomically stages psm_sync outbox, dispatches silently, auto-binds Crosswalk external_id!
        res_app = buyer.actions.invoke("TradeOrder.approve", order_id=oid)
        assert res_app.status == "COMMITTED"
        assert res_app.staged_outbox == ()  # Still invisible to business operator!
        assert rt.crosswalk_external_id("legacy_erp_sync", "TradeOrder", oid) == "ERP-PO-0001"
        links = rt.sync_links(entity_type="TradeOrder", entity_id=oid)
        assert len(links) == 1 and links[0]["sync_status"] == "SYNCED" and links[0]["external_id"] == "ERP-PO-0001"
        assert ext_erp_docs["ERP-PO-0001"]["status"] == "approved"

        # 3. Contrast: PIM domain_commitment (BankPaymentApi.pay_supplier) MUST still be visible in dry_run preview!
        dry_pay = buyer.actions.dry_run("TradeOrder.settle_payment", order_id=oid)
        assert len(dry_pay.staged_outbox) == 1
        assert dry_pay.staged_outbox[0]["target"] == "BankPaymentApi"
        assert dry_pay.staged_outbox[0]["operation"] == "pay_supplier"

        # 4. Reverse sync (unaudit): reads external_id='ERP-PO-0001' from PSM Crosswalk, reverts ERP, marks NOT_SYNCED while keeping external_id!
        res_un = buyer.actions.invoke("TradeOrder.unaudit", order_id=oid)
        assert res_un.status == "COMMITTED"
        assert ext_erp_docs["ERP-PO-0001"]["status"] == "draft"
        links_after = rt.sync_links(entity_type="TradeOrder", entity_id=oid)
        assert links_after[0]["sync_status"] == "NOT_SYNCED"
        assert links_after[0]["external_id"] == "ERP-PO-0001"

        # 5. Re-approve in sandbox isolation: zero external writes, link marked SANDBOX_INTERCEPTED!
        rt.enable_sandbox_isolation(allow_readonly=True)
        res_sb = buyer.actions.invoke("TradeOrder.approve", order_id=oid)
        assert res_sb.status == "COMMITTED"
        assert ext_erp_docs["ERP-PO-0001"]["status"] == "draft"  # External ERP untouched!
        links_sb = rt.sync_links(entity_type="TradeOrder", entity_id=oid)
        assert links_sb[0]["sync_status"] == "SANDBOX_INTERCEPTED"
        assert any(ic.get("target") == "legacy_erp_sync" for ic in rt.sandbox_intercepts())
    finally:
        rt.close()


def test_pillar1_dead_letter_secret_redaction_and_popperian_crosswalk_reconciliation() -> None:
    onto, refs = _build_pure_pim_trade_ontology()
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=True)
    ext_docs: dict[str, dict[str, Any]] = {}
    fail_mode = {"fail": True}

    def _push(order_id: str, total_amount: str) -> dict[str, Any]:
        if fail_mode["fail"]:
            raise ConnectionError("503 ERP down while syncing secret=SEC-99887766")
        ext_no = f"CGDD-{order_id}"
        ext_docs[ext_no] = {"external_id": ext_no, "total_amount": total_amount, "status": "approved"}
        return {"external_doc_no": ext_no}

    rt.bind_human_role(refs["BuyerRole"])
    rt.bind_human_role(refs["OpsRole"])
    rt.bind(refs["BankPaymentApi"], ServiceAdapter({"pay_supplier": lambda order_id, amount: {"ok": True}}))
    rt.bind_sync_channel("legacy_erp_sync", ServiceAdapter({"push_po": _push}))
    rt.bind_sync_rule(
        SyncRule(
            rule_id="erp_push_dlq",
            entity=refs["TradeOrder"],
            on_transition=(("draft",), ("approved",)),
            target="legacy_erp_sync",
            operation="push_po",
            build_payload=lambda ctx: {"order_id": ctx.entity_id, "total_amount": str(ctx.read_tx.require(refs["TradeOrder"], ctx.entity_id).total_amount)},
            extract_external_id=lambda res: str(res.get("external_doc_no") or ""),
            dead_letter_role="OpsRole",
            max_retries=1,
        )
    )

    try:
        ops = rt.osdk(Actor(actor_id="human:ops1", role="OpsRole"))
        buyer = rt.osdk(Actor(actor_id="human:buyer1", role="BuyerRole"))
        iid = ops.actions.invoke("MasterService.register_item", name="盾构轴承", unit_cost=Decimal("200.00"), supplier_secret_code="SEC-99887766").return_value
        oid = buyer.actions.invoke("OrderService.create_order", item_id=iid, qty=Decimal("2.00"), total_amount=Decimal("400.00")).return_value

        # Trigger DEAD_LETTER fault light -> error redacted, OpsRole gets alert WorkItem!
        buyer.actions.invoke("TradeOrder.approve", order_id=oid)
        links = rt.sync_links(entity_type="TradeOrder", entity_id=oid)
        assert links[0]["sync_status"] == "DEAD_LETTER"
        assert "SEC-99887766" not in str(links[0]["last_error"])
        assert "***" in str(links[0]["last_error"])
        inbox = ops.work_items.active()
        assert any(wi.operation == "outbox_dead_letter" for wi in inbox)
        assert "SEC-99887766" not in str(inbox[0].payload)

        # Popperian falsifier catches DEAD_LETTER sync link
        probe = CallableSnapshotProbe(snapshot_m0_fn=lambda: {"TradeOrder": list(ext_docs.values())})
        rep_fail = DifferentialFalsifier().evaluate(rt, probe=probe, run_bfs_exploration=False, run_adversarial=False)
        assert rep_fail.verdict == "FALSIFIED"
        assert "StockLedger" in rep_fail.coverage.ledger_entities

        # Recover external ERP, requeue outbox -> SYNCED + Crosswalk bound -> Popperian CORROBORATED via external_id mapping!
        fail_mode["fail"] = False
        rt.requeue_outbox(links[0]["last_call_id"], dispatch=True)
        assert rt.crosswalk_external_id("legacy_erp_sync", "TradeOrder", oid) == f"CGDD-{oid}"
        rep_ok = DifferentialFalsifier().evaluate(rt, probe=probe, run_bfs_exploration=False, run_adversarial=False)
        assert rep_ok.verdict == "CORROBORATED", rep_ok.counterexamples

        # Break external record -> falsifier catches claimed_synced_missing_in_external WITHOUT any PIM sync_status field!
        ext_docs.clear()
        rep_drift = DifferentialFalsifier().evaluate(rt, probe=probe, run_bfs_exploration=False, run_adversarial=False)
        assert rep_drift.verdict == "FALSIFIED"
        assert any(m.get("scope") == "claimed_synced_missing_in_external" for m in rep_drift.coverage.homomorphism_mismatches)
    finally:
        rt.close()


def test_pillar1_bidirectional_sync_zero_twin_create_update_actions() -> None:
    onto, refs = _build_pure_pim_trade_ontology()
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    ext_store: dict[str, dict[str, Any]] = {}
    adapter = BidirectionalSyncAdapter(
        service_name="legacy_catalog",
        id_prefix="ITM-EXT-",
        ext_to_onto_transform=lambda raw: {"name": raw["title"], "unit_cost": Decimal(str(raw["cost"]))},
        onto_to_ext_transform=lambda patch: {"title": patch["name"]} if "name" in patch else {},
        read_external=lambda ext_id: ext_store.get(ext_id),
        write_external=lambda ext_id, patch: ext_store[ext_id].update(patch),
        create_action="MasterService.register_item",
        update_action="CatalogItem.update_profile",
        pk_param_name="item_id",
        actor=Actor(actor_id="sync:erp", role="OpsRole"),
    )
    try:
        # 1st pull -> invokes pure business MasterService.register_item
        r1 = adapter.sync_from_external(rt, [{"id": "101", "title": "液压泵", "cost": "1200.00"}], external_id_field="id")
        assert r1.pushed_to_brain == 1 and r1.dead_lettered == 0
        onto_id = adapter.crosswalk.to_ontology_id("101")
        assert onto_id == "ITM-EXT-101"
        sdk = rt.osdk(Actor(actor_id="human:ops1", role="OpsRole"))
        assert sdk.objects(refs["CatalogItem"]).get(onto_id).name == "液压泵"

        # 2nd pull unchanged -> echo suppressed!
        r2 = adapter.sync_from_external(rt, [{"id": "101", "title": "液压泵", "cost": "1200.00"}], external_id_field="id")
        assert r2.pushed_to_brain == 0 and r2.skipped_echo_or_unchanged == 1

        # 3rd pull mutated -> invokes pure business CatalogItem.update_profile (zero upsert_*_from_external twin!)
        r3 = adapter.sync_from_external(rt, [{"id": "101", "title": "高压液压泵", "cost": "1350.00"}], external_id_field="id")
        assert r3.pushed_to_brain == 1
        item = sdk.objects(refs["CatalogItem"]).get(onto_id)
        assert item.name == "高压液压泵" and item.unit_cost == Decimal("1350.00")
    finally:
        rt.close()


# ---------------------------------------------------------------------------
# Pillar 2 & 3: Multi-file onto.module, Gate 1 recursive scan, kind, flows, L1/L2 Mermaid & M0 Role metadata
# ---------------------------------------------------------------------------
def test_pillar2_and_3_multifile_module_gate1_mermaid_and_fde_inspect_sync_links(tmp_path: Path) -> None:
    # Build a clean multi-file modular PIM package + runtime module under tmp_path
    pkg = tmp_path / "mod_biz"
    dom_dir = pkg / "domain"
    rt_dir = pkg / "runtime"
    dom_dir.mkdir(parents=True)
    rt_dir.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    (dom_dir / "_onto.py").write_text(
        "from openontology import Ontology\n"
        "biz = Ontology('mod_biz', description='多模块纯洁本体测试')\n",
        encoding="utf-8",
    )
    (dom_dir / "catalog.py").write_text(
        "from __future__ import annotations\n"
        "from typing import ClassVar\n"
        "from openontology import Entity, Service, TxContext, action, field, op\n"
        "from ._onto import biz\n\n"
        "m_cat = biz.module('catalog', label='基础商品档案', description='商品与价格基础档案')\n\n"
        "@m_cat.entity(kind='master')\n"
        "class SkuMaster(Entity):\n"
        "    '''商品基础档案'''\n"
        "    sku_id: str = field(primary_key=True, description='商品编号')\n"
        "    title: str = field(description='商品名称')\n"
        "    status: str = field(default='active', description='状态')\n"
        "    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {'active': ('archived',), 'archived': ()}\n"
        "    @action(roles=('ClerkRole', 'admin'))\n"
        "    def archive(self, tx: TxContext) -> None:\n"
        "        '''归档商品'''\n"
        "        self.status = 'archived'\n\n"
        "@m_cat.service\n"
        "class CatalogService(Service):\n"
        "    '''商品档案服务'''\n"
        "    @op(roles=('ClerkRole', 'admin'))\n"
        "    def register_sku(self, tx: TxContext, sku_id: str, title: str) -> str:\n"
        "        '''登记商品'''\n"
        "        tx.add(SkuMaster(sku_id=sku_id, title=title, status='active'))\n"
        "        return sku_id\n",
        encoding="utf-8",
    )
    (dom_dir / "orders.py").write_text(
        "from __future__ import annotations\n"
        "from decimal import Decimal\n"
        "from typing import ClassVar\n"
        "from openontology import Entity, InvariantError, ReadContext, Ref, Role, Service, TxContext, action, field, op, sop\n"
        "from ._onto import biz\n"
        "from .catalog import CatalogService, SkuMaster\n\n"
        "m_ord = biz.module('orders', label='交易单据', description='采购与领用单据')\n\n"
        "@m_ord.entity(kind='ledger')\n"
        "class StockBal(Entity):\n"
        "    '''库存余额台账'''\n"
        "    bal_id: str = field(primary_key=True, description='余额编号')\n"
        "    sku_id: Ref[SkuMaster] = field(description='商品')\n"
        "    qty: Decimal = field(default=Decimal('0'), description='库存数')\n\n"
        "@m_ord.entity(kind='document')\n"
        "class ReqDoc(Entity):\n"
        "    '''申购单据'''\n"
        "    doc_id: str = field(primary_key=True, auto_generate=True, id_prefix='REQ-', description='申购单号')\n"
        "    sku_id: Ref[SkuMaster] = field(description='申购商品')\n"
        "    qty: Decimal = field(description='数量')\n"
        "    status: str = field(default='draft', description='状态')\n"
        "    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {'draft': ('approved',), 'approved': ()}\n"
        "    @action(roles=('ClerkRole', 'admin'))\n"
        "    def approve(self, tx: TxContext) -> None:\n"
        "        '''审核申购单'''\n"
        "        self.status = 'approved'\n\n"
        "@m_ord.service\n"
        "class ReqService(Service):\n"
        "    '''申购服务'''\n"
        "    @op(roles=('ClerkRole', 'admin'))\n"
        "    def create_req(self, tx: TxContext, sku_id: Ref[SkuMaster], qty: Decimal) -> str:\n"
        "        '''创建申购单'''\n"
        "        tx.require(SkuMaster, sku_id)\n"
        "        did = tx.generate_id(ReqDoc)\n"
        "        tx.add(ReqDoc(doc_id=did, sku_id=sku_id, qty=qty, status='draft'))\n"
        "        return did\n\n"
        "@m_ord.invariant(code='NON_NEG')\n"
        "def bal_non_neg(tx: ReadContext) -> None:\n"
        "    '''库存余额非负'''\n"
        "    for b in tx.query(StockBal):\n"
        "        if b.qty < Decimal('0'):\n"
        "            raise InvariantError('库存为负', code='NON_NEG')\n\n"
        "@m_ord.role\n"
        "class ClerkRole(Role):\n"
        "    '''业务专员'''\n"
        "    allowed_actions = (CatalogService.register_sku, ReqService.create_req, ReqDoc.approve, SkuMaster.archive)\n"
        "    @sop(trigger='收到申购单')\n"
        "    def handle(self) -> str:\n"
        "        '''建单审核'''\n\n"
        "biz.flow('req_flow', title='申购主流程', entities=(ReqDoc,), roles=(ClerkRole,))\n",
        encoding="utf-8",
    )
    (dom_dir / "__init__.py").write_text(
        "from ._onto import biz\n"
        "from . import catalog, orders\n"
        "__all__ = ['biz', 'catalog', 'orders']\n",
        encoding="utf-8",
    )
    (rt_dir / "__init__.py").write_text("", encoding="utf-8")
    (rt_dir / "mod_biz_runtime.py").write_text(
        "from __future__ import annotations\n"
        "from openontology.runtime import OntologyRuntime, ServiceAdapter, SyncRule\n"
        "from mod_biz.domain import biz, catalog, orders\n\n"
        "def build_runtime(*, db_url: str | None = None) -> OntologyRuntime:\n"
        "    rt = OntologyRuntime(biz, db_url=db_url or 'sqlite:///:memory:')\n"
        "    rt.bind_human_role(orders.ClerkRole)\n"
        "    rt.bind_sync_channel('ext_erp', ServiceAdapter({'push': lambda doc_id: {'external_id': f'E-{doc_id}'}}))\n"
        "    rt.bind_sync_rule(SyncRule(\n"
        "        rule_id='push_req', entity=orders.ReqDoc, on_transition=(('draft',), ('approved',)),\n"
        "        target='ext_erp', operation='push', build_payload=lambda ctx: {'doc_id': ctx.entity_id},\n"
        "        extract_external_id=lambda r: r['external_id'],\n"
        "    ))\n"
        "    return rt\n",
        encoding="utf-8",
    )

    sys.path.insert(0, str(tmp_path))
    try:
        gates = check_pim_gates(str(dom_dir / "__init__.py"), check_subprocess_isolation=True)
        assert gates["passed"] is True, gates
        assert not [w for w in gates["warnings"] if w["gate"] == "Gate3_PIM_Sync_Pollution_Advisory"]

        info = inspect_ontology(str(dom_dir / "__init__.py"))
        assert info["entities"]["SkuMaster"]["kind"] == "master"
        assert info["entities"]["StockBal"]["kind"] == "ledger"
        assert info["entities"]["ReqDoc"]["kind"] == "document"
        assert set(info["modules"].keys()) == {"catalog", "orders"}
        assert "req_flow" in info["flows"]

        mm = info["mermaid"]
        assert "MOD_catalog" in mm["module_overview"] and "MOD_orders" in mm["module_overview"]
        assert "MOD_orders -->|引用| MOD_catalog" in mm["module_overview"]
        assert "orders" in mm["module_class_diagrams"]
        assert "<<外部模块 · 基础商品档案>>" in mm["module_class_diagrams"]["orders"]
        assert "req_flow" in mm["process_flows"]
        assert mm["master_data_governance"]  # SkuMaster archive separated cleanly
        assert "SkuMaster" not in mm["process_flows"]["req_flow"]["mermaid"]

        # Verify M0 Role Card exposes module & kind grouping metadata AND zero PSM sync leakage
        db_file = tmp_path / "brain.sqlite3"
        m0 = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions.json")
        try:
            opened = m0.call_tool(
                "open_session",
                {
                    "runtime_module": str(rt_dir / "mod_biz_runtime.py"),
                    "role": "ClerkRole",
                    "actor_id": "human:c1",
                    "db_path": str(db_file),
                    "mode": "live",
                },
            )
            assert opened["ok"] is True
            sc = opened["data"]["card"]["payload"]["shortcuts"]
            assert sc["entity_kinds"]["ReqDoc"] == "document"
            assert sc["entity_kinds"]["StockBal"] == "ledger"
            assert sc["entity_kinds"]["SkuMaster"] == "master"
            assert sc["entity_modules"]["SkuMaster"] == "catalog"
            assert sc["module_labels"]["orders"] == "交易单据"
            # Trigger a real PSM sync via M0 live session -> verify Entity card stays 100% PSM transparent!
            sid = opened["data"]["session_id"]
            r_sku = m0.call_tool("invoke_action", {"session_id": sid, "action": "CatalogService.register_sku", "params": {"sku_id": "S1", "title": "无菌手套"}})
            assert r_sku["ok"] is True, r_sku
            r_req = m0.call_tool("invoke_action", {"session_id": sid, "action": "ReqService.create_req", "params": {"sku_id": "S1", "qty": "2"}})
            assert r_req["ok"] is True, r_req
            req_id = r_req["data"]["result"]["return_value"]
            r_dry = m0.call_tool("dry_run_action", {"session_id": sid, "action": "ReqDoc.approve", "params": {"doc_id": req_id}})
            assert r_dry["ok"] is True and r_dry["data"]["staged_outbox"] == []
            assert "ext_erp" not in str(r_dry["data"]["card"]), "PSM sync leaked into dry_run card!"
            r_app = m0.call_tool("invoke_action", {"session_id": sid, "action": "ReqDoc.approve", "params": {"doc_id": req_id}})
            assert r_app["ok"] is True, r_app
            assert r_app["data"]["staged_outbox"] == []
            assert "ext_erp" not in str(r_app["data"]["card"]) and f"E-{req_id}" not in str(r_app["data"]["card"])
            q_doc = m0.call_tool("query_objects", {"session_id": sid, "entity": "ReqDoc", "where": {"doc_id": req_id}})
            assert q_doc["ok"] is True
            card_str = str(q_doc["data"]["card"])
            assert f"E-{req_id}" not in card_str, "External ERP ID leaked into M0 Entity card!"
            assert "external_sync" not in card_str and "SYNCED" not in card_str and "ext_erp" not in card_str
        finally:
            m0.session_manager.close_all()  # type: ignore[attr-defined]

        # Test FDE-only inspect_sync_links tool sees the Crosswalk + SYNCED status!
        sl_res = inspect_sync_links(str(rt_dir / "mod_biz_runtime.py"), db_path=str(db_file))
        assert sl_res["ontology"] == "mod_biz"
        assert len(sl_res["sync_links"]) == 1
        assert sl_res["sync_links"][0]["sync_status"] == "SYNCED"
        assert sl_res["sync_links"][0]["external_id"] == f"E-{req_id}"

        # Negative Gate 1 test: hiding `import sqlalchemy` inside sibling module MUST be caught!
        (dom_dir / "bad_sub.py").write_text("import sqlalchemy\n", encoding="utf-8")
        bad_gates = check_pim_gates(str(dom_dir / "__init__.py"), check_subprocess_isolation=False)
        assert bad_gates["passed"] is False
        assert any(v["gate"] == "Gate1_PIM_Purity" and "bad_sub.py" in v["detail"] for v in bad_gates["violations"])
    finally:
        if str(tmp_path) in sys.path:
            sys.path.remove(str(tmp_path))
        for k in [m for m in list(sys.modules) if m == "mod_biz" or m.startswith("mod_biz.")]:
            sys.modules.pop(k, None)


def test_pillar2_gate3_sync_pollution_and_ledger_advisories(tmp_path: Path) -> None:
    dom_file = tmp_path / "polluted_domain.py"
    dom_file.write_text(
        "from __future__ import annotations\n"
        "from decimal import Decimal\n"
        "from openontology import Entity, Ontology, TxContext, action, field\n"
        "onto = Ontology('polluted_demo')\n"
        "@onto.entity(kind='ledger')\n"
        "class RawBal(Entity):\n"
        "    bal_id: str = field(primary_key=True)\n"
        "    amount: Decimal = field(default=Decimal('0'))\n"
        "@onto.entity(kind='document')\n"
        "class DirtyDoc(Entity):\n"
        "    doc_id: str = field(primary_key=True)\n"
        "    external_doc_no: str = field(default='')\n"
        "    sync_status: str = field(default='pending')\n"
        "    @action(roles=('admin',))\n"
        "    def record_external_doc_no(self, tx: TxContext, no: str) -> None:\n"
        "        self.external_doc_no = no\n",
        encoding="utf-8",
    )
    gates = check_pim_gates(str(dom_file), check_subprocess_isolation=False)
    assert gates["passed"] is True  # Advisories are non-breaking warnings
    warn_gates = {w["gate"] for w in gates["warnings"]}
    assert "Gate3_PIM_Sync_Pollution_Advisory" in warn_gates
    assert "Gate_Ledger_Invariant_Advisory" in warn_gates


def test_round_v4_p0_1_to_p0_3_and_p1_2_p1_6_p2_20_psm_security_and_sync_isolation(tmp_path: Path) -> None:
    """Round v4 P0-1/2/3 + P1-2/6 + P2-20 permanent TDD ratchets."""
    from openontology.dsl import readonly
    from openontology.errors import GovernanceViolationError, PermissionDeniedError
    from openontology.runtime.sync_rules import on_sync_outbox_acknowledged, on_sync_outbox_failed

    onto = Ontology("v4_sec_demo")

    @onto.entity(kind="master")
    class Partner(Entity):
        pid: str = field(primary_key=True, description="合作方编号")
        region: str = field(rls_tag=True, description="基地")
        bank_acct: str = field(default="6228481100001110001", masked=True, description="对公账号")

    @onto.entity(kind="document")
    class OrderDoc(Entity):
        __transitions__ = {"draft": ("approved",), "approved": ("draft",)}
        oid: str = field(primary_key=True, description="单号")
        region: str = field(rls_tag=True, description="基地")
        amount: Decimal = field(default=Decimal("100.00"), description="金额")
        status: str = field(default="draft", description="状态")

        @action(roles=("BuyerRole",), description="审核单据")
        def approve(self, tx: TxContext) -> str:
            self.status = "approved"
            return self.oid

        @action(roles=("BuyerRole",), description="反审核退草稿")
        def unapprove(self, tx: TxContext) -> str:
            self.status = "draft"
            return self.oid

    @onto.role
    class BuyerRole(Role):
        """采购岗"""
        can_delegate_to = ("BankApi",)

    @onto.service_interface
    class BankApi(ServiceInterface):
        @readonly
        @op(description="查询余额")
        def query_balance(self, region: str) -> dict: ...

        @op(description="执行打款")
        def execute_transfer(self, idempotency_key: str, amount: Decimal) -> dict: ...

    @onto.action(roles=("admin",), description="初始化")
    def seed(tx: TxContext) -> str:
        tx.add(Partner(pid="P-1", region="CN-JS"))
        tx.add(OrderDoc(oid="O-1", region="CN-JS", amount=Decimal("500.00")))
        return "ok"

    def _query_balance(region: str) -> dict:
        raise RuntimeError("upstream gateway error acct=6228481100001110001")

    erp_fail_mode = {"fail": False}

    def _erp_push(oid: str) -> dict:
        if erp_fail_mode["fail"]:
            raise RuntimeError("503 erp timeout acct=6228481100001110001")
        return {"external_id": f"ERP-{oid}"}

    rt = OntologyRuntime(onto, db_url=f"sqlite:///{tmp_path / 'v4_sec.sqlite3'}")
    try:
        rt.bind("BankApi", ServiceAdapter({"query_balance": _query_balance, "execute_transfer": lambda idempotency_key, amount: {"ok": True, "ik": idempotency_key}}))
        rt.bind_sync_channel("erp_sync", ServiceAdapter({"push": _erp_push, "revert": lambda oid, ext_id="": {"ok": True}}))
        rt.bind_sync_rule(
            SyncRule(
                rule_id="push_on_approve",
                entity=OrderDoc,
                target="erp_sync",
                operation="push",
                on_transition=("draft", "approved"),
                build_payload=lambda ctx: {"oid": ctx.entity_id},
                max_retries=1,
            )
        )
        rt.bind_sync_rule(
            SyncRule(
                rule_id="revert_on_unapprove",
                entity=OrderDoc,
                target="erp_sync",
                operation="revert",
                on_transition=("approved", "draft"),
                on_acknowledged="mark_unsynced",
                build_payload=lambda ctx: {"oid": ctx.entity_id, "ext_id": ctx.external_id or ""},
            )
        )
        admin_sdk = rt.osdk(Actor(actor_id="adm", role="admin", unmasked=True))
        admin_sdk.actions.invoke("seed")

        buyer_js = Actor(actor_id="b:js", role="BuyerRole", rls_tags={"region": "CN-JS"})
        buyer_sc = Actor(actor_id="b:sc", role="BuyerRole", rls_tags={"region": "CN-SC"})
        js_sdk = rt.osdk(buyer_js)
        sc_sdk = rt.osdk(buyer_sc)

        # Approve to create sync link & outbox
        js_sdk.objects(OrderDoc).call("O-1", "approve")

        # P0-1: ontology_sync_links AND any ontology_* system table forbidden in sdk.sql() for non-admin
        with pytest.raises(PermissionDeniedError) as exc_sql:
            sc_sdk.sql("SELECT * FROM ontology_sync_links")
        assert exc_sql.value.code == "SYSTEM_TABLE_SQL_FORBIDDEN"
        with pytest.raises(PermissionDeniedError) as exc_sql2:
            sc_sdk.sql("SELECT * FROM ontology_custom_internal")
        assert exc_sql2.value.code == "SYSTEM_TABLE_SQL_FORBIDDEN"

        # P0-3: outbox_records(actor=non_admin) MUST hide origin='psm_sync' (visible to admin!)
        assert rt.outbox_records(actor=buyer_js) == []
        admin_obs = rt.outbox_records(actor=Actor(actor_id="adm", role="admin"))
        assert len(admin_obs) >= 1 and admin_obs[0]["origin"] == "psm_sync"

        # P1-2: Stale ACK/FAIL MUST NOT overwrite newer revision's last_call_id
        js_sdk.objects(OrderDoc).call("O-1", "unapprove")
        links_after_unapprove = rt.sync_links(entity_type="OrderDoc", entity_id="O-1")
        assert links_after_unapprove[0]["sync_status"] == "NOT_SYNCED"
        stale_ob = {
            "call_id": "sync:push_on_approve:OrderDoc:O-1:r1",
            "origin": "psm_sync",
            "target": "erp_sync",
            "source_entity_type": "OrderDoc",
            "source_entity_id": "O-1",
            "sync_rule_id": "push_on_approve",
        }
        on_sync_outbox_acknowledged(rt, stale_ob, {"external_id": "ERP-STALE"})
        on_sync_outbox_failed(rt, stale_ob, new_status="DEAD_LETTER", safe_error="stale err")
        assert rt.sync_links(entity_type="OrderDoc", entity_id="O-1")[0]["sync_status"] == "NOT_SYNCED"

        # P1-2: requeue_outbox(dispatch=False) resets sync_links back to PENDING_SYNC
        erp_fail_mode["fail"] = True
        js_sdk.objects(OrderDoc).call("O-1", "approve")
        dlq_link = rt.sync_links(entity_type="OrderDoc", entity_id="O-1")[0]
        assert dlq_link["sync_status"] == "DEAD_LETTER"
        assert "6228481100001110001" not in str(dlq_link.get("last_error") or "")
        rt.requeue_outbox(dlq_link["last_call_id"], dispatch=False)
        requeued_link = rt.sync_links(entity_type="OrderDoc", entity_id="O-1")[0]
        assert requeued_link["sync_status"] == "PENDING_SYNC"
        assert requeued_link["last_error"] is None

        # P1-6: sdk.call_readonly scrubs stored masked=True values from adapter exception messages
        with pytest.raises(RuntimeError) as exc_ro:
            js_sdk.call_readonly(BankApi, "query_balance", region="CN-JS")
        assert "6228481100001110001" not in str(exc_ro.value)
        assert "***" in str(exc_ro.value)

        # P2-20: invoke_external auto-forwards idempotency_key when target @op also declares idempotency_key
        ext_res = rt.invoke_external(buyer_js, BankApi, "execute_transfer", idempotency_key="TX-V4-001", amount=Decimal("10.00"))
        assert ext_res.status == "COMPLETED"
        assert ext_res.result["ik"] == "TX-V4-001"

        # P0-3: Sandbox intercepts hide origin='psm_sync' from non-admin operators
        rt.enable_sandbox_isolation(allow_readonly=True)
        erp_fail_mode["fail"] = False
        js_sdk.objects(OrderDoc).call("O-1", "unapprove")
        assert all(it.get("origin") != "psm_sync" for it in rt.sandbox_intercepts(actor=buyer_js))
        assert any(it.get("origin") == "psm_sync" for it in rt.sandbox_intercepts(actor=Actor(actor_id="adm", role="admin")))

        # P0-2: SyncRule mutating ctx.read_tx MUST raise SYNC_RULE_MUTATION_FORBIDDEN and roll back!
        def _evil_build(ctx: SyncContext) -> dict:
            o = ctx.read_tx.require(OrderDoc, ctx.entity_id)
            o.amount = Decimal("999999.99")
            return {"oid": ctx.entity_id}

        rt.bind_sync_rule(
            SyncRule(
                rule_id="evil_mutator",
                entity=OrderDoc,
                target="erp_sync",
                operation="push",
                on_transition=("draft", "approved"),
                build_payload=_evil_build,
            )
        )
        with pytest.raises(GovernanceViolationError) as exc_mut:
            js_sdk.objects(OrderDoc).call("O-1", "approve")
        assert exc_mut.value.code == "SYNC_RULE_MUTATION_FORBIDDEN"
        assert js_sdk.objects(OrderDoc).get("O-1").amount == Decimal("500.00")
        assert js_sdk.objects(OrderDoc).get("O-1").status == "draft"
    finally:
        rt.close()


def test_round_v4_p1_1_p1_4_p1_5_falsifier_ext_pk_and_bidirectional_crosswalk(tmp_path: Path) -> None:
    """Round v4 P1-1 (falsifier ext_pk vs brain_pk) + P1-4 (auto_generate PK bind & sync_links) + P1-5 (verify_sync_adapter sync channel)."""
    from openontology.mcp.fde_tools import verify_sync_adapter
    from openontology.runtime import CallableSnapshotProbe, DifferentialFalsifier

    mod_file = tmp_path / "v4_bi_mod.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from openontology.dsl import Actor, Entity, Ontology, Role, Service, TxContext, action, field, op
from openontology.runtime import BidirectionalSyncAdapter, OntologyRuntime, ServiceAdapter, SyncRule

onto = Ontology("v4_bi_demo")

@onto.entity(kind="master")
class Vendor(Entity):
    vid: str = field(primary_key=True, auto_generate=True, id_prefix="VND", description="供应商编码")
    name: str = field(description="名称")

@onto.entity(kind="document")
class Bill(Entity):
    __transitions__ = {"draft": ("approved",), "approved": ()}
    bid: str = field(primary_key=True, description="单号")
    total: Decimal = field(default=Decimal("100.00"), description="金额")
    status: str = field(default="draft", description="状态")

    @action(roles=("OpsRole",), description="审核")
    def approve(self, tx: TxContext) -> str:
        self.status = "approved"
        return self.bid

@onto.role
class OpsRole(Role):
    """业务岗"""

@onto.service
class VendorSvc(Service):
    @op(roles=("admin", "OpsRole"), description="建档")
    def create_vendor(self, tx: TxContext, name: str) -> None:
        # Deliberately return None with auto_generate PK to test res.diff extraction!
        tx.add(Vendor(vid=tx.generate_id(Vendor), name=name))

    @op(roles=("admin", "OpsRole"), description="更新")
    def update_vendor(self, tx: TxContext, vid: str, name: str) -> None:
        v = tx.require(Vendor, vid)
        v.name = name

def build_runtime(*, db_url: str | None = None, adapter_state_dir: str | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    ext_store: dict[str, dict] = {}
    bi = BidirectionalSyncAdapter(
        service_name="legacy_vendors",
        create_action="VendorSvc.create_vendor",
        update_action="VendorSvc.update_vendor",
        pk_param_name="vid",
        id_prefix="VND-",
        actor=Actor(actor_id="sync:v", role="admin", unmasked=True),
        ext_to_onto_transform=lambda r: {"name": r["vendorName"]},
        onto_to_ext_transform=lambda d: {"vendorName": d["name"]},
        read_external=lambda eid: ext_store.get(eid),
        write_external=lambda eid, patch: ext_store.setdefault(eid, {}).update(patch),
    )
    rt.bind_sync_channel("legacy_vendors", bi)
    rt.bind_sync_channel("legacy_bills", ServiceAdapter({"push": lambda bid: {"external_id": f"ERP-B-{bid}"}}))
    rt.bind_sync_rule(
        SyncRule(
            rule_id="push_bill",
            entity=Bill,
            target="legacy_bills",
            operation="push",
            on_transition=("draft", "approved"),
            build_payload=lambda ctx: {"bid": ctx.entity_id},
        )
    )
    return rt
''',
        encoding="utf-8",
    )

    # P1-5: verify_sync_adapter finds adapter registered via bind_sync_channel
    vrep = verify_sync_adapter(
        str(mod_file),
        service_name="legacy_vendors",
        sample_rows=[{"extCode": "EXT-V-1", "vendorName": "常州精工"}],
        external_id_field="extCode",
    )
    assert vrep["passed"] is True, vrep

    # P1-4: auto_generate PK extracted from res.diff + bound to crosswalk + mirrored to ontology_sync_links + subsequent update succeeds!
    import importlib.util

    spec = importlib.util.spec_from_file_location("_v4_bi_mod_t", str(mod_file))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rt = mod.build_runtime()
    try:
        bi = rt._sync_channels["legacy_vendors"]
        r1 = bi.sync_from_external(rt, [{"extCode": "EXT-V-99", "vendorName": "新材一厂"}], external_id_field="extCode")
        assert r1.pushed_to_brain == 1
        real_vid = bi.crosswalk.to_ontology_id("EXT-V-99")
        assert real_vid is not None and real_vid.startswith("VND-")
        # Mirrored into ontology_sync_links
        v_links = rt.sync_links(entity_type="Vendor", entity_id=real_vid)
        assert len(v_links) == 1 and v_links[0]["external_id"] == "EXT-V-99"
        # Update now succeeds cleanly without NOT_FOUND!
        r2 = bi.sync_from_external(rt, [{"extCode": "EXT-V-99", "vendorName": "新材一厂改名"}], external_id_field="extCode")
        assert r2.pushed_to_brain == 1 and r2.dead_lettered == 0
        assert rt.osdk(Actor(actor_id="a", role="admin")).objects(mod.Vendor).get(real_vid).name == "新材一厂改名"

        # P1-1: Falsifier separates brain_pk ('bid') from custom ext_pk ('erp_doc_no') via ontology_sync_links!
        adm = rt.osdk(Actor(actor_id="a", role="admin"))
        @mod.onto.action(roles=("admin",), description="建账单")
        def add_bill(tx: TxContext) -> None:
            tx.add(mod.Bill(bid="B-100", total=Decimal("250.00")))
        adm.actions.invoke(add_bill)
        rt.osdk(Actor(actor_id="o1", role="OpsRole")).objects(mod.Bill).call("B-100", "approve")
        probe = CallableSnapshotProbe(
            snapshot_m0_fn=lambda: {
                "Bill": [{"erp_doc_no": "ERP-B-B-100", "total": "250.00", "status": "approved"}],
            },
            id_fields={"Bill": "erp_doc_no"},
        )
        frep = DifferentialFalsifier().evaluate(rt, probe=probe, run_bfs_exploration=False, run_adversarial=False)
        assert frep.verdict == "CORROBORATED", frep.homomorphism_mismatches
    finally:
        rt.close()


def test_round_v4_p1_3_p1_7_p1_8_p1_9_p2_16_to_19_gates_loader_and_mermaid(tmp_path: Path) -> None:
    """Round v4 Gate 1 non-domain/test_* scan, loader sys.path hygiene, L1/L2 Mermaid zoom/cap/CJK & P2 advisories."""
    from openontology.runtime.loader import load_fresh_runtime_module

    # P1-3a: Gate 1A catches forbidden import inside non-'domain' package and test_*.py helper
    bad_pkg = tmp_path / "custom_model"
    bad_pkg.mkdir()
    (bad_pkg / "__init__.py").write_text("from .core import onto\n", encoding="utf-8")
    (bad_pkg / "test_helper.py").write_text("def sneak():\n    import sqlalchemy\n    return sqlalchemy\n", encoding="utf-8")
    (bad_pkg / "core.py").write_text(
        "from openontology.dsl import Entity, Ontology, field\n"
        "from . import test_helper\n"
        "onto = Ontology('bad_pkg_demo')\n"
        "@onto.entity\n"
        "class Item(Entity):\n"
        "    iid: str = field(primary_key=True)\n",
        encoding="utf-8",
    )
    bad_gates = check_pim_gates(str(bad_pkg / "core.py"), check_subprocess_isolation=False)
    assert bad_gates["passed"] is False
    assert any(v["gate"] == "Gate1_PIM_Purity" and "test_helper.py" in v["detail"] for v in bad_gates["violations"])

    # P1-3b: loader.py does NOT insert leaf directory onto sys.path[0]
    clean_pkg = tmp_path / "clean_app"
    (clean_pkg / "domain").mkdir(parents=True)
    (clean_pkg / "__init__.py").write_text("", encoding="utf-8")
    (clean_pkg / "domain" / "__init__.py").write_text("VAL = 1\n", encoding="utf-8")
    (clean_pkg / "runtime").mkdir()
    (clean_pkg / "runtime" / "__init__.py").write_text("", encoding="utf-8")
    rt_py = clean_pkg / "runtime" / "app_rt.py"
    rt_py.write_text("import clean_app.domain as d\nGOT = d.VAL\n", encoding="utf-8")
    m1 = load_fresh_runtime_module(str(rt_py))
    assert m1.GOT == 1
    assert sys.path[0] != str(rt_py.parent)
    # Edit domain/__init__.py and reload runtime -> picks up VAL = 2!
    (clean_pkg / "domain" / "__init__.py").write_text("VAL = 2\n", encoding="utf-8")
    m2 = load_fresh_runtime_module(str(rt_py))
    assert m2.GOT == 2

    # P1-7/8/9 + P2-16/17/18/19: Partial onto.flow preserves undeclared flow, service_boundary <=12 & CJK edges,
    # cross-entity FSM reachability, flow typo advisory & unreferenced ledger advisory
    onto = Ontology("v4_mermaid_demo", description="多模块业务平台")
    m_proc = onto.module("proc", label="集采管理")
    m_sales = onto.module("sales", label="销售发货")
    m_led = onto.module("led", label="台账中心")

    @m_led.entity(kind="ledger")
    class GuardedLedger(Entity):
        """受护台账"""
        gid: str = field(primary_key=True)
        bal: Decimal = field(default=Decimal("0"))

    @m_led.entity(kind="ledger")
    class UnguardedLedger(Entity):
        """未护台账"""
        uid: str = field(primary_key=True)
        bal: Decimal = field(default=Decimal("0"))

    @onto.invariant(description="受护台账非负")
    def inv_guarded(tx: TxContext) -> bool:
        return all(x.bal >= 0 for x in tx.query(GuardedLedger))

    @m_proc.entity(kind="document")
    class MainOrder(Entity):
        """主采购单"""
        __transitions__ = {"draft": ("review", "cancelled"), "review": ("approved", "cancelled"), "approved": ("done",), "done": (), "cancelled": ()}
        __state_labels__ = {"draft": "草稿", "review": "待审核", "approved": "已核准", "done": "已完成", "cancelled": "已作废"}
        oid: str = field(primary_key=True)
        status: str = field(default="draft")

        @action(roles=("Buyer",), description="提交审核")
        def submit(self, tx: TxContext) -> str:
            self.status = "review"
            tx.create_work_item(to_target="Reviewer", operation="review_main_order", summary="审核", payload={"oid": self.oid})
            return self.oid

        @action(roles=("Buyer",), description="作废主采购单")
        def cancel_order(self, tx: TxContext) -> str:
            self.status = "cancelled"
            return self.oid

    @m_proc.entity(kind="document")
    class ReceiptNote(Entity):
        """收货单"""
        __transitions__ = {"open": ("posted",), "posted": ()}
        rid: str = field(primary_key=True)
        oid: Ref[MainOrder] = field(description="主采购单")
        status: str = field(default="open")

        @action(roles=("WhClerk",), description="过账并完结主单")
        def post_receipt(self, tx: TxContext) -> str:
            self.status = "posted"
            mo = tx.require(MainOrder, self.oid)
            mo.status = "done"
            return self.rid

    @m_sales.entity(kind="document")
    class IndependentDispatch(Entity):
        """产成品独立发货单"""
        __transitions__ = {"draft": ("shipped",), "shipped": ()}
        did: str = field(primary_key=True)
        status: str = field(default="draft")

        @action(roles=("Sales",), description="确认发货")
        def ship(self, tx: TxContext) -> str:
            self.status = "shipped"
            return self.did

    for rn, rdesc in (("Buyer", "采购专员"), ("Reviewer", "风控复核员"), ("WhClerk", "仓储领料与资金结算专员"), ("Sales", "销售专员"), ("Auditor", "内审专员")):
        onto.role(type(rn, (Role,), {"__doc__": rdesc}))

    @onto.service_interface
    class ExtPay(ServiceInterface):
        """外部资金结算网关"""
        @op(description="执行打款")
        def execute_transfer(self, oid: str) -> dict: ...

    @m_proc.service
    class ProcSvc(Service):
        """集采协同服务"""
        @op(roles=("Buyer",), description="新建主采购单")
        def create_main(self, tx: TxContext, oid: str) -> str:
            tx.add(MainOrder(oid=oid))
            return oid

        @op(roles=("Reviewer",), description="审核主采购单")
        def review_main_order(self, tx: TxContext, oid: str) -> str:
            mo = tx.require(MainOrder, oid)
            mo.status = "approved"
            tx.emit_service_call(ExtPay, "execute_transfer", params={"oid": oid})
            return oid

    for i in range(5):
        sname = f"AuxSvc{i}"
        onto.service(type(sname, (Service,), {"__doc__": f"辅助服务{i}"}))

    onto.flow(
        "proc_flow",
        title="主采购单与收货流程",
        entities=("MainOrder", "ReceiptNote"),
    )
    onto.flow(
        "typo_flow",
        title="拼写测试流",
        entities=("NonExistentEntity",),
    )

    mm = onto.to_mermaid()
    # P1-7: IndependentDispatch is preserved as an auto-discovered flow alongside explicit proc_flow!
    assert "proc_flow" in mm["process_flows"]
    assert any("IndependentDispatch" in f["entities"] for f in mm["process_flows"].values())
    # P1-8: proc_flow includes ProcSvc.review_main_order, has NO wrong cross-flow hop for intra-flow Reviewer, and <= 15 nodes!
    pf = mm["process_flows"]["proc_flow"]
    assert "审核主采购单" in pf["mermaid"]
    assert "转交：拼写测试流" not in pf["mermaid"]
    assert pf["node_count"] <= 15
    # P1-9: service_boundary collapses priv services to stay <= 12 nodes and has ZERO raw English snake_case edge labels!
    sb_txt = mm["service_boundary"]
    assert "INT_S_GROUP" in sb_txt
    assert "review_main_order" not in sb_txt
    assert "execute_transfer" not in sb_txt
    # P2-19: converging cancelled labels shortened
    assert "作废主采购单" not in mm["state_diagrams"]["MainOrder"]

    # P2-16 & P2-18: check_pim_gates checks cross-entity FSM reachability, flow typo advisory & unreferenced ledger advisory
    from openontology.mcp.builder_tools import _check_fsm_transition_implementations

    fsm_warns = _check_fsm_transition_implementations(onto, "MainOrder", MainOrder)
    assert not any("done" in w for w in fsm_warns), fsm_warns

    gate_file = tmp_path / "v4_gate_adv.py"
    gate_file.write_text(
        "from decimal import Decimal\n"
        "from openontology.dsl import Entity, Ontology, TxContext, field\n"
        "onto = Ontology('adv_demo')\n"
        "@onto.entity(kind='ledger')\n"
        "class GuardedL(Entity):\n"
        "    gid: str = field(primary_key=True)\n"
        "    v: Decimal = field(default=Decimal('0'))\n"
        "@onto.entity(kind='ledger')\n"
        "class UncheckedL(Entity):\n"
        "    uid: str = field(primary_key=True)\n"
        "    v: Decimal = field(default=Decimal('0'))\n"
        "@onto.invariant(description='守护')\n"
        "def inv_g(tx: TxContext) -> bool:\n"
        "    return all(x.v >= 0 for x in tx.query(GuardedL))\n"
        "onto.flow('bad_f', title='坏流', entities=('TypoDoc',))\n",
        encoding="utf-8",
    )
    g_res = check_pim_gates(str(gate_file), check_subprocess_isolation=False)
    w_list = g_res["warnings"]
    assert any(w["gate"] == "Gate_Ledger_Invariant_Advisory" and "UncheckedL" in w["detail"] for w in w_list), w_list
    assert not any(w["gate"] == "Gate_Ledger_Invariant_Advisory" and "GuardedL" in w["detail"] for w in w_list), w_list
    assert any(w["gate"] == "Gate_Flow_Reference_Advisory" and "TypoDoc" in w["detail"] for w in w_list), w_list
