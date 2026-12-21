"""Permanent TDD ratchet regressions from the 3-Pillar GAN Evaluators (Wave 1 + Wave 2).

Covers pure M2 / Builder / PSM Runtime / FDE general capabilities:
- M2-01: Gate7_Governance_Integrity (dangling Role.allowed_actions & can_delegate_to)
- M2-02: Public Service OpenAPI 3.1 + nested list[Value] Action JSON Schema + Structured A2A Cards
- M2-03: Builder simulate_scenario virtual clock, actor/role receipts & negative expect_error_code
- M2-04: WorkItem M2 Chinese field descriptions + Mermaid de-jargonizing ("内部协作者")
- PSM-01: Post-Commit outbound 503 delivery exception isolation + structured failed dispatch log
- PSM-02: Kernel-level OntologyRuntime.ledger() redaction-by-default for masked=True fields
- PSM-03: BidirectionalSyncAdapter row-level dirty-data isolation + dead-letter failed_rows
- PSM-04: FDE verify_push_flow fail-fast + virtual_time & verify_wiring non-short-circuit persistence check
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openontology import (
    Actor,
    Entity,
    InvariantError,
    Ontology,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    WorkItem,
    field,
    op,
    sop,
)
from openontology.mcp.builder_tools import check_pim_gates, create_builder_mcp_server
from openontology.mcp.fde_tools import create_fde_mcp_server
from openontology.runtime import BidirectionalSyncAdapter, OntologyRuntime


def test_m2_01_governance_gate_and_m2_02_a2a_structured_card(tmp_path: Path) -> None:
    bad_file = tmp_path / "dangling_gov.py"
    bad_file.write_text(
        """
from openontology import Entity, Ontology, Role, field

o = Ontology("dangling_test")

@o.entity
class Doc(Entity):
    doc_id: str = field(primary_key=True)

@o.role
class Reviewer(Role):
    allowed_actions = ("Doc.missing_action",)
    can_delegate_to = ("GhostAgent",)
""",
        encoding="utf-8",
    )
    res = check_pim_gates(str(bad_file))
    assert res["passed"] is False
    gates = {v["gate"] for v in res["violations"]}
    assert "Gate7_Governance_Integrity" in gates
    assert len(res["violations"]) == 2

    # Structured A2A card on public Role
    onto = Ontology("pub_a2a_test")

    @onto.entity
    class Ticket(Entity):
        ticket_id: str = field(primary_key=True)

    @onto.action(roles=("Desk",), description="受理客户咨询")
    def open_ticket(tx: TxContext, ticket_id: str) -> str:
        tx.add(Ticket(ticket_id=ticket_id))
        return ticket_id

    @onto.role
    class Desk(Role):
        """客户服务台"""
        public = True
        allowed_actions = ("open_ticket",)

        @sop(trigger="客户提交咨询时")
        def handle_inquiry(self) -> str:
            return "核对客户诉求后建单"

    cards = onto.export_public_agent_cards()
    desk_card = cards["Desk"]
    assert any(s["name"] == "客户提交咨询时" and "application/json" in s["inputModes"] for s in desk_card["skills"])
    assert any(s["name"] == "open_ticket" and "inputSchema" in s for s in desk_card["skills"])


def test_m2_03_builder_simulate_scenario_clock_actor_and_negative_assertion(tmp_path: Path) -> None:
    dom = tmp_path / "clock_dom.py"
    dom.write_text(
        """
from openontology import Entity, InvariantError, Ontology, Role, TxContext, field

o = Ontology("clock_sim_demo")

@o.entity
class Item(Entity):
    item_id: str = field(primary_key=True)
    amount: float = 0.0

@o.action(roles=("Ops",), description="创建条目")
def create_item(tx: TxContext, item_id: str, amount: float) -> str:
    if amount <= 0:
        raise InvariantError("金额必须为正", code="NON_POSITIVE_AMOUNT")
    tx.add(Item(item_id=item_id, amount=amount))
    return item_id

@o.role
class Ops(Role):
    allowed_actions = ("create_item",)
""",
        encoding="utf-8",
    )
    srv = create_builder_mcp_server()
    sim = srv.call_tool(
        "simulate_scenario",
        {
            "module_path": str(dom),
            "initial_clock": "2026-12-01T00:00:00Z",
            "advance_clock_seconds": 7200,
            "steps": [
                {
                    "actor_id": "u1",
                    "role": "Ops",
                    "action": "create_item",
                    "params": {"item_id": "I-BAD", "amount": -10.0},
                    "expect_error_code": "NON_POSITIVE_AMOUNT",
                },
                {
                    "actor_id": "u1",
                    "role": "Ops",
                    "action": "create_item",
                    "params": {"item_id": "I-OK", "amount": 99.0},
                },
            ],
        },
    )
    assert sim["ok"] is True
    data = sim["data"]
    assert data["all_passed"] is True
    assert data["steps"][0]["expected_rejection"] is True
    assert data["steps"][0]["actor_id"] == "u1" and data["steps"][0]["role"] == "Ops"
    assert "2026-12-01T02:00:00" in data["clock_now"]


def test_psm_01_post_commit_503_isolation_and_psm_02_ledger_redaction() -> None:
    onto = Ontology("psm_resilience_and_redaction")

    @onto.entity
    class Account(Entity):
        acct_id: str = field(primary_key=True)
        secret_pin: str = field(default="", masked=True)

    @onto.service_interface
    class Webhook(ServiceInterface):
        trust = "trusted"

        @op(description="推送开户事件")
        def notify(self, acct_id: str) -> dict: ...

    @onto.action(roles=("admin",))
    def open_and_push(tx: TxContext, acct_id: str, secret_pin: str) -> str:
        tx.add(Account(acct_id=acct_id, secret_pin=secret_pin))
        tx.add(
            WorkItem(
                item_id=f"WI-{acct_id}",
                from_role="admin",
                to_target="Webhook",
                operation="notify",
                summary="通知开户",
                payload={"acct_id": acct_id},
            )
        )
        return acct_id

    class _Downstream503:
        def handle_work_item(self, runtime: Any, item: dict[str, Any]) -> None:
            raise ConnectionError("503 upstream unavailable")

    rt = OntologyRuntime(onto)
    try:
        rt.bind("Webhook", _Downstream503())
        sdk = rt.osdk(Actor(actor_id="u1", role="admin"))
        # PSM-01: Must NOT crash committed brain transaction on downstream 503
        res = sdk.actions.invoke("open_and_push", acct_id="A-1", secret_pin="PIN_987654")
        assert res.status == "COMMITTED"
        assert sdk.objects(Account).where(acct_id="A-1").first() is not None
        assert len(rt.dispatch_log) == 1
        assert rt.dispatch_log[0]["status"] == "FAILED"
        assert rt.dispatch_log[0]["retryable"] is True
        assert len(rt.failed_dispatches) == 1

        # PSM-02: Default rt.ledger() MUST redact masked fields
        default_ledger = rt.ledger(limit=5)
        assert "PIN_987654" not in str(default_ledger)
        assert default_ledger[0]["params"]["secret_pin"] == "***"
        # Explicit unmasked=True still available for authorized audit
        unmasked_ledger = rt.ledger(limit=5, unmasked=True)
        assert unmasked_ledger[0]["params"]["secret_pin"] == "PIN_987654"
    finally:
        rt.close()


def test_psm_03_sync_adapter_dirty_row_isolation_and_dlq() -> None:
    onto = Ontology("psm_sync_dlq")

    @onto.entity
    class Customer(Entity):
        cid: str = field(primary_key=True)
        credit: float = 0.0

    @onto.action(roles=("admin",))
    def upsert(tx: TxContext, cid: str, credit: float) -> str:
        if credit < 0:
            raise InvariantError("额度不能为负", code="NEGATIVE_CREDIT")
        existing = tx.get(Customer, cid)
        if existing is None:
            tx.add(Customer(cid=cid, credit=credit))
        else:
            existing.credit = credit
        return cid

    rt = OntologyRuntime(onto)
    try:
        ext: dict[str, dict[str, Any]] = {}
        adapter = BidirectionalSyncAdapter(
            service_name="ERP",
            id_prefix="C-",
            ext_to_onto_transform=lambda r: {"credit": r["credit"]},
            onto_to_ext_transform=lambda d: {"credit": d["credit"]},
            read_external=lambda k: ext.get(k),
            write_external=lambda k, v: ext.__setitem__(k, dict(v)),
            uplink_action="upsert",
            pk_param_name="cid",
            actor=Actor(actor_id="sync:erp", role="admin"),
        )
        rep = adapter.sync_from_external(
            rt,
            [
                {"id": "1", "credit": 1000.0},
                {"id": "BAD", "credit": -50.0},
                {"id": "2", "credit": 2000.0},
            ],
            external_id_field="id",
        )
        assert rep.pushed_to_brain == 2
        assert rep.dead_lettered == 1
        assert rep.failed_rows[0]["external_id"] == "BAD"
        assert rep.failed_rows[0]["error_code"] == "NEGATIVE_CREDIT"
        sdk = rt.osdk(Actor(actor_id="u1", role="admin"))
        assert sdk.objects(Customer).where(cid="C-2").first() is not None
    finally:
        rt.close()


def test_psm_04_fde_fail_fast_and_non_short_circuit_wiring(tmp_path: Path) -> None:
    fde = create_fde_mcp_server()
    # Fail-fast: bad step 0 must stop clock advancement
    ff = fde.call_tool(
        "verify_push_flow",
        {
            "runtime_module": "examples.retail_o2c.runtime.retail_runtime",
            "steps": [{"actor_id": "u1", "role": "SalesManager", "action": "no_such_action", "params": {}}],
            "advance_clock_seconds": 86400 * 3,
        },
    )
    assert ff["ok"] is True
    assert ff["data"]["passed"] is False
    assert ff["data"]["clock_fired"] == []

    # Non-short-circuit verify_wiring surfaces missing db_url alongside missing bindings
    rt_file = tmp_path / "half_no_db.py"
    rt_file.write_text(
        """
from openontology import Entity, Ontology, Role, field
from openontology.runtime import OntologyRuntime

o = Ontology("no_db_test")

@o.entity
class E(Entity):
    eid: str = field(primary_key=True)

@o.role
class R(Role):
    allowed_actions = ()

def build_runtime() -> OntologyRuntime:
    return OntologyRuntime(o)
