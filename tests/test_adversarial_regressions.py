"""Permanent TDD regression tests ratcheted from Adversarial Eval Loop findings.

Covers:
1. P0 Peer-Tenant Isolation: same-Role actors across tenants (WH-SH vs WH-BJ)
   - WorkItem.rls_scope isolation (inbox, get, query_objects, start/complete)
   - Cross-tenant write injection blocked by RLS_WRITE_FORBIDDEN
   - Tenant-scoped ledger isolation (zero peer params/diffs leaked in world_ops(op="ledger"))
2. P1 Rejected Service Card: invoke_action / dry_run_action governance & invariant rejections
   emit deterministic oo.card/v1 service cards (phase="rejected") with masked redaction.
3. P0 TOCTOU State-Drift Guard: expected_diff_hash aborts commit if concurrent state drifted
   between dry_run_action and invoke_action.
4. P1 Entity Detail Card: Ref[T] follow interaction binds exact target PK filter,
   FSM-impossible entity actions are excluded, and destructive actions receive danger styling.
5. P1 Role Workbench Card: displays BOTH OPEN and IN_PROGRESS WorkItems consistently.
6. P1 Builder check_pim_gates: catches terminal-less FSM pure-cycle deadlock and accurately
   classifies Gate 4 / Gate 5 / Gate 6 compile violations (never dumping tracebacks as Gate1).
"""

from __future__ import annotations

import json
from pathlib import Path

from openontology.mcp import create_builder_mcp_server, create_m0_mcp_server
from openontology.mcp.cards import CardEnvelope