""",
        encoding="utf-8",
    )
    vw = fde.call_tool("verify_wiring", {"runtime_module": str(rt_file)})
    assert vw["ok"] is False
    assert "db_url" in vw["message"]


def test_active_mfg_explorer_p0_p1_regressions(tmp_path: Path) -> None:
    """Ratchet every P0/P1 platform bug caught by the 3 Active Explorers on mfg_procurement."""
    from datetime import datetime, timedelta
    from openontology import Value
    from openontology.runtime import HumanInboxAdapter, ServiceAdapter

    onto = Ontology("mfg_ratchet")

    # 1. Value + openontology.field(description=...) preserves Chinese JSON Schema cleanly!
    class LineIn(Value):
        sku: str = field(description="物料编码")
        qty: int = field(description="数量")
        unit_price: float = field(description="单价")

    assert LineIn.model_json_schema()["properties"]["sku"]["description"] == "物料编码"

    @onto.entity
    class Supplier(Entity):
        sid: str = field(primary_key=True)
        plant_id: str = field(default="P1", rls_tag=True)
        bank_account: str = field(default="", masked=True)
        name: str = ""

    @onto.entity
    class PO(Entity):
        po_id: str = field(primary_key=True)
        plant_id: str = field(default="P1", rls_tag=True)
        deadline: datetime | None = field(default=None, nullable=True)
        status: str = "approved"

    @onto.service_interface
    class ErpWebhook(ServiceInterface):
        trust = "trusted"

        @op(description="推送采购单")
        def push_po(self, po_id: str) -> dict: ...

    @onto.role
    class Director(Role):
        allowed_actions = ()

    @onto.action(roles=("admin",))
    def upsert_sup(tx: TxContext, sid: str, plant_id: str, name: str, bank_account: str = "") -> str:
        cur = tx.get(Supplier, sid)
        if cur is None:
            tx.add(Supplier(sid=sid, plant_id=plant_id, name=name, bank_account=bank_account))
        else:
            cur.name = name
            if bank_account:
                cur.bank_account = bank_account
        return sid

    @onto.action(roles=("admin",))
    def create_po_with_deadline(tx: TxContext, po_id: str, plant_id: str) -> str:
        tx.add(PO(po_id=po_id, plant_id=plant_id, deadline=tx.now + timedelta(hours=48), status="approved"))
        tx.add(
            WorkItem(
                item_id=f"WI-{po_id}",
                from_role="admin",
                to_target="ErpWebhook",
                operation="push_po",
                summary=f"推单 {po_id}",
                payload={"po_id": po_id},
            )
        )
        return po_id

    # 2. Pure-PIM declarative schedule_every + UTC-aware SQLite datetime comparison + cross-plant ClockDaemon RLS!
    @onto.action(roles=("ClockDaemon",), schedule_every=timedelta(hours=12), description="48h SLA巡检")
    def scan_sla(tx: TxContext) -> int:
        count = 0
        for po in tx.query(PO, status="approved"):
            if po.deadline is not None and tx.now >= po.deadline:
                po.status = "escalated"
                count += 1
        return count

    state = {"fail_503": True, "pushed": []}

    def _erp_push(po_id: str) -> dict:
        if state["fail_503"]:
            raise ConnectionError("503 ERP gateway down")
        state["pushed"].append(po_id)
        return {"ok": True}

    rt = OntologyRuntime(onto, db_url=f"sqlite:///{tmp_path / 'mfg.sqlite3'}")
    try:
        # 3. First-class bind_human_role (passive inbox, zero LLM call)
        rt.bind_human_role(Director)
        assert isinstance(rt.get_binding("Director"), HumanInboxAdapter)

        # 4. ServiceAdapter propagates retryable ConnectionError -> failed_dispatches -> retry_failed_dispatches() succeeds!
        rt.bind("ErpWebhook", ServiceAdapter({"push_po": _erp_push}))

        # 5. ActionResult.diff redacts masked=True bank_account when actor.unmasked=False
        user_sdk = rt.osdk(Actor(actor_id="u1", role="admin", unmasked=False))
        sup_res = user_sdk.actions.invoke("upsert_sup", sid="S1", plant_id="P1", name="华东精密", bank_account="622299998888")
        assert "622299998888" not in str(sup_res.model_dump(mode="json"))

        # 6. Post-Commit 503 stays COMMITTED, lands in failed_dispatches, and replays cleanly after recovery!
        po_res = user_sdk.actions.invoke("create_po_with_deadline", po_id="PO-1", plant_id="P1")
        assert po_res.status == "COMMITTED"
        assert len(rt.failed_dispatches) == 1
        assert rt.dispatch_log[-1]["status"] == "FAILED"
        state["fail_503"] = False
        replayed = rt.retry_failed_dispatches()
        assert len(replayed) == 1 and replayed[0]["status"] == "DELIVERED"
        assert state["pushed"] == ["PO-1"]
        assert rt.failed_dispatches == []

        # 7. 48h virtual clock advancement fires declarative PIM schedule across plants with UTC-aware datetime!
        fired = rt.clock.advance(hours=48)
        assert len(fired) == 4
        assert fired[-1].return_value == 1
        assert fired[0].virtual_time != fired[-1].virtual_time
        assert user_sdk.objects(PO).where(po_id="PO-1").first().to_dict()["status"] == "escalated"

        # 8. BidirectionalSyncAdapter auto-includes required params on single-field update, rejects empty ID & masks deltas
        ext: dict[str, dict[str, Any]] = {}
        sync = BidirectionalSyncAdapter(
            service_name="ERP",
            id_prefix="S-",
            ext_to_onto_transform=lambda r: {
                "plant_id": r["plant"],
                "name": r["name"],
                "bank_account": r["acct"],
            },
            onto_to_ext_transform=lambda d: d,
            read_external=lambda k: ext.get(k),
            write_external=lambda k, v: ext.__setitem__(k, dict(v)),
            uplink_action="upsert_sup",
            pk_param_name="sid",
            actor=Actor(actor_id="sync:erp", role="admin"),
        )
        rep1 = sync.sync_from_external(
            rt,
            [
                {"id": "100", "plant": "P1", "name": "精密厂", "acct": "622211112222"},
                {"id": "   ", "plant": "P1", "name": "空ID脏行", "acct": "622200000000"},
            ],
            external_id_field="id",
        )
        assert rep1.pushed_to_brain == 1
        assert rep1.dead_lettered == 1 and rep1.failed_rows[0]["error_code"] == "EMPTY_EXTERNAL_ID"
        assert "622211112222" not in str(rep1.deltas)

        # Single-field update (only bank_account changes) still succeeds because required plant_id & name auto-included!
        rep2 = sync.sync_from_external(
            rt,
            [{"id": "100", "plant": "P1", "name": "精密厂", "acct": "622233334444"}],
            external_id_field="id",
        )
        assert rep2.pushed_to_brain == 1 and rep2.dead_lettered == 0
        assert "622233334444" not in str(rep2.deltas)
    finally:
        rt.close()


def test_real_user_three_party_m2_regressions(tmp_path: Path) -> None:
    """Permanent regression gate for M2 / Runtime / FDE / M0-Card fixes distilled from real-user 3-party loop."""
    from datetime import datetime, timezone
    from typing import Annotated, ClassVar
    from pydantic import Field as PydanticField
    from openontology import (
        Actor,
        Entity,
        InvariantError,
        Ontology,
        Ref,
        Role,
        Service,
        ServiceInterface,
        TxContext,
        Value,
        WorkItem,
        action,
        field,
        op,
    )
    from openontology.runtime import BidirectionalSyncAdapter, OntologyRuntime, ServiceAdapter
    from openontology.mcp.m0_tools import create_m0_mcp_server

    onto = Ontology("m2_real_user_reg")

    class LineIn(Value):
        sku: str = field(description="物料编码")
        qty: int = field(description="数量")

    class ErpOut(ServiceInterface):
        @op
        def push_po(self, po_id: str) -> dict: ...

    onto.use(ErpOut)

    @onto.entity
    class Vendor(Entity):
        """供应商档案：维护合作供应商。"""

        vendor_id: str = field(primary_key=True, description="供应商编号")
        plant_id: str = field(rls_tag=True, description="厂区")
        name: str = field(description="供应商名称")
        bank_account: str = field(default="", masked=True, description="银行账号")
        status: str = field(default="active", description="状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"active": ("closed",), "closed": ()}

    @onto.entity
    class Order(Entity):
        """采购订单：记录采购审批与外发。"""

        po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-", description="采购单号")
        plant_id: str = field(rls_tag=True, description="厂区")
        vendor_id: Ref[Vendor] = field(description="关联供应商")
        erp_no: str = field(default="", description="ERP单号")
        status: str = field(default="draft", description="订单状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "draft": ("approved",),
            "approved": ("closed",),
            "closed": (),
        }

        @action(roles=("Buyer",))
        def record_erp_no(self, *, erp_no: str) -> None:
            """回写ERP单号"""
            if self.status not in ("approved",):
                raise InvariantError("仅已批准状态可回写ERP单号", code="INVALID_STATUS")
            self.erp_no = erp_no

        @action(roles=("Director",))
        def approve(self, tx: TxContext) -> None:
            """审批通过"""
            self.status = "approved"
            tx.add(
                WorkItem(
                    item_id=f"WI-ERP-{self.po_id}",
                    from_role="Director",
                    to_target="ErpOut",
                    operation="push_po",
                    summary=f"推送 {self.po_id}",
                    payload={"po_id": self.po_id},
                    rls_scope={"plant_id": self.plant_id},
                )
            )

    @onto.service
    class OrderSvc(Service):
        @op(roles=("Buyer",))
        def create_order(
            self,
            tx: TxContext,
            vendor_id: Ref[Vendor],
            plant_id: str,
            lines: Annotated[list[LineIn], PydanticField(title="采购明细行", description="采购明细行")],
            po_id: str = "",
        ) -> dict:
            """新建采购单"""
            oid = po_id or "PO-TEMP"
            tx.add(Order(po_id=oid, plant_id=plant_id, vendor_id=vendor_id, status="draft"))
            tx.add(
                WorkItem(
                    item_id=f"WI-APP-{oid}",
                    from_role="Buyer",
                    to_target="Director",
                    operation="approve",
                    summary=f"待审批 {oid}",
                    payload={"po_id": oid},
                    rls_scope={"plant_id": plant_id},
                )
            )
            return {"po_id": oid, "count": len(lines)}

    @onto.action(roles=("admin",))
    def upsert_vendor(tx: TxContext, vendor_id: str, plant_id: str, name: str, bank_account: str = "") -> None:
        if name == "BAD":
            raise InvariantError("脏数据", code="BAD_VENDOR")
        tx.add(Vendor(vendor_id=vendor_id, plant_id=plant_id, name=name, bank_account=bank_account))

    @onto.role
    class Buyer(Role):
        allowed_actions = (OrderSvc.create_order, Order.record_erp_no)

    @onto.role
    class Director(Role):
        allowed_actions = (Order.approve, WorkItem.start, WorkItem.complete)

    # 1. Annotated[..., Field(title=..., description=...)] preserved on Service.@op schema
    schema = onto.actions["OrderSvc.create_order"].json_schema()
    assert schema["properties"]["lines"]["title"] == "采购明细行"
    assert schema["properties"]["lines"]["description"] == "采购明细行"

    # 2. generate_next_id supports {YYYY} dynamic template without double-dash & infers dominant prefix
    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", start_time=datetime(2026, 6, 1, tzinfo=timezone.utc))
    try:
        assert rt.generate_next_id(Order) == "PO-2026-001"
        admin = rt.osdk(Actor(actor_id="seed", role="admin"))
        admin.actions.invoke(upsert_vendor, vendor_id="V-01", plant_id="P1", name="精密厂", bank_account="622288889999")
        # Override prefix to "" and verify dominant existing prefix inference
        admin.actions.invoke(
            "OrderSvc.create_order",
            vendor_id="V-01",
            plant_id="P1",
            lines=[{"sku": "S1", "qty": 1}],
            po_id="PO-2026-003",
        )
        assert rt.generate_next_id(Order) == "PO-2026-004"

        # 3. BidirectionalSyncAdapter DLQ redacts heterogeneous legacy sensitive column (BANK_ACCT)
        ext_store: dict[str, dict[str, Any]] = {}
        sync = BidirectionalSyncAdapter(
            service_name="ErpOut",
            id_prefix="V-",
            ext_to_onto_transform=lambda r: {
                "plant_id": r["PLANT"],
                "name": r["VNAME"],
                "bank_account": r["BANK_ACCT"],
            },
            onto_to_ext_transform=lambda d: {"BANK_ACCT": d["bank_account"]} if "bank_account" in d else {},
            read_external=lambda k: ext_store.get(k),
            write_external=lambda k, v: ext_store.__setitem__(k, dict(v)),
            uplink_action="upsert_vendor",
            pk_param_name="vendor_id",
            actor=Actor(actor_id="sync", role="admin"),
        )
        rep = sync.sync_from_external(
            rt,
            [{"EXT_ID": "99", "PLANT": "P1", "VNAME": "BAD", "BANK_ACCT": "6222-SECRET-7777"}],
            external_id_field="EXT_ID",
        )
        assert rep.dead_lettered == 1
        assert rep.failed_rows[0]["row"]["BANK_ACCT"] == "***"
        assert "6222-SECRET-7777" not in str(rep.failed_rows)
    finally:
        rt.close()

    # 4. M0 Worker + Cards end-to-end: Chinese entity/field labels, non-transition Entity guard,
    #    parent Ref creation shortcut with prefill, workbench Role auto-refresh, and post-commit dispatch status!
    rt_file = tmp_path / "m2_reg_rt.py"
    rt_file.write_text(
        '''from __future__ import annotations
from datetime import datetime, timezone
from typing import Annotated, ClassVar
from pydantic import Field as PydanticField
from openontology import (
    Actor, Entity, InvariantError, Ontology, Ref, Role, Service, ServiceInterface,
    TxContext, Value, WorkItem, action, field, op,
)
from openontology.runtime import OntologyRuntime, ServiceAdapter

onto = Ontology("m2_m0_reg")

class LineIn(Value):
    sku: str = field(description="物料编码")
    qty: int = field(description="数量")

class ErpOut(ServiceInterface):
    @op
    def push_po(self, po_id: str) -> dict: ...

onto.use(ErpOut)

@onto.entity
class Vendor(Entity):
    """供应商档案：维护合作供应商。"""
    vendor_id: str = field(primary_key=True, description="供应商编号")
    plant_id: str = field(rls_tag=True, description="厂区")
    name: str = field(description="供应商名称")
    status: str = field(default="active", description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"active": ("closed",), "closed": ()}

@onto.entity
class Order(Entity):
    """采购订单：记录采购审批与外发。"""
    po_id: str = field(primary_key=True, auto_generate=True, id_prefix="PO-{YYYY}-", description="采购单号")
    plant_id: str = field(rls_tag=True, description="厂区")
    vendor_id: Ref[Vendor] = field(description="关联供应商")
    erp_no: str = field(default="", description="ERP单号")
    status: str = field(default="draft", description="订单状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("approved",),
        "approved": ("closed",),
        "closed": (),
    }

    @action(roles=("Buyer",))
    def record_erp_no(self, *, erp_no: str) -> None:
        """回写ERP单号"""
        if self.status not in ("approved",):
            raise InvariantError("仅已批准状态可回写ERP单号", code="INVALID_STATUS")
        self.erp_no = erp_no

    @action(roles=("Director",))
    def approve(self, tx: TxContext) -> None:
        """审批通过"""
        self.status = "approved"
        tx.add(
            WorkItem(
                item_id=f"WI-ERP-{self.po_id}",
                from_role="Director",
                to_target="ErpOut",
                operation="push_po",
                summary=f"推送 {self.po_id}",
                payload={"po_id": self.po_id},
                rls_scope={"plant_id": self.plant_id},
            )
        )

@onto.service
class OrderSvc(Service):
    @op(roles=("Buyer",))
    def create_order(
        self,
        tx: TxContext,
        vendor_id: Ref[Vendor],
        plant_id: str,
        lines: Annotated[list[LineIn], PydanticField(title="采购明细行", description="采购明细行")],
        po_id: str = "",
    ) -> dict:
        """新建采购单"""
        oid = po_id or "PO-2026-001"
        tx.add(Order(po_id=oid, plant_id=plant_id, vendor_id=vendor_id, status="draft"))
        tx.add(
            WorkItem(
                item_id=f"WI-APP-{oid}",
                from_role="Buyer",
                to_target="Director",
                operation="approve",
                summary=f"待审批 {oid}",
                payload={"po_id": oid},
                rls_scope={"plant_id": plant_id},
            )
        )
        return {"po_id": oid}

@onto.action(roles=("admin",))
def seed_data(tx: TxContext) -> None:
    tx.add(Vendor(vendor_id="V-01", plant_id="P1", name="华东精密"))
    tx.add(Order(po_id="PO-2026-001", plant_id="P1", vendor_id="V-01", status="draft"))

@onto.role
class Buyer(Role):
    allowed_actions = (OrderSvc.create_order, Order.record_erp_no)

@onto.role
class Director(Role):
    allowed_actions = (Order.approve, WorkItem.start, WorkItem.complete)

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(
        onto,
        db_url=db_url or "sqlite:///:memory:",
        start_time=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    rt.bind_human_role(Buyer)
    rt.bind_human_role(Director)
    rt.bind(ErpOut, ServiceAdapter({"push_po": lambda po_id: {"erp_no": f"ERP-{po_id}"}}))
    admin = rt.osdk(Actor(actor_id="seed", role="admin"))
    if admin.objects(Vendor).get("V-01") is None:
        admin.actions.invoke(seed_data)
    return rt
''',
        encoding="utf-8",
    )

    db_file = tmp_path / "m2_reg.sqlite3"
    m0 = create_m0_mcp_server()
    try:
        sb = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "Buyer",
                "rls_tags": {"plant_id": "P1"},
                "mode": "live",
                "db_path": str(db_file),
                "emit_cards": True,
            },
        )
        sd = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_file),
                "role": "Director",
                "rls_tags": {"plant_id": "P1"},
                "mode": "live",
                "db_path": str(db_file),
                "emit_cards": True,
            },
        )
        assert sb["ok"] and sd["ok"]
        sid_b = sb["data"]["session_id"]
        sid_d = sd["data"]["session_id"]

        # Role card includes Chinese entity_labels (including WorkItem -> 协作待办)
        b_labels = sb["data"]["card"]["payload"]["shortcuts"]["entity_labels"]
        assert b_labels["Order"] == "采购订单"
        assert b_labels["Vendor"] == "供应商档案"
        assert b_labels["WorkItem"] == "协作待办"

        # Non-transition Entity.@action guard hides record_erp_no on draft Order
        q_draft = m0.call_tool("query_objects", {"session_id": sid_b, "entity": "Order", "where": {"po_id": "PO-2026-001"}})
        assert q_draft["ok"]
        assert q_draft["data"]["card"]["title"] == "采购订单 · PO-2026-001"
        draft_acts = [a["action"] for a in q_draft["data"]["card"]["payload"]["available_actions"]]
        assert "Order.record_erp_no" not in draft_acts

        # Parent Entity detail card (Vendor) automatically surfaces child-creation OrderSvc.create_order with prefill!
        q_vendor = m0.call_tool("query_objects", {"session_id": sid_b, "entity": "Vendor", "where": {"vendor_id": "V-01"}})
        assert q_vendor["ok"]
        vendor_acts = {a["action"]: a for a in q_vendor["data"]["card"]["payload"]["available_actions"]}
        assert "OrderSvc.create_order" in vendor_acts
        assert vendor_acts["OrderSvc.create_order"]["prefill"]["vendor_id"] == "V-01"
        assert vendor_acts["OrderSvc.create_order"]["prefill"]["plant_id"] == "P1"

        # Buyer creates new Order (auto ID -> PO-2026-002!) -> Director workbench auto-refreshes inbox!
        cr = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid_b,
                "action": "OrderSvc.create_order",
                "params": {"vendor_id": "V-01", "plant_id": "P1", "lines": [{"sku": "S1", "qty": 2}]},
            },
        )
        assert cr["ok"]
        assert cr["data"]["result"]["return_value"]["po_id"] == "PO-2026-002"
        # Service diff carries Chinese entity_label & field label!
        order_diff = next(d for d in cr["data"]["card"]["payload"]["diffs"] if d["entity_type"] == "Order")
        assert order_diff["entity_label"] == "采购订单"
        po_ch = next(c for c in order_diff["changes"] if c["field"] == "po_id")
        assert po_ch["label"] == "采购单号"

        # open_m0_workbench on Director session MUST refresh Role card inbox (not return stale cached 0-item card!)
        wb_d = m0.call_tool("open_m0_workbench", {"session_id": sid_d})
        assert wb_d["ok"]
        assert wb_d["data"]["card"]["payload"]["inbox"]["open_count"] == 1
        assert wb_d["data"]["card"]["payload"]["inbox"]["items"][0]["item_id"] == "WI-APP-PO-2026-002"

        # Director approves PO-2026-002 -> committed card shows Post-Commit COMPLETED status for ErpOut!
        ap = m0.call_tool(
            "invoke_action",
            {"session_id": sid_d, "action": "Order.approve", "params": {"po_id": "PO-2026-002"}},
        )
        assert ap["ok"]
        disp = ap["data"]["card"]["payload"]["dispatched"]
        erp_d = next(d for d in disp if d["item_id"] == "WI-ERP-PO-2026-002")
        assert erp_d["work_item_status"] == "COMPLETED"
    finally:
        if hasattr(m0, "_session_manager"):
            m0._session_manager.close_all()


def test_three_industry_cross_layer_m2_regressions(tmp_path: Path) -> None:
    """Permanent regression lock for all F1-F9 platform fixes from Medical, SaaS & Cross-Border real-user sweep."""
    import json
    import pytest
    from decimal import Decimal
    from typing import ClassVar
    from pydantic import ValidationError
    from openontology import (
        Actor,
        Entity,
        GovernanceViolationError,
        InvariantError,
        Ontology,
        ReadContext,
        Ref,
        Role,
        Service,
        ServiceInterface,
        TxContext,
        Value,
        WorkItem,
        action,
        field,
        op,
    )
    from openontology.runtime import OntologyRuntime, RuntimeGateway, ServiceAdapter
    from openontology.mcp.builder_tools import ScenarioStep
    from openontology.mcp.fde_tools import verify_push_flow, verify_wiring
    from openontology.mcp.m0_tools import create_m0_mcp_server

    # F8: ScenarioStep strictly forbids unknown fields (never silently swallow typos!)
    with pytest.raises(ValidationError):
        ScenarioStep(action="foo", unknown_typo_field=123)  # type: ignore[call-arg]

    onto = Ontology("three_ind_reg")

    class PubBrief(Value):
        inv_id: str = field(description="账单编号")
        status: str = field(description="账单状态")
        amount: float = field(description="金额（元）")

    class PubPortalApi(ServiceInterface):
        @op(readonly=True)
        def get_brief(self, inv_id: str) -> PubBrief: ...

    class PayApi(ServiceInterface):
        @op
        def charge(self, inv_id: str) -> dict: ...

    onto.use(PayApi)

    @onto.entity
    class Invoice(Entity):
        """计费账单：测试 Decimal、通配符 RLS 与关联校验。"""

        inv_id: str = field(primary_key=True, auto_generate=True, id_prefix="INV-{YYYY}-", description="账单号")
        tenant_id: str = field(rls_tag=True, index=True, description="租户")
        amount: Decimal = field(default=Decimal("0.00"), description="精确金额")
        secret_card: str = field(default="", masked=True, description="支付卡号")
        status: str = field(
            default="issued",
            choices=("issued", "paid", "refunded"),
            choice_labels={"issued": "待支付账单", "paid": "已结清", "refunded": "已原路退款"},
            description="状态",
        )
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "issued": ("paid",),
            "paid": ("refunded",),
            "refunded": (),
        }

    @onto.entity
    class RefundReq(Entity):
        """退款审批单：验证跨实体 status 守卫不误藏自身审批按钮。"""

        req_id: str = field(primary_key=True, auto_generate=True, id_prefix="RFD-", description="审批单号")
        tenant_id: str = field(rls_tag=True, index=True, description="租户")
        inv_id: Ref[Invoice] = field(description="原账单")
        status: str = field(default="pending_approval", description="审批状态")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "pending_approval": ("approved", "rejected"),
            "approved": (),
            "rejected": (),
        }

        @action(roles=("FinanceManager",))
        def approve(self, tx: TxContext) -> None:
            """审批通过退款"""
            inv = tx.require(Invoice, self.inv_id)
            if inv.status != "paid":
                raise InvariantError("仅已付款账单允许退款", code="INV_NOT_PAID")
            self.status = "approved"
            inv.status = "refunded"
            tx.save(inv)

        @action(roles=("FinanceManager",))
        def reject(self) -> None:
            """驳回退款"""
            self.status = "rejected"

    @onto.service
    class MixedBillingSvc(Service, PubPortalApi):
        """混合服务：验证仅 PubPortalApi 契约方法对外公开，内部写操作绝不外泄。"""

        @op(readonly=True)
        def get_brief(self, tx: ReadContext, inv_id: str) -> PubBrief:
            inv = tx.require(Invoice, inv_id)
            return PubBrief(inv_id=inv.inv_id, status=inv.status, amount=float(inv.amount))

        @op(roles=("FinanceManager",))
        def create_invoice_internal(
            self, tx: TxContext, tenant_id: str, amount: Decimal, secret_card: str = ""
        ) -> dict:
            """内部建账单（不应出现在 public_openapi 或 RuntimeGateway）"""
            iid = tx.generate_id(Invoice)
            tx.add(Invoice(inv_id=iid, tenant_id=tenant_id, amount=amount, secret_card=secret_card, status="paid"))
            tx.add(
                WorkItem(
                    item_id=f"WI-PAY-{iid}",
                    from_role="FinanceManager",
                    to_target="PayApi",
                    operation="charge",
                    summary=f"扣款 {iid}",
                    payload={"inv_id": iid},
                    rls_scope={"tenant_id": tenant_id},
                )
            )
            return {"inv_id": iid}

    @onto.role
    class FinanceManager(Role):
        allowed_actions = (
            MixedBillingSvc.create_invoice_internal,
            RefundReq.approve,
            RefundReq.reject,
        )

    # F1: Mixed Service only exports contract operation `get_brief` to public_openapi (NOT create_invoice_internal!)
    pub_oa = onto.export_public_openapi()
    paths = pub_oa["MixedBillingSvc"]["paths"]
    assert "/MixedBillingSvc/get_brief" in paths
    assert "/MixedBillingSvc/create_invoice_internal" not in paths

    # F7: Custom choice_labels honored by Mermaid state label resolver
    assert onto._mm_state_label("issued", Invoice) == "待支付账单"

    # F2 + F3 + F8: Decimal round-trip, wildcard RLS in ObjectSet.all(), JSON-safe ledger, sandbox_intercepts(), crash-safe 503 retry!
    db_path = tmp_path / "three_ind.sqlite3"
    db_url = f"sqlite:///{db_path}"
    fail_flag = {"fail": True}

    def _make_rt() -> OntologyRuntime:
        rt = OntologyRuntime(onto, db_url=db_url)
        rt.bind_human_role(FinanceManager)
        rt.bind(
            PayApi,
            ServiceAdapter(
                {
                    "charge": lambda inv_id: (_ for _ in ()).throw(ConnectionError("503"))
                    if fail_flag["fail"]
                    else {"ok": True, "inv_id": inv_id}
                },
                retryable_exceptions=(ConnectionError,),
            ),
        )
        rt.attach_gateway(
            RuntimeGateway(
                rt,
                resolve_actor=lambda ctx: Actor(
                    actor_id=f"ext:{ctx['t']}",
                    role="ExternalCustomer",
                    rls_tags={"tenant_id": ctx["t"]},
                    unmasked=False,
                ),
            )
        )
        return rt

    rt1 = _make_rt()
    try:
        fm_tnt = rt1.osdk(Actor(actor_id="human:fm", role="FinanceManager", rls_tags={"tenant_id": "TNT-A"}))
        res = fm_tnt.actions.invoke(
            "MixedBillingSvc.create_invoice_internal",
            tenant_id="TNT-A",
            amount=Decimal("1234.56"),
            secret_card="4111-SECRET-9999",
        )
        assert res.status == "COMMITTED"
        iid = res.return_value["inv_id"]
        assert iid.startswith("INV-")

        # Tenant-scoped FinanceManager sees TNT-A with secret_card masked, while arbitrary '*' wildcard is denied!
        all_invs = fm_tnt.objects(Invoice).all()
        assert len(all_invs) == 1
        assert all_invs[0].inv_id == iid
        assert all_invs[0].amount == Decimal("1234.56")
        assert all_invs[0].secret_card == "***"
        assert len(fm_tnt.objects(Invoice).filter(status="paid")) == 1
        fm_wild = rt1.osdk(Actor(actor_id="human:fm_wild", role="FinanceManager", rls_tags={"tenant_id": "*"}))
        assert fm_wild.objects(Invoice).all() == []

        # F1: RuntimeGateway blocks private op on mixed Service with PUBLIC_BOUNDARY_REQUIRED!
        ok_brief = rt1.gateway.invoke_service(MixedBillingSvc, "get_brief", request_context={"t": "TNT-A"}, inv_id=iid)
        assert ok_brief.status == "OK" and ok_brief.result.inv_id == iid
        with pytest.raises(GovernanceViolationError) as ge:
            rt1.gateway.invoke_service(
                MixedBillingSvc,
                "create_invoice_internal",
                request_context={"t": "TNT-A"},
                tenant_id="TNT-A",
                amount=Decimal("10.00"),
            )
        assert ge.value.code == "PUBLIC_BOUNDARY_REQUIRED"

        # F8: rt.ledger() is directly JSON-serializable & masks secret_card!
        ledger_json = json.dumps(rt1.ledger(limit=20), ensure_ascii=False)
        assert "4111-SECRET-9999" not in ledger_json
        assert isinstance(rt1.sandbox_intercepts(), list)
    finally:
        rt1.close()

    # F8: Process restart recovery! New OntologyRuntime has empty in-memory failed_dispatches,
    # yet retry_failed_dispatches() recovers persisted IN_PROGRESS PayApi WorkItem once 503 clears!
    fail_flag["fail"] = False
    rt2 = _make_rt()
    try:
        assert rt2.failed_dispatches == []
        replayed = rt2.retry_failed_dispatches()
        assert len(replayed) == 1 and replayed[0]["status"] == "DELIVERED"
        admin_sdk = rt2.osdk(Actor(actor_id="adm", role="admin", unmasked=True))
        wi = admin_sdk.work_items.get(f"WI-PAY-{iid}")
        assert wi is not None and wi.status == "COMPLETED"
    finally:
        rt2.close()

    # F4 + F5 + F8: Runtime module test for AST guard (RefundReq.approve visible on pending_approval!),
    # verify_wiring GATEWAY_ATTACHED, and verify_push_flow failing when a dispatch fails!
    mod_file = tmp_path / "three_ind_rt_mod.py"
    mod_file.write_text(
        '''from __future__ import annotations
from decimal import Decimal
from typing import ClassVar
from openontology import (
    Actor, Entity, InvariantError, Ontology, ReadContext, Ref, Role, Service, ServiceInterface,
    TxContext, Value, WorkItem, action, field, op,
)
from openontology.runtime import OntologyRuntime, RuntimeGateway, ServiceAdapter

onto = Ontology("three_ind_m0")

class PubBrief(Value):
    inv_id: str = field(description="账单编号")
    status: str = field(description="账单状态")

class PubApi(ServiceInterface):
    @op(readonly=True)
    def get_brief(self, inv_id: str) -> PubBrief: ...

class BrokenExt(ServiceInterface):
    @op
    def send(self, req_id: str) -> dict: ...

onto.use(BrokenExt)

@onto.entity
class Inv(Entity):
    """计费账单"""
    inv_id: str = field(primary_key=True, description="账单号")
    tenant_id: str = field(rls_tag=True, description="租户")
    status: str = field(default="paid", choices=("issued", "paid", "refunded"), choice_labels={"paid": "已结清"}, description="状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"issued": ("paid",), "paid": ("refunded",), "refunded": ()}

@onto.entity
class RefundReq(Entity):
    """退款审批单"""
    req_id: str = field(primary_key=True, description="审批单号")
    tenant_id: str = field(rls_tag=True, description="租户")
    inv_id: Ref[Inv] = field(description="原账单")
    status: str = field(default="pending_approval", description="审批状态")
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {"pending_approval": ("approved", "rejected"), "approved": (), "rejected": ()}

    @action(roles=("FinanceManager",))
    def approve(self, tx: TxContext) -> None:
        """审批通过退款"""
        inv = tx.require(Inv, self.inv_id)
        if inv.status != "paid":
            raise InvariantError("仅已付款账单允许退款", code="INV_NOT_PAID")
        self.status = "approved"
        inv.status = "refunded"
        tx.save(inv)
        tx.add(WorkItem(item_id=f"WI-BRK-{self.req_id}", from_role="FinanceManager", to_target="BrokenExt", operation="send", summary="外发", payload={"req_id": self.req_id}, rls_scope={"tenant_id": self.tenant_id}))

    @action(roles=("FinanceManager",))
    def reject(self) -> None:
        """审批驳回"""
        self.status = "rejected"

@onto.service
class PortalSvc(Service, PubApi):
    @op(readonly=True)
    def get_brief(self, tx: ReadContext, inv_id: str) -> PubBrief:
        inv = tx.require(Inv, inv_id)
        return PubBrief(inv_id=inv.inv_id, status=inv.status)

@onto.role
class FinanceManager(Role):
    allowed_actions = (RefundReq.approve, RefundReq.reject)

@onto.action(roles=("admin",))
def seed(tx: TxContext) -> None:
    tx.add(Inv(inv_id="INV-1", tenant_id="T1", status="paid"))
    tx.add(RefundReq(req_id="RFD-1", tenant_id="T1", inv_id="INV-1", status="pending_approval"))

def build_runtime(*, db_url: str | None = None, adapter_state_dir=None) -> OntologyRuntime:
    rt = OntologyRuntime(onto, db_url=db_url or "sqlite:///:memory:")
    rt.bind_human_role(FinanceManager)
    rt.bind(BrokenExt, ServiceAdapter({"send": lambda req_id: (_ for _ in ()).throw(ConnectionError("503 down"))}))
    rt.attach_gateway(RuntimeGateway(rt, resolve_actor=lambda ctx: Actor(actor_id="ext:1", role="External", rls_tags={"tenant_id": "T1"}, unmasked=False)))
    adm = rt.osdk(Actor(actor_id="seed", role="admin"))
    if adm.objects(Inv).get("INV-1") is None:
        adm.actions.invoke(seed)
    return rt
''',
        encoding="utf-8",
    )

    w_res = verify_wiring(str(mod_file))
    assert any(c["code"] == "GATEWAY_ATTACHED" and c["passed"] for c in w_res["checks"])

    # F5: verify_push_flow MUST return passed=False when a Post-Commit dispatch fails!
    pf = verify_push_flow(
        str(mod_file),
        steps=[ScenarioStep(role="FinanceManager", rls_tags={"tenant_id": "T1"}, action="RefundReq.approve", params={"req_id": "RFD-1"})],
    )
    assert pf["all_steps_ok"] is True
    assert pf["dispatches_ok"] is False
    assert pf["passed"] is False
    assert len(pf["failed_dispatches"]) == 1

    # F4 + F7: M0 Entity detail card keeps RefundReq.approve visible even though approve checks `inv.status != 'paid'`!
    m0 = create_m0_mcp_server()
    try:
        s = m0.call_tool(
            "open_session",
            {"runtime_module": str(mod_file), "role": "FinanceManager", "rls_tags": {"tenant_id": "T1"}, "mode": "sandbox", "emit_cards": True},
        )
        assert s["ok"]
        sid = s["data"]["session_id"]
        q_rfd = m0.call_tool("query_objects", {"session_id": sid, "entity": "RefundReq", "where": {"req_id": "RFD-1"}})
        assert q_rfd["ok"]
        avail = [a["action"] for a in q_rfd["data"]["card"]["payload"]["available_actions"]]
        assert "RefundReq.approve" in avail
        assert "RefundReq.reject" in avail

        # Custom choice_labels flow onto Inv detail card
        q_inv = m0.call_tool("query_objects", {"session_id": sid, "entity": "Inv", "where": {"inv_id": "INV-1"}})
        assert q_inv["data"]["card"]["payload"]["state_labels"]["paid"] == "已结清"
    finally:
        if hasattr(m0, "_session_manager"):
            m0._session_manager.close_all()


def test_work_item_claim_lock_release_and_optional_assignee_actor_id() -> None:
    """Verify M2 WorkItem role-queue competing consumers, claimed_by anti-race lock, release(), and assignee_actor_id."""
    import pytest
    from openontology import Actor, Ontology, PermissionDeniedError, Role, TxContext, WorkItem
    from openontology.runtime import OntologyRuntime

    onto = Ontology("wi_claim_test")

    @onto.role
    class Approver(Role):
        allowed_actions = (WorkItem.start, WorkItem.release, WorkItem.complete, WorkItem.reject)

    @onto.action(roles=("admin",))
    def seed_items(tx: TxContext) -> None:
        tx.add(
            WorkItem(
                item_id="WI-SHARED",
                from_role="Buyer",
                to_target="Approver",
                operation="approve",
                summary="共享队列待办",
                rls_scope={"plant": "SH"},
            ),
            WorkItem(
                item_id="WI-DIRECT",
                from_role="Buyer",
                to_target="Approver",
                assignee_actor_id="human:alice",
                operation="approve",
                summary="定向指派给 Alice 的待办",
                rls_scope={"plant": "SH"},
            ),
        )

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=False)
    try:
        rt.bind_human_role(Approver)
        admin = rt.osdk(Actor(actor_id="seed", role="admin"))
        admin.actions.invoke(seed_items)

        alice = rt.osdk(Actor(actor_id="human:alice", role="Approver", rls_tags={"plant": "SH"}))
        bob = rt.osdk(Actor(actor_id="human:bob", role="Approver", rls_tags={"plant": "SH"}))

        # 1. Optional assignee_actor_id: Alice sees both; Bob only sees WI-SHARED in open() inbox
        assert {w.item_id for w in alice.work_items.open(to_target="Approver")} == {"WI-SHARED", "WI-DIRECT"}
        assert {w.item_id for w in bob.work_items.open(to_target="Approver")} == {"WI-SHARED"}
        # Bob trying to start/complete WI-DIRECT directly is blocked with WORK_ITEM_ASSIGNED_TO_OTHER
        with pytest.raises(PermissionDeniedError) as pe:
            bob.work_items.start("WI-DIRECT")
        assert pe.value.code == "WORK_ITEM_ASSIGNED_TO_OTHER"

        # 2. Competing consumers + claimed_by lock: Alice claims WI-SHARED -> Bob cannot steal or complete it!
        alice.work_items.start("WI-SHARED")
        wi = alice.work_items.get("WI-SHARED")
        assert wi is not None and wi.status == "IN_PROGRESS" and wi.claimed_by == "human:alice"

        with pytest.raises(PermissionDeniedError) as pe2:
            bob.work_items.complete("WI-SHARED", resolution="抢单")
        assert pe2.value.code == "WORK_ITEM_CLAIMED_BY_OTHER"
        with pytest.raises(PermissionDeniedError) as pe3:
            bob.work_items.release("WI-SHARED")
        assert pe3.value.code == "WORK_ITEM_CLAIMED_BY_OTHER"

        # 3. Alice releases WI-SHARED back to team queue -> Bob can now claim and complete it!
        alice.work_items.release("WI-SHARED")
        wi_rel = bob.work_items.get("WI-SHARED")
        assert wi_rel is not None and wi_rel.status == "OPEN" and wi_rel.claimed_by == ""

        bob.work_items.start("WI-SHARED")
        bob.work_items.complete("WI-SHARED", resolution="由 Bob 接手完成")
        wi_done = bob.work_items.get("WI-SHARED")
        assert wi_done is not None and wi_done.status == "COMPLETED" and wi_done.claimed_by == "human:bob"

        # 4. Alice completes her directly assigned WI-DIRECT (auto-stamps claimed_by)
        alice.work_items.complete("WI-DIRECT", resolution="Alice 审批完成")
        wi_dir = alice.work_items.get("WI-DIRECT")
        assert wi_dir is not None and wi_dir.status == "COMPLETED" and wi_dir.claimed_by == "human:alice"

        # 5. Human-in-the-loop takeover over an automated runner ('agent:Approver') claim,
        # while an agent CANNOT steal a human's active claim!
        @onto.action(roles=("admin",))
        def seed_handoff_items(tx: TxContext) -> None:
            tx.add(
                WorkItem(
                    item_id="WI-AGENT-HANDOFF",
                    from_role="Buyer",
                    to_target="Approver",
                    summary="自动初审待办",
                    rls_scope={"plant": "SH"},
                ),
                WorkItem(
                    item_id="WI-HUMAN-LOCK",
                    from_role="Buyer",
                    to_target="Approver",
                    summary="人工锁定待办",
                    rls_scope={"plant": "SH"},
                ),
            )

        admin.actions.invoke(seed_handoff_items)
        agent_actor = rt.osdk(Actor(actor_id="agent:Approver", role="Approver", rls_tags={"plant": "SH"}))
        agent_actor.work_items.start("WI-AGENT-HANDOFF")
        wi_ag = alice.work_items.get("WI-AGENT-HANDOFF")
        assert wi_ag is not None and wi_ag.claimed_by == "agent:Approver"
        alice.work_items.complete("WI-AGENT-HANDOFF", resolution="人工接管完成")
        wi_ag_done = alice.work_items.get("WI-AGENT-HANDOFF")
        assert wi_ag_done is not None and wi_ag_done.status == "COMPLETED" and wi_ag_done.claimed_by == "human:alice"

        alice.work_items.start("WI-HUMAN-LOCK")
        with pytest.raises(PermissionDeniedError) as pe4:
            agent_actor.work_items.complete("WI-HUMAN-LOCK", resolution="越权抢占")
        assert pe4.value.code == "WORK_ITEM_CLAIMED_BY_OTHER"
    finally:
        rt.close()


def test_legacy_work_items_table_auto_migrates_claim_and_assignee_columns(tmp_path: Path) -> None:
    """Pre-existing persisted SQLite DBs created before assignee_actor_id/claimed_by auto-migrate cleanly."""
    import sqlite3

    onto = Ontology("legacy_wi_mig")

    @onto.role
    class Clerk(Role):
        allowed_actions = (WorkItem.start, WorkItem.complete, WorkItem.release)

    db_path = tmp_path / "legacy_brain.sqlite3"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE work_items (
                item_id VARCHAR PRIMARY KEY,
                from_role VARCHAR,
                to_target VARCHAR,
                operation VARCHAR,
                summary VARCHAR,
                payload TEXT,
                status VARCHAR,
                rls_scope TEXT,
                resolution VARCHAR,
                result_payload TEXT,
                created_at DATETIME,
                _entity_type VARCHAR NOT NULL DEFAULT 'WorkItem'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO work_items (item_id, from_role, to_target, operation, summary, payload, status, rls_scope, resolution, result_payload, _entity_type)
            VALUES ('WI-OLD-1', 'Buyer', 'Clerk', 'review', '历史遗留待办', '{}', 'OPEN', '{}', '', '{}', 'WorkItem')
            """
        )
        conn.commit()
    finally:
        conn.close()

    rt = OntologyRuntime(onto, db_url=f"sqlite:///{db_path}")
    try:
        clerk = rt.osdk(Actor(actor_id="human:li", role="Clerk"))
        items = clerk.work_items.open()
        assert [i.item_id for i in items] == ["WI-OLD-1"]
        clerk.work_items.start("WI-OLD-1")
        wi = clerk.work_items.get("WI-OLD-1")
        assert wi is not None and wi.claimed_by == "human:li" and wi.assignee_actor_id == ""
    finally:
        rt.close()


def test_symbolic_async_service_outbox_dead_letter_and_openapi_webhook() -> None:
    """Verify OpenAPI 3.1 ServiceOutbox (tx.emit_service_call + DLQ->WorkItem) and @webhook idempotency."""
    import pytest
    from openontology import (
        Actor,
        Entity,
        GovernanceViolationError,
        InvariantError,
        Ontology,
        Role,
        Service,
        ServiceInterface,
        TxContext,
        field,
        op,
        webhook,
    )
    from openontology.runtime import OntologyRuntime, RuntimeGateway, ServiceAdapter

    onto = Ontology("sym_async_test")

    @onto.entity
    class PayOrder(Entity):
        order_id: str = field(primary_key=True)
        amount: float = 0.0
        status: str = "pending"

    @onto.service_interface
    class PaymentGatewayApi(ServiceInterface):
        @op
        def submit_charge(self, order_id: str, amount: float) -> dict[str, Any]: ...

    @onto.role
    class OpsRole(Role):
        """运维兜底岗"""

        allowed_actions = ("submit_payment", "WorkItem.start", "WorkItem.complete")

    @onto.action(roles=("OpsRole",))
    def submit_payment(tx: TxContext, *, order_id: str, amount: float, idem_key: str = "") -> str:
        tx.add(PayOrder(order_id=order_id, amount=amount, status="pending"))
        return tx.emit_service_call(
            PaymentGatewayApi,
            "submit_charge",
            params={"order_id": order_id, "amount": amount},
            idempotency_key=idem_key or f"chg:{order_id}",
            dead_letter_role="OpsRole",
            max_retries=2,
        )

    @onto.service
    class PaymentCallbackService(Service):
        """支付回调服务"""

        public = True

        @webhook(idempotency_field="event_id", description="接收支付网关异步回调")
        def on_payment_settled(self, tx: TxContext, *, event_id: str, order_id: str, paid: bool) -> dict[str, Any]:
            order = tx.require(PayOrder, order_id)
            order.status = "paid" if paid else "failed"
            return {"order_id": order_id, "status": order.status, "event_id": event_id}

    # 1. OpenAPI 3.1 export places @webhook under top-level "webhooks"
    pub_oa = onto.export_public_openapi()
    assert "PaymentCallbackService" in pub_oa
    doc = pub_oa["PaymentCallbackService"]
    assert "on_payment_settled" in doc.get("webhooks", {})
    assert doc["webhooks"]["on_payment_settled"]["post"]["x-idempotency-field"] == "event_id"
    assert "/PaymentCallbackService/on_payment_settled" not in doc["paths"]

    # 2. Outbox dry_run rolls back cleanly; commit dispatches Post-Commit; DLQ escalates to WorkItem for OpsRole
    calls: list[dict[str, Any]] = []
    fail_mode = {"down": False}

    def _submit_charge(order_id: str, amount: float, idempotency_key: str = "") -> dict[str, Any]:
        calls.append({"order_id": order_id, "amount": amount, "idempotency_key": idempotency_key})
        if fail_mode["down"]:
            raise ConnectionError("503 gateway unavailable")
        return {"accepted": True, "tx_ref": f"GW-{order_id}"}

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:", auto_dispatch=True)
    try:
        rt.bind(PaymentGatewayApi, ServiceAdapter({"submit_charge": _submit_charge}))
        rt.bind_human_role(OpsRole)
        ops = rt.osdk(Actor(actor_id="human:ops1", role="OpsRole"))

        # Dry run must stage zero persistent outbox rows and trigger zero adapter calls
        dr = ops.actions.dry_run("submit_payment", order_id="PO-DRY", amount=100.0)
        assert dr.status == "DRY_RUN"
        assert calls == []
        assert rt.outbox_records() == []

        # Live commit dispatches Post-Commit and marks ACKNOWLEDGED (zero WorkItem pollution!)
        ops.actions.invoke("submit_payment", order_id="PO-1", amount=250.0)
        assert len(calls) == 1 and calls[0]["idempotency_key"] == "chg:PO-1"
        obs = rt.outbox_records()
        assert len(obs) == 1 and obs[0]["status"] == "ACKNOWLEDGED"
        assert ops.work_items.open(to_target="OpsRole") == []

        # Transient failures -> max_retries=2 -> DEAD_LETTER -> automatic WorkItem alert to OpsRole!
        fail_mode["down"] = True
        ops.actions.invoke("submit_payment", order_id="PO-2", amount=999.0)
        assert rt.outbox_records(status="FAILED")[0]["attempts"] == 1
        assert ops.work_items.open(to_target="OpsRole") == []
        # Second retry hits max_retries=2 -> DEAD_LETTER + spawns WorkItem alert
        rt.dispatch_pending_outbox(PaymentGatewayApi)
        dlq = rt.outbox_records(status="DEAD_LETTER")
        assert len(dlq) == 1 and dlq[0]["call_id"] == "chg:PO-2"
        alerts = ops.work_items.open(to_target="OpsRole")
        assert len(alerts) == 1 and alerts[0].operation == "outbox_dead_letter"

        # 3. @webhook delivery via RuntimeGateway updates PayOrder & is strictly idempotent
        gw = RuntimeGateway(rt, resolve_actor=lambda _ctx: Actor(actor_id="gw:stripe", role="__public__"))
        wh1 = gw.deliver_webhook(
            PaymentCallbackService,
            "on_payment_settled",
            event_id="evt-001",
            order_id="PO-1",
            paid=True,
        )
        assert wh1.status == "OK" and wh1.result["status"] == "paid"
        ledger_before = len(rt.ledger(limit=100))
        # Duplicate delivery with same event_id returns cached result with zero duplicate ledger entry
        wh2 = gw.deliver_webhook(
            PaymentCallbackService,
            "on_payment_settled",
            event_id="evt-001",
            order_id="PO-1",
            paid=False,
        )
        assert wh2.status == "OK" and wh2.result["status"] == "paid"
        assert len(rt.ledger(limit=100)) == ledger_before
        assert ops.objects(PayOrder).get("PO-1").status == "paid"
    finally:
        rt.close()