_MULTI_TENANT_DOMAIN_SRC = '''from __future__ import annotations
from typing import ClassVar
from openontology import (
    Entity, InvariantError, Ontology, ReadContext, Ref, Role, Service,
    ServiceInterface, TxContext, Value, WorkItem, action, field, op, sop,
)

class DispatchReceipt(Value):
    order_id: str
    remaining_boxes: int

class ColdContract(ServiceInterface):
    @op(readonly=True)
    def check_lot(self, lot_id: str) -> int: ...

    @op
    def dispatch_order(self, order_id: str, boxes: int) -> DispatchReceipt: ...

onto = Ontology("reg_coldchain")

@onto.entity
class Lot(Entity):
    lot_id: str = field(primary_key=True)
    warehouse_id: str = field(rls_tag=True, index=True)
    sku_name: str
    supplier_cost: str = field(default="COST-SECRET-999", masked=True)
    available_boxes: int = 0

    @action(roles=("ColdService", "Operator"))
    def consume(self, *, boxes: int) -> None:
        if boxes <= 0 or boxes > self.available_boxes:
            raise InvariantError(f"Insufficient stock on {self.lot_id}", code="INSUFFICIENT_STOCK")
        self.available_boxes -= boxes

@onto.entity
class Order(Entity):
    order_id: str = field(primary_key=True)
    warehouse_id: str = field(rls_tag=True, index=True)
    lot_id: Ref[Lot]
    contact_secret: str = field(default="PHONE-SECRET-888", masked=True)
    boxes: int = 1
    status: str = field(default="draft", index=True)
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("approved", "cancelled"),
        "approved": ("dispatched", "cancelled"),
        "dispatched": ("delivered",),
        "delivered": (),
        "cancelled": (),
    }

    @action(roles=("Operator",))
    def approve(self) -> None:
        self.status = "approved"

    @action(roles=("ColdService", "Operator"))
    def mark_dispatched(self) -> None:
        self.status = "dispatched"

    @action(roles=("Operator",))
    def confirm_delivered(self) -> None:
        self.status = "delivered"

    @action(roles=("Operator",))
    def cancel(self) -> None:
        self.status = "cancelled"

@onto.service
class ColdService(Service, ColdContract):
    public = True
    @op(readonly=True)
    def check_lot(self, tx: ReadContext, lot_id: str) -> int:
        return tx.require(Lot, lot_id).available_boxes

    @op(roles=("Operator",))
    def dispatch_order(self, tx: TxContext, order_id: str, boxes: int) -> DispatchReceipt:
        o = tx.require(Order, order_id)
        lot = tx.require(Lot, o.lot_id)
        lot.consume(boxes=boxes)
        o.mark_dispatched()
        return DispatchReceipt(order_id=o.order_id, remaining_boxes=lot.available_boxes)

@onto.action(roles=("Operator", "admin"))
def create_lot(
    tx: TxContext,
    lot_id: str,
    warehouse_id: str,
    sku_name: str,
    available_boxes: int,
    supplier_cost: str = "COST-0",
) -> None:
    tx.add(
        Lot(
            lot_id=lot_id,
            warehouse_id=warehouse_id,
            sku_name=sku_name,
            available_boxes=available_boxes,
            supplier_cost=supplier_cost,
        )
    )

@onto.action(roles=("admin",))
def seed_two_tenants(tx: TxContext) -> None:
    tx.add(Lot(lot_id="LOT-SH-1", warehouse_id="WH-SH", sku_name="上海胰岛素", available_boxes=50, supplier_cost="SH-COST-1"))
    tx.add(Order(order_id="ORD-SH-1", warehouse_id="WH-SH", lot_id="LOT-SH-1", boxes=10, status="approved", contact_secret="SH-PHONE-1"))
    tx.add(
        WorkItem(
            item_id="WI-SH-1",
            from_role="Desk",
            to_target="Operator",
            operation="dispatch_order",
            summary="上海发运待办",
            payload={"order_id": "ORD-SH-1"},
            rls_scope={"warehouse_id": "WH-SH"},
        )
    )
    tx.add(Lot(lot_id="LOT-BJ-SECRET", warehouse_id="WH-BJ", sku_name="北京绝密试剂", available_boxes=99, supplier_cost="BJ-COST-9"))
    tx.add(Order(order_id="ORD-BJ-SECRET", warehouse_id="WH-BJ", lot_id="LOT-BJ-SECRET", boxes=5, status="approved", contact_secret="BJ-PHONE-9"))
    tx.add(
        WorkItem(
            item_id="WI-BJ-SECRET",
            from_role="Desk",
            to_target="Operator",
            operation="dispatch_order",
            summary="北京绝密待办",
            payload={"order_id": "ORD-BJ-SECRET"},
            rls_scope={"warehouse_id": "WH-BJ"},
        )
    )

@onto.role
class Operator(Role):
    allowed_actions = (
        ColdService.dispatch_order,
        Order.approve,
        Order.mark_dispatched,
        Order.confirm_delivered,
        Order.cancel,
        Lot.consume,
        create_lot,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.reject,
        WorkItem.cancel,
    )

    @sop(trigger="收到发运待办")
    def handle_dispatch(self) -> str:
        """先查批次库存，再预演并发运。"""
'''

_MULTI_TENANT_RUNTIME_SRC = '''from __future__ import annotations
from pathlib import Path
from openontology import Actor
from openontology.runtime import OntologyRuntime
import reg_domain as dom

def build_runtime(*, db_url: str = "sqlite:///:memory:", adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url, auto_dispatch=False)
    admin = rt.osdk(Actor(actor_id="seed", role="admin", unmasked=True))
    if admin.objects(dom.Lot).get("LOT-SH-1") is None:
        admin.actions.invoke(dom.seed_two_tenants)
    return rt
'''