def test_four_card_mailbox_surface_a2a_receipt_role_reply_and_gate7(tmp_path: Path) -> None:
    """Verify Gate 7 bans AgentInterface in internal @actions, facility passes gates, and Mailbox <-> Role round-trip works."""
    import pytest
    from openontology import PermissionDeniedError
    from openontology.mcp.m0_tools import create_m0_mcp_server

    # 1. Upgraded examples/facility passes check_pim_gates with ZERO violations and uses '自有外部终端'
    fac_domain = str(
        Path(__file__).resolve().parents[1] / "examples" / "facility" / "domain" / "facility_domain.py"
    )
    fac_gate = check_pim_gates(fac_domain, check_subprocess_isolation=False)
    assert fac_gate["passed"] is True, fac_gate["violations"]
    from examples.facility.domain.facility_domain import facility as fac_onto

    mm = fac_onto.to_mermaid()
    assert "自有外部终端" in mm["service_boundary"]
    assert "内部协作者" not in mm["service_boundary"]

    # 2. Gate 7 rejects external AgentInterface listed in internal Entity @action(roles=...)
    bad_pim = tmp_path / "bad_ext_role_domain.py"
    bad_pim.write_text(
        """
from openontology import AgentInterface, Entity, Ontology, Role, TxContext, action, field, skill

onto = Ontology("bad_ext_role")

@onto.entity
class Job(Entity):
    job_id: str = field(primary_key=True)
    status: str = "open"

    @action(roles=("Manager", "ExternalBot"))
    def finish(self, tx: TxContext) -> None:
        self.status = "done"

@onto.role
class Manager(Role):
    allowed_actions = (Job.finish,)

class ExternalBot(AgentInterface):
    @skill
    def do_job(self) -> None: ...

onto.use(ExternalBot, trust="organ")
""",
        encoding="utf-8",
    )
    bad_gate = check_pim_gates(str(bad_pim), check_subprocess_isolation=False)
    assert bad_gate["passed"] is False
    assert any(v["gate"] == "Gate7_Governance_Integrity" and "ExternalBot" in v["detail"] for v in bad_gate["violations"])

    # 3. End-to-end M0 4-Card flow on examples/facility: Role card (Chinese title) <-> Mailbox card (ontology-unaware)
    fac_rt = str(
        Path(__file__).resolve().parents[1] / "examples" / "facility" / "runtime" / "facility_runtime.py"
    )
    db_file = str(tmp_path / "fac_m0.sqlite3")
    srv = create_m0_mcp_server(session_store_path=tmp_path / "sessions.json")
    try:
        disp_open = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "DispatcherRole",
                "actor_id": "human:chen",
                "mode": "live",
                "db_path": db_file,
                "emit_cards": True,
            },
        )
        assert disp_open["ok"] is True
        disp_sid = disp_open["data"]["session_id"]
        disp_card = disp_open["data"]["card"]
        assert disp_card["card_type"] == "role"
        assert disp_card["title"] == "物业调度员 · 上岗工作台"
        assert disp_card["actor"]["actor_id"] == "human:chen"

        # Dispatcher registers unit, creates ticket, and dispatches to FieldTechnicianOrgan
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": disp_sid,
                "action": "register_asset_unit",
                "params": {"unit_code": "A-101", "building": "A栋", "tenant_name": "星巴克"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": disp_sid,
                "action": "create_repair_ticket",
                "params": {"ticket_id": "T-100", "unit_id": "A-101", "description": "中央空调滴水", "priority": "urgent"},
            },
        )["ok"] is True
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": disp_sid,
                "action": "RepairTicket.dispatch",
                "params": {"ticket_id": "T-100", "technician_name": "王师傅", "work_item_id": "WI-100"},
            },
        )["ok"] is True

        # Technician opens 4th Card: Mailbox surface (strictly ontology-unaware!)
        mb_open = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "FieldTechnicianOrgan",
                "surface": "mailbox",
                "actor_id": "tech:wang",
                "mode": "live",
                "db_path": db_file,
                "emit_cards": True,
            },
        )
        assert mb_open["ok"] is True
        mb_sid = mb_open["data"]["session_id"]
        mb_card = mb_open["data"]["card"]
        assert mb_card["card_type"] == "mailbox"
        assert mb_card["payload"]["ontology_aware"] is False
        assert "外勤维修工终端" in mb_card["title"]
        assert mb_card["payload"]["inbox"]["open_count"] == 1
        assert mb_card["payload"]["inbox"]["items"][0]["result_schema"] is not None

        # Ontology-unaware wall: Mailbox MUST NOT query internal Entities or invoke domain actions!
        q_denied = srv.call_tool("query_objects", {"session_id": mb_sid, "entity": "RepairTicket"})
        assert q_denied["ok"] is False and q_denied["error"] == "MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN"
        act_denied = srv.call_tool(
            "invoke_action",
            {"session_id": mb_sid, "action": "RepairTicket.start_repair", "params": {"ticket_id": "T-100"}},
        )
        assert act_denied["ok"] is False and act_denied["error"] == "MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN"

        # Technician claims WI-100, fails validation when missing required receipt field, then completes cleanly
        st_res = srv.call_tool("work_items", {"session_id": mb_sid, "op": "start", "item_id": "WI-100"})
        assert st_res["ok"] is True
        assert st_res["data"]["card"]["card_type"] == "mailbox"
        assert st_res["data"]["card"]["payload"]["inbox"]["in_progress_count"] == 1

        bad_comp = srv.call_tool(
            "work_items",
            {"session_id": mb_sid, "op": "complete", "item_id": "WI-100", "resolution": "修好了"},
        )
        assert bad_comp["ok"] is False and bad_comp["error"] == "INVALID_WORK_ITEM_RESULT"

        good_comp = srv.call_tool(
            "work_items",
            {
                "session_id": mb_sid,
                "op": "complete",
                "item_id": "WI-100",
                "resolution": "已更换排水泵",
                "result_payload": {"technician_note": "更换排水泵并试机30分钟正常", "parts_replaced": "排水泵x1"},
            },
        )
        assert good_comp["ok"] is True
        mb_after = good_comp["data"]["card"]
        assert mb_after["card_type"] == "mailbox"
        assert mb_after["payload"]["inbox"]["open_count"] == 0
        assert mb_after["payload"]["history"]["count"] == 1
        assert mb_after["payload"]["history"]["items"][0]["item_id"] == "WI-100"

        # Dispatcher refreshes Role Card and immediately sees the A2A reply routed back to DispatcherRole!
        hb = srv.call_tool("get_role_handbook", {"session_id": disp_sid})
        assert hb["ok"] is True
        replies = hb["data"]["card"]["payload"]["replies"]
        assert len(replies) == 1
        assert replies[0]["item_id"] == "WI-100"
        assert replies[0]["status"] == "COMPLETED"
        assert replies[0]["claimed_by"] == "tech:wang"
        assert replies[0]["result_payload"]["parts_replaced"] == "排水泵x1"
    finally:
        for sid in (locals().get("disp_sid"), locals().get("mb_sid")):
            if sid:
                srv.call_tool("world_ops", {"session_id": sid, "op": "close"})


def test_runtime_actor_directory_registration_session_resolution_and_dropdowns(tmp_path: Path) -> None:
    """Verify PSM ActorDirectory: register 刘德华/刘亦菲/王师傅, open by Chinese name, RLS/role/disable guards, and auto-dropdowns."""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    fac_rt = str(
        Path(__file__).resolve().parents[1] / "examples" / "facility" / "runtime" / "facility_runtime.py"
    )
    db_file = str(tmp_path / "fac_iam.sqlite3")
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "sessions_iam.json")
    sids: list[str] = []
    try:
        # 1. Open admin session for IAM actor registration (non-admin cannot mutate ActorDirectory!)
        boot = srv.call_tool(
            "open_session",
            {"runtime_module": fac_rt, "role": "admin", "mode": "live", "db_path": db_file},
        )
        assert boot["ok"] is True
        boot_sid = boot["data"]["session_id"]
        sids.append(boot_sid)

        r_ldh = srv.call_tool(
            "world_ops",
            {
                "session_id": boot_sid,
                "op": "register_actor",
                "actor_id": "human:ldh",
                "display_name": "刘德华",
                "target_name": "DispatcherRole",
                "rls_tags": {"building": "A"},
            },
        )
        assert r_ldh["ok"] is True
        assert r_ldh["data"]["actor"]["display_name"] == "刘德华"
        assert r_ldh["data"]["actor"]["target_kind"] == "role"

        r_lyf = srv.call_tool(
            "world_ops",
            {
                "session_id": boot_sid,
                "op": "register_actor",
                "actor_id": "human:lyf",
                "display_name": "刘亦菲",
                "target_name": "DispatcherRole",
                "rls_tags": {"building": "B"},
            },
        )
        assert r_lyf["ok"] is True

        r_wang = srv.call_tool(
            "world_ops",
            {
                "session_id": boot_sid,
                "op": "register_actor",
                "actor_id": "tech:wang",
                "display_name": "王师傅",
                "target_name": "FieldTechnicianOrgan",
                "external_identity": "feishu:ou_wang001",
            },
        )
        assert r_wang["ok"] is True
        assert r_wang["data"]["actor"]["target_kind"] == "organ"

        r_zhao = srv.call_tool(
            "world_ops",
            {
                "session_id": boot_sid,
                "op": "register_actor",
                "actor_id": "tech:zhao",
                "display_name": "赵师傅",
                "target_name": "FieldTechnicianOrgan",
            },
        )
        assert r_zhao["ok"] is True

        # Listing actors returns all 4 active personnel
        listed = srv.call_tool("world_ops", {"session_id": boot_sid, "op": "list_actors"})
        assert listed["ok"] is True and listed["data"]["count"] == 4

        # 2. Open Role Card directly by Chinese name "刘德华" -> resolves actor_id, binds RLS, shows Chinese subtitle!
        ldh_open = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "DispatcherRole",
                "actor_id": "刘德华",
                "mode": "live",
                "db_path": db_file,
                "emit_cards": True,
            },
        )
        assert ldh_open["ok"] is True
        ldh_sid = ldh_open["data"]["session_id"]
        sids.append(ldh_sid)
        assert ldh_open["data"]["actor"]["actor_id"] == "human:ldh"
        assert ldh_open["data"]["actor"]["display_name"] == "刘德华"
        assert ldh_open["data"]["actor"]["rls_tags"] == {"building": "A"}
        assert ldh_open["data"]["card"]["subtitle"] == "操作员：刘德华"

        # 3. Security guards: RLS widening blocked, wrong role/target blocked, disabled actor blocked
        rls_bad = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "DispatcherRole",
                "actor_id": "刘德华",
                "rls_tags": {"building": "B"},
                "mode": "live",
                "db_path": db_file,
            },
        )
        assert rls_bad["ok"] is False and rls_bad["error"] == "ACTOR_RLS_MISMATCH"

        role_bad = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "FieldTechnicianOrgan",
                "surface": "mailbox",
                "actor_id": "刘德华",
                "mode": "live",
                "db_path": db_file,
            },
        )
        assert role_bad["ok"] is False and role_bad["error"] == "ACTOR_ROLE_MISMATCH"

        dis_res = srv.call_tool(
            "world_ops", {"session_id": boot_sid, "op": "disable_actor", "actor_id": "human:lyf"}
        )
        assert dis_res["ok"] is True and dis_res["data"]["actor"]["status"] == "disabled"
        lyf_denied = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "DispatcherRole",
                "actor_id": "刘亦菲",
                "mode": "live",
                "db_path": db_file,
            },
        )
        assert lyf_denied["ok"] is False and lyf_denied["error"] == "ACTOR_DISABLED"

        # 4. RepairTicket.dispatch form automatically populates technician_name dropdown from ActorDirectory!
        disp_form = srv.call_tool(
            "dry_run_action",
            {
                "session_id": ldh_sid,
                "action": "RepairTicket.dispatch",
                "params": {},
                "form_only": True,
            },
        )
        assert disp_form["ok"] is True
        tech_prop = disp_form["data"]["input_schema"]["properties"]["technician_name"]
        opt_vals = {o["value"] for o in tech_prop.get("x-oo-options", [])}
        assert opt_vals == {"王师傅", "赵师傅"}

        # 5. Open Mailbox Card directly by Chinese name "王师傅" -> subtitle '经办人：王师傅', IAM ops blocked on Mailbox!
        wang_open = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "FieldTechnicianOrgan",
                "surface": "mailbox",
                "actor_id": "王师傅",
                "mode": "live",
                "db_path": db_file,
                "emit_cards": True,
            },
        )
        assert wang_open["ok"] is True
        wang_sid = wang_open["data"]["session_id"]
        sids.append(wang_sid)
        assert wang_open["data"]["actor"]["actor_id"] == "tech:wang"
        assert wang_open["data"]["actor"]["display_name"] == "王师傅"
        assert wang_open["data"]["card"]["subtitle"] == "经办人：王师傅"

        mb_iam_denied = srv.call_tool("world_ops", {"session_id": wang_sid, "op": "list_actors"})
        assert mb_iam_denied["ok"] is False and mb_iam_denied["error"] == "MAILBOX_SURFACE_ONTOLOGY_FORBIDDEN"

        # 6. Workbench session list exposes Chinese display_name & role_label and deduplicates repeated live opens
        ldh_reopen = srv.call_tool(
            "open_session",
            {
                "runtime_module": fac_rt,
                "role": "DispatcherRole",
                "actor_id": "刘德华",
                "mode": "live",
                "db_path": db_file,
                "emit_cards": True,
            },
        )
        assert ldh_reopen["ok"] is True
        sids.append(ldh_reopen["data"]["session_id"])
        wb = srv.call_tool("open_m0_workbench", {"session_id": ldh_reopen["data"]["session_id"]})
        assert wb["ok"] is True
        ldh_entries = [s for s in wb["data"]["sessions"] if s.get("actor_id") == "human:ldh"]
        assert any(s.get("display_name") == "刘德华" and s.get("role_label") == "物业调度员" for s in ldh_entries)
        # Persisted store deduplicated older live entry for human:ldh
        import json as _json
        persisted = _json.loads((tmp_path / "sessions_iam.json").read_text(encoding="utf-8"))
        persisted_ldh = [v for v in persisted.values() if v.get("init_cfg", {}).get("actor_id") == "human:ldh"]
        assert len(persisted_ldh) == 1 and persisted_ldh[0]["display_name"] == "刘德华"

        # 7. Ledger contains atomic iam:register_actor audit records
        ldg = srv.call_tool("world_ops", {"session_id": boot_sid, "op": "ledger", "limit": 50})
        assert ldg["ok"] is True
        assert any(e["action_name"] == "iam:register_actor" for e in ldg["data"]["entries"])
    finally:
        for sid in sids:
            srv.call_tool("world_ops", {"session_id": sid, "op": "close"})