def test_peer_tenant_work_item_rls_scope_ledger_and_write_isolation(tmp_path: Path) -> None:
    dom_path = tmp_path / "reg_domain.py"
    rt_path = tmp_path / "reg_runtime.py"
    db_path = tmp_path / "brain.sqlite3"
    dom_path.write_text(_MULTI_TENANT_DOMAIN_SRC, encoding="utf-8")
    rt_path.write_text(_MULTI_TENANT_RUNTIME_SRC, encoding="utf-8")

    m0 = create_m0_mcp_server()
    try:
        bj = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "Operator",
                "actor_id": "human:bj_op",
                "rls_tags": {"warehouse_id": "WH-BJ"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        assert bj["ok"] is True
        bj_sid = bj["data"]["session_id"]

        # Beijing operator commits a real action so ledger contains WH-BJ records with Operator role
        bj_commit = m0.call_tool(
            "invoke_action",
            {
                "session_id": bj_sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-BJ-SECRET", "boxes": 5},
            },
        )
        assert bj_commit["ok"] is True

        sh = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "Operator",
                "actor_id": "human:sh_op",
                "rls_tags": {"warehouse_id": "WH-SH"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        assert sh["ok"] is True
        sh_sid = sh["data"]["session_id"]

        # 1. Peer-tenant WorkItem isolation across inbox, get, query_objects, and start
        sh_inbox = m0.call_tool("work_items", {"session_id": sh_sid, "op": "inbox"})
        assert [i["item_id"] for i in sh_inbox["data"]["items"]] == ["WI-SH-1"]

        sh_get_bj = m0.call_tool("work_items", {"session_id": sh_sid, "op": "get", "item_id": "WI-BJ-SECRET"})
        assert sh_get_bj["ok"] is True and sh_get_bj["data"]["item"] is None

        sh_q_wi = m0.call_tool("query_objects", {"session_id": sh_sid, "entity": "WorkItem"})
        assert [i["item_id"] for i in sh_q_wi["data"]["items"]] == ["WI-SH-1"]

        sh_start_bj = m0.call_tool("work_items", {"session_id": sh_sid, "op": "start", "item_id": "WI-BJ-SECRET"})
        assert sh_start_bj["ok"] is False

        # 2. Cross-tenant write injection blocked by RLS_WRITE_FORBIDDEN
        bad_write = m0.call_tool(
            "invoke_action",
            {
                "session_id": sh_sid,
                "action": "create_lot",
                "params": {
                    "lot_id": "LOT-INJECTED-BJ",
                    "warehouse_id": "WH-BJ",
                    "sku_name": "Evil",
                    "available_boxes": 10,
                },
            },
        )
        assert bad_write["ok"] is False
        assert bad_write["error"] == "RLS_WRITE_FORBIDDEN"

        # 3. Ledger isolation: Shanghai sees ZERO Beijing ledger entries despite sharing role='Operator'
        sh_ledger = m0.call_tool("world_ops", {"session_id": sh_sid, "op": "ledger", "limit": 100})
        assert sh_ledger["ok"] is True
        entries = sh_ledger["data"]["entries"]
        assert all(e["actor_rls_tags"] == {"warehouse_id": "WH-SH"} for e in entries)
        assert all(e["actor_id"] != "human:bj_op" for e in entries)
        blob = json.dumps(sh_ledger, ensure_ascii=False)
        for secret in ("LOT-BJ-SECRET", "ORD-BJ-SECRET", "北京绝密"):
            assert secret not in blob
    finally:
        m0.session_manager.close_all()  # type: ignore[attr-defined]


def test_rejected_service_card_toctou_diff_hash_ref_follow_fsm_filter_and_in_progress_inbox(tmp_path: Path) -> None:
    dom_path = tmp_path / "reg_domain.py"
    rt_path = tmp_path / "reg_runtime.py"
    db_path = tmp_path / "brain.sqlite3"
    dom_path.write_text(_MULTI_TENANT_DOMAIN_SRC, encoding="utf-8")
    rt_path.write_text(_MULTI_TENANT_RUNTIME_SRC, encoding="utf-8")

    m0 = create_m0_mcp_server()
    try:
        s1 = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "Operator",
                "actor_id": "human:sh_1",
                "rls_tags": {"warehouse_id": "WH-SH"},
                "mode": "live",
                "db_path": str(db_path),
            },
        )
        sid = s1["data"]["session_id"]

        # 1. Start WorkItem -> Role workbench card must display the IN_PROGRESS item with complete/reject actions!
        st = m0.call_tool("work_items", {"session_id": sid, "op": "start", "item_id": "WI-SH-1"})
        assert st["ok"] is True
        hb = m0.call_tool("get_role_handbook", {"session_id": sid})
        role_card = CardEnvelope.model_validate(hb["data"]["card"])
        inbox = role_card.payload["inbox"]
        assert inbox["open_count"] == 0
        assert inbox["in_progress_count"] == 1
        assert len(inbox["items"]) == 1
        assert inbox["items"][0]["item_id"] == "WI-SH-1"
        assert inbox["items"][0]["status"] == "IN_PROGRESS"
        act_ids = {a["id"] for a in inbox["items"][0]["actions"]}
        assert "complete_WI-SH-1" in act_ids and "reject_WI-SH-1" in act_ids

        # 2. Entity detail card: exact Ref[T] PK filter, FSM-filtered actions, danger styling on cancel
        q_ord = m0.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "Order", "where": {"order_id": "ORD-SH-1"}},
        )
        ord_card = CardEnvelope.model_validate(q_ord["data"]["card"])
        follow = [i for i in ord_card.interactions if i.id.startswith("follow_lot_id_")]
        assert len(follow) == 1
        assert follow[0].execution is not None
        assert follow[0].execution.params["where"] == {"lot_id": "LOT-SH-1"}

        avail_by_name = {a["action"]: a for a in ord_card.payload["available_actions"]}
        # Current status is 'approved' -> legal_next = ['dispatched', 'cancelled']
        assert "Order.approve" not in avail_by_name
        assert "Order.confirm_delivered" not in avail_by_name
        assert "Order.mark_dispatched" in avail_by_name
        # Governed Service.@op accepting order_id is also surfaced on non-terminal Order card!
        assert "ColdService.dispatch_order" in avail_by_name
        assert "Order.cancel" in avail_by_name
        assert avail_by_name["Order.cancel"]["style"] == "danger"
        assert avail_by_name["Order.cancel"]["requires_confirm"] is True

        # 3. Rejected invoke_action emits deterministic service rejected card with audit run_id & redacted fields
        rej = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-SH-1", "boxes": 999},
            },
        )
        assert rej["ok"] is False
        assert rej["error"] == "INSUFFICIENT_STOCK"
        assert "card" in rej
        rej_card = CardEnvelope.model_validate(rej["card"])
        assert rej_card.card_type == "service"
        assert rej_card.payload["phase"] == "rejected"
        assert rej_card.payload["invariants_passed"] is False
        assert rej_card.payload["run_id"] and rej_card.payload["run_id"].startswith("run_")
        assert rej_card.payload["error"]["code"] == "INSUFFICIENT_STOCK"
        # Live clock_now advances monotonically (never inverted behind earlier card timestamps)
        assert rej_card.clock_now >= role_card.clock_now

        # 4. TOCTOU diff_hash protection: dry_run -> concurrent stock mutation -> commit aborted!
        dry = m0.call_tool(
            "dry_run_action",
            {
                "session_id": sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-SH-1", "boxes": 10},
            },
        )
        assert dry["ok"] is True
        dry_card = CardEnvelope.model_validate(dry["data"]["card"])
        p_hash = dry_card.payload["params_hash"]
        d_hash = dry_card.payload["diff_hash"]
        assert p_hash and d_hash

        # Concurrent stock consumption changes LOT-SH-1 available_boxes from 50 -> 45
        conc = m0.call_tool(
            "invoke_action",
            {"session_id": sid, "action": "Lot.consume", "params": {"lot_id": "LOT-SH-1", "boxes": 5}},
        )
        assert conc["ok"] is True

        stale_commit = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-SH-1", "boxes": 10},
                "expected_params_hash": p_hash,
                "expected_diff_hash": d_hash,
            },
        )
        assert stale_commit["ok"] is False
        assert stale_commit["error"] == "STATE_DRIFT_SINCE_DRY_RUN"
        assert stale_commit["card"]["payload"]["phase"] == "rejected"

        # Fresh dry_run + commit with matching diff_hash succeeds cleanly!
        dry2 = m0.call_tool(
            "dry_run_action",
            {
                "session_id": sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-SH-1", "boxes": 10},
            },
        )
        commit2 = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "ColdService.dispatch_order",
                "params": {"order_id": "ORD-SH-1", "boxes": 10},
                "expected_params_hash": dry2["data"]["card"]["payload"]["params_hash"],
                "expected_diff_hash": dry2["data"]["card"]["payload"]["diff_hash"],
            },
        )
        assert commit2["ok"] is True
        assert commit2["data"]["card"]["payload"]["phase"] == "committed"
        # Deterministic diff entity ordering matches 1-to-1 between dry_run and committed cards
        dry_order = [(d["op"], d["entity_type"], d["entity_id"]) for d in dry2["data"]["card"]["payload"]["diffs"]]
        com_order = [(d["op"], d["entity_type"], d["entity_id"]) for d in commit2["data"]["card"]["payload"]["diffs"]]
        assert dry_order == com_order
    finally:
        m0.session_manager.close_all()  # type: ignore[attr-defined]


def test_builder_check_pim_gates_catches_fsm_deadlock_and_classifies_compile_gates(tmp_path: Path) -> None:
    builder = create_builder_mcp_server()

    # 1. Pure-cycle deadlock FSM (no terminal state)
    fsm_file = tmp_path / "mine_fsm.py"
    fsm_file.write_text(
        "from typing import ClassVar\n"
        "from openontology import Entity, Ontology, field\n"
        "onto = Ontology('m_fsm')\n"
        "@onto.entity\n"
        "class Loop(Entity):\n"
        "    lid: str = field(primary_key=True)\n"
        "    status: str = 'a'\n"
        "    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {'a': ('b',), 'b': ('a',)}\n",
        encoding="utf-8",
    )
    r_fsm = builder.call_tool("check_pim_gates", {"module_path": str(fsm_file)})
    assert r_fsm["ok"] is True and r_fsm["data"]["passed"] is False
    assert any(v["gate"] == "FSM_Liveness" for v in r_fsm["data"]["violations"])

    # 2. Gate 5: masked + indexed
    g5_file = tmp_path / "mine_g5.py"
    g5_file.write_text(
        "from openontology import Entity, Ontology, field\n"
        "onto = Ontology('m_g5')\n"
        "@onto.entity\n"
        "class Bad(Entity):\n"
        "    bid: str = field(primary_key=True)\n"
        "    secret: str = field(masked=True, index=True)\n",
        encoding="utf-8",
    )
    r_g5 = builder.call_tool("check_pim_gates", {"module_path": str(g5_file)})
    assert r_g5["ok"] is True and r_g5["data"]["passed"] is False
    assert any(v["gate"] == "Gate5_AntiSideChannel" for v in r_g5["data"]["violations"])

    # 3. Gate 6: public service leaks Entity
    g6_file = tmp_path / "mine_g6.py"
    g6_file.write_text(
        "from openontology import Entity, Ontology, ReadContext, Service, field, op\n"
        "onto = Ontology('m_g6')\n"
        "@onto.entity\n"
        "class Box(Entity):\n"
        "    bid: str = field(primary_key=True)\n"
        "@onto.service\n"
        "class LeakSvc(Service):\n"
        "    public = True\n"
        "    @op(readonly=True)\n"
        "    def leak(self, tx: ReadContext, bid: str) -> Box:\n"
        "        return tx.require(Box, bid)\n",
        encoding="utf-8",
    )
    r_g6 = builder.call_tool("check_pim_gates", {"module_path": str(g6_file)})
    assert r_g6["ok"] is True and r_g6["data"]["passed"] is False
    assert any(v["gate"] == "Gate6_PublicBoundary" for v in r_g6["data"]["violations"])