def test_usability_gan_r1_m2_and_card_regressions(tmp_path: Path) -> None:
    """Ratchet Usability GAN Round 1 defects as permanent M2 + M0 card contract tests."""
    from openontology.mcp.m0_tools import create_m0_mcp_server

    fac_db = tmp_path / "fac_usability.sqlite3"
    srv = create_m0_mcp_server(allow_admin=True, session_store_path=tmp_path / "u_sessions.json")
    try:
        adm = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "role": "admin",
                "mode": "live",
                "db_path": str(fac_db),
                "emit_cards": False,
            },
        )
        assert adm["ok"]
        aid = adm["data"]["session_id"]
        for actor_id, display_name, target_name in [
            ("human:liuyifei", "刘亦菲", "DispatcherRole"),
            ("organ:zhangsan", "张三", "FieldTechnicianOrgan"),
            ("organ:lisi", "李四", "FieldTechnicianOrgan"),
        ]:
            assert srv.call_tool(
                "world_ops",
                {
                    "session_id": aid,
                    "op": "register_actor",
                    "actor_id": actor_id,
                    "display_name": display_name,
                    "target_name": target_name,
                },
            )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {
                "session_id": aid,
                "action": "register_asset_unit",
                "params": {"unit_code": "B-205", "building": "B栋", "tenant_name": "星巴克", "floor": "2F", "unit_type": "shop"},
            },
        )["ok"]
        srv.call_tool("world_ops", {"session_id": aid, "op": "close"})

        disp = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "role": "DispatcherRole",
                "actor_id": "刘亦菲",
                "mode": "live",
                "db_path": str(fac_db),
            },
        )
        assert disp["ok"]
        dsid = disp["data"]["session_id"]

        mb = srv.call_tool(
            "open_session",
            {
                "runtime_module": "examples.facility.runtime.facility_runtime",
                "role": "FieldTechnicianOrgan",
                "actor_id": "张三",
                "surface": "mailbox",
                "mode": "live",
                "db_path": str(fac_db),
            },
        )
        assert mb["ok"]
        msid = mb["data"]["session_id"]

        # 1. M2 inline action choice inference: register_asset_unit.unit_type has enum ['shop', 'equipment']
        reg_form = srv.call_tool(
            "dry_run_action",
            {"session_id": dsid, "action": "register_asset_unit", "params": {}, "form_only": True},
        )
        assert reg_form["ok"]
        ut_prop = reg_form["data"]["input_schema"]["properties"]["unit_type"]
        assert ut_prop.get("enum") == ["shop", "equipment"]

        # 2. AssetUnit detail card surfaces top-level @ontology.action create_repair_ticket with unit_id prefilled
        unit_q = srv.call_tool(
            "query_objects",
            {"session_id": dsid, "entity": "AssetUnit", "where": {"unit_code": "B-205"}},
        )
        assert unit_q["ok"]
        unit_actions = unit_q["data"]["card"]["payload"]["available_actions"]
        crt_act = next((a for a in unit_actions if a["action"] == "create_repair_ticket"), None)
        assert crt_act is not None and crt_act["prefill"].get("unit_id") == "B-205"

        # 3. Create 2 tickets: normal dispatched to 李四, urgent dispatched to 张三
        t_lisi = srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "create_repair_ticket", "params": {"unit_id": "B-205", "description": "灯闪", "priority": "normal"}},
        )["data"]["result"]["return_value"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "RepairTicket.dispatch", "params": {"ticket_id": t_lisi, "technician_name": "李四", "assignee_actor_id": "organ:lisi"}},
        )["ok"]

        t_zs = srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "create_repair_ticket", "params": {"unit_id": "B-205", "description": "管道溢水", "priority": "urgent"}},
        )["data"]["result"]["return_value"]

        # 4. Actor dropdown options show live workload & NO 'organ:' prefix!
        disp_form = srv.call_tool(
            "dry_run_action",
            {"session_id": dsid, "action": "RepairTicket.dispatch", "params": {}, "form_only": True},
        )
        tech_opts = disp_form["data"]["input_schema"]["properties"]["technician_name"]["x-oo-options"]
        lisi_opt = next(o for o in tech_opts if o["value"] == "李四")
        zs_opt = next(o for o in tech_opts if o["value"] == "张三")
        assert "当前在办 1 单" in lisi_opt["label"] and "organ:" not in lisi_opt["label"]
        assert "空闲" in zs_opt["label"] and "organ:" not in zs_opt["label"]

        wi_zs = srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "RepairTicket.dispatch", "params": {"ticket_id": t_zs, "technician_name": "张三", "assignee_actor_id": "organ:zhangsan"}},
        )["data"]["result"]["return_value"]

        # 5. Mailbox sorts 张三's urgent item ('mine') ahead of 李四's item ('others') & resolves Chinese role label
        mb_card = srv.call_tool("work_items", {"session_id": msid, "op": "inbox"})["data"]["card"]
        mb_items = mb_card["payload"]["inbox"]["items"]
        assert mb_items[0]["item_id"] == wi_zs
        assert mb_items[0]["bucket"] == "mine" and mb_items[0]["urgent"] is True
        assert mb_items[0]["from_role_label"] == "物业调度员"
        assert mb_items[1]["bucket"] == "others"

        # 6. 张三 claims & submits structured receipt -> parent RepairTicket detail shows work_item_receipts + suggested_params!
        assert srv.call_tool("work_items", {"session_id": msid, "op": "start", "item_id": wi_zs})["ok"]
        assert srv.call_tool(
            "work_items",
            {
                "session_id": msid,
                "op": "complete",
                "item_id": wi_zs,
                "resolution": "已修好",
                "result_payload": {"technician_note": "疏通下水道并紧固接口", "parts_replaced": "密封垫圈2个"},
            },
        )["ok"]

        t_detail = srv.call_tool(
            "query_objects",
            {"session_id": dsid, "entity": "RepairTicket", "where": {"ticket_id": t_zs}},
        )["data"]["card"]
        receipts = t_detail["payload"].get("work_item_receipts") or []
        assert len(receipts) == 1 and receipts[0]["claimed_by_label"] == "张三"
        res_act = next(a for a in t_detail["payload"]["available_actions"] if a["action"] == "RepairTicket.resolve")
        assert "疏通下水道并紧固接口" in res_act["suggested_params"]["technician_note"]
        assert "密封垫圈2个" in res_act["suggested_params"]["technician_note"]

        # 7. Resolve & close ticket -> completed reply auto-archived from Role workbench!
        assert srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "RepairTicket.resolve", "params": {"ticket_id": t_zs, "technician_note": res_act["suggested_params"]["technician_note"]}},
        )["ok"]
        assert srv.call_tool(
            "invoke_action",
            {"session_id": dsid, "action": "RepairTicket.close", "params": {"ticket_id": t_zs}},
        )["ok"]
        hb_after_close = srv.call_tool("get_role_handbook", {"session_id": dsid})["data"]["card"]
        assert all(r["item_id"] != wi_zs for r in hb_after_close["payload"]["replies"])
    finally:
        srv.session_manager.close_all()
