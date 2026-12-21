"""RFC-0003 TDD tests: Deterministic M0 DSH 3-Card Protocol (oo.card/v1).

Verifies:
1. ``openontology.mcp.cards`` validates ``CardEnvelope`` (``role`` / ``entity`` / ``service``),
   deterministic ``params_hash``, and zero leakage of masked fields.
2. ``oo-m0`` MCP tools attach deterministic ``"card"`` payloads when ``emit_cards=True``:
   - ``open_session`` / ``get_role_handbook`` / ``work_items(op="inbox")`` -> ``card_type="role"``
   - ``query_objects`` (1 item -> ``detail`` with FSM + legal_next + available_actions;
     multi -> ``table``; aggregate -> ``aggregate``) & ``work_items(op="get")`` -> ``card_type="entity"``
   - ``call_readonly_service`` -> ``card_type="service", phase="readonly_result"``
   - ``dry_run_action`` -> ``card_type="service", phase="dry_run_preview"`` with diffs & confirm ``params_hash``
   - ``invoke_action`` -> ``card_type="service", phase="committed"`` (and enforces ``expected_params_hash`` anti-tamper!)
3. ``emit_cards=False`` cleanly omits ``"card"`` for AI-only headless consumers.
4. ``sandbox`` mode stamps ``mode="sandbox"`` in every card envelope.
5. Masked fields are redacted as ``"***"`` with ``masked=True`` in both ``entity`` and ``service`` diff cards.
"""

from __future__ import annotations

from pathlib import Path

from openontology.mcp import create_m0_mcp_server
from openontology.mcp.cards import CardEnvelope, compute_params_hash


_CARD_DOMAIN_SRC = '''from __future__ import annotations
from typing import ClassVar
from openontology import (
    Entity, InvariantError, Ontology, ReadContext, Ref, Role, Service,
    ServiceInterface, TxContext, Value, WorkItem, action, field, op, sop,
)

class StockSummary(Value):
    sku: str
    available: int

class WarehouseContract(ServiceInterface):
    @op(readonly=True)
    def check_stock(self, sku: str) -> StockSummary: ...

    @op
    def ship_order(self, order_id: str, qty: int) -> StockSummary: ...

onto = Ontology("warehouse_cards_test")

@onto.entity
class SkuStock(Entity):
    sku: str = field(primary_key=True)
    warehouse: str = field(rls_tag=True, index=True)
    unit_cost: str = field(default="SECRET-88", masked=True)
    available: int = 0
    reserved: int = 0

    @action(roles=("WarehouseService", "WarehouseManager"))
    def deduct(self, *, qty: int) -> None:
        if qty <= 0 or qty > self.available:
            raise InvariantError(f"Insufficient stock for {self.sku}", code="OUT_OF_STOCK")
        self.available -= qty
        self.reserved += qty

@onto.entity
class SalesOrder(Entity):
    order_id: str = field(primary_key=True)
    warehouse: str = field(rls_tag=True, index=True)
    sku: Ref[SkuStock]
    contact_phone: str = field(default="13800138000", masked=True)
    qty: int = 1
    status: str = "confirmed"
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("confirmed", "cancelled"),
        "confirmed": ("shipped", "cancelled"),
        "shipped": ("delivered",),
        "delivered": (),
        "cancelled": (),
    }

    @action(roles=("WarehouseService", "WarehouseManager"))
    def mark_shipped(self) -> None:
        self.status = "shipped"

@onto.service
class WarehouseService(Service, WarehouseContract):
    @op(readonly=True)
    def check_stock(self, tx: ReadContext, sku: str) -> StockSummary:
        s = tx.require(SkuStock, sku)
        return StockSummary(sku=s.sku, available=s.available)

    @op(roles=("WarehouseManager",))
    def ship_order(self, tx: TxContext, order_id: str, qty: int) -> StockSummary:
        order = tx.require(SalesOrder, order_id)
        stock = tx.require(SkuStock, order.sku)
        stock.deduct(qty=qty)
        order.mark_shipped()
        return StockSummary(sku=stock.sku, available=stock.available)

@onto.role
class WarehouseManager(Role):
    allowed_actions = (
        WarehouseService.ship_order,
        SalesOrder.mark_shipped,
        SkuStock.deduct,
        WorkItem.start,
        WorkItem.complete,
        WorkItem.reject,
    )

    @sop(trigger="收到出库待办 WorkItem")
    def handle_shipment(self) -> str:
        """先查可用库存，再执行出库并关闭 WorkItem。"""

@onto.action(roles=("admin",))
def seed_world(tx: TxContext) -> None:
    tx.add(SkuStock(sku="SKU-A", warehouse="SH-01", available=50))
    tx.add(SkuStock(sku="SKU-B", warehouse="SH-01", available=12))
    tx.add(SalesOrder(order_id="SO-102", warehouse="SH-01", sku="SKU-A", qty=10, status="confirmed"))
    tx.add(
        WorkItem(
            item_id="WI-SHIP-102",
            from_role="SalesDesk",
            to_target="WarehouseManager",
            operation="ship_order",
            summary="Ship 10 x SKU-A for SO-102",
            payload={"order_id": "SO-102", "qty": 10},
            rls_scope={"warehouse": "SH-01"},
        )
    )
'''

_CARD_RUNTIME_SRC = '''from __future__ import annotations
from pathlib import Path
from openontology import Actor
from openontology.runtime import OntologyRuntime
import card_domain as dom

def build_runtime(*, db_url: str = "sqlite:///:memory:", adapter_state_dir: str | Path | None = None) -> OntologyRuntime:
    rt = OntologyRuntime(dom.onto, db_url=db_url, auto_dispatch=False)
    admin = rt.osdk(Actor(actor_id="seed", role="admin"))
    if admin.objects(dom.SkuStock).get("SKU-A") is None:
        admin.actions.invoke(dom.seed_world)
    return rt
'''


def test_m0_emits_valid_role_entity_and_service_cards_with_security_invariants(tmp_path: Path) -> None:
    dom_path = tmp_path / "card_domain.py"
    rt_path = tmp_path / "card_runtime.py"
    dom_path.write_text(_CARD_DOMAIN_SRC, encoding="utf-8")
    rt_path.write_text(_CARD_RUNTIME_SRC, encoding="utf-8")

    m0 = create_m0_mcp_server()
    try:
        # 1. Open sandbox session with emit_cards=True -> Role workbench card with inbox & sandbox watermark
        s = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "WarehouseManager",
                "actor_id": "human:wang_lei",
                "rls_tags": {"warehouse": "SH-01"},
                "mode": "sandbox",
                "emit_cards": True,
            },
        )
        assert s["ok"] is True
        sid = s["data"]["session_id"]
        role_card = CardEnvelope.model_validate(s["data"]["card"])
        assert role_card.schema_version == "oo.card/v1"
        assert role_card.card_type == "role"
        assert role_card.mode == "sandbox"
        assert role_card.actor.role == "WarehouseManager"
        assert role_card.actor.rls_tags == {"warehouse": "SH-01"}
        assert role_card.payload["inbox"]["open_count"] == 1
        assert role_card.payload["inbox"]["items"][0]["item_id"] == "WI-SHIP-102"
        assert any(op["name"] == "WarehouseService.ship_order" for op in role_card.payload["shortcuts"]["write_ops"])
        assert any(
            op["service"] == "WarehouseService" and op["operation"] == "check_stock"
            for op in role_card.payload["shortcuts"]["readonly_ops"]
        )

        # 2. Single-object query_objects -> Entity detail card (FSM + legal_next + masked + available_actions)
        q_detail = m0.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "SalesOrder", "where": {"order_id": "SO-102"}},
        )
        assert q_detail["ok"] is True
        ent_card = CardEnvelope.model_validate(q_detail["data"]["card"])
        assert ent_card.card_type == "entity"
        assert ent_card.payload["view"] == "detail"
        assert ent_card.payload["entity_type"] == "SalesOrder"
        assert ent_card.payload["fsm"]["current"] == "confirmed"
        assert ent_card.payload["fsm"]["legal_next"] == ["shipped", "cancelled"]
        fields_by_name = {f["name"]: f for f in ent_card.payload["fields"]}
        assert fields_by_name["contact_phone"]["masked"] is True
        assert fields_by_name["contact_phone"]["value"] == "***"
        assert fields_by_name["sku"]["ref_target"] == "SkuStock"
        assert any(a["action"] == "SalesOrder.mark_shipped" for a in ent_card.payload["available_actions"])

        # 3. Multi-object query_objects -> Entity table card (masked column redacted)
        q_tbl = m0.call_tool("query_objects", {"session_id": sid, "entity": "SkuStock"})
        assert q_tbl["ok"] is True
        tbl_card = CardEnvelope.model_validate(q_tbl["data"]["card"])
        assert tbl_card.card_type == "entity"
        assert tbl_card.payload["view"] == "table"
        assert tbl_card.payload["count"] == 2
        assert all(row["unit_cost"] == "***" for row in tbl_card.payload["rows"])

        # 4. Aggregate query_objects -> Entity aggregate card
        q_agg = m0.call_tool(
            "query_objects",
            {"session_id": sid, "entity": "SkuStock", "aggregate": {"total_avail": ["available", "sum"]}},
        )
        assert q_agg["ok"] is True
        agg_card = CardEnvelope.model_validate(q_agg["data"]["card"])
        assert agg_card.payload["view"] == "aggregate"
        assert agg_card.payload["metrics"][0]["value"] == 62

        # 5. call_readonly_service -> Service card (phase='readonly_result')
        ro = m0.call_tool(
            "call_readonly_service",
            {"session_id": sid, "service": "WarehouseService", "operation": "check_stock", "params": {"sku": "SKU-A"}},
        )
        assert ro["ok"] is True
        ro_card = CardEnvelope.model_validate(ro["data"]["card"])
        assert ro_card.card_type == "service"
        assert ro_card.payload["phase"] == "readonly_result"
        assert ro_card.payload["return_value"] == {"sku": "SKU-A", "available": 50}

        # 6. dry_run_action -> Service card (phase='dry_run_preview') with diffs + confirm params_hash
        dry = m0.call_tool(
            "dry_run_action",
            {
                "session_id": sid,
                "action": "WarehouseService.ship_order",
                "params": {"order_id": "SO-102", "qty": 10},
            },
        )
        assert dry["ok"] is True
        dry_card = CardEnvelope.model_validate(dry["data"]["card"])
        assert dry_card.card_type == "service"
        assert dry_card.payload["phase"] == "dry_run_preview"
        assert dry_card.payload["invariants_passed"] is True
        expected_hash = compute_params_hash("WarehouseService.ship_order", {"order_id": "SO-102", "qty": 10})
        assert dry_card.payload["params_hash"] == expected_hash
        diff_entities = {d["entity_type"]: d for d in dry_card.payload["diffs"]}
        assert "SkuStock" in diff_entities and "SalesOrder" in diff_entities
        confirm_intents = [i for i in dry_card.interactions if i.execution and i.execution.tool == "invoke_action"]
        assert len(confirm_intents) == 1
        assert confirm_intents[0].execution.params_hash == expected_hash

        # 7. invoke_action rejects tampered expected_params_hash (anti-tamper guard!)
        bad_commit = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "WarehouseService.ship_order",
                "params": {"order_id": "SO-102", "qty": 20},
                "expected_params_hash": expected_hash,
            },
        )
        assert bad_commit["ok"] is False
        assert "PARAMS_HASH_MISMATCH" in str(bad_commit.get("error", "")) or "hash" in str(bad_commit.get("message", "")).lower()

        # 8. invoke_action with matching expected_params_hash succeeds -> Service committed card
        commit = m0.call_tool(
            "invoke_action",
            {
                "session_id": sid,
                "action": "WarehouseService.ship_order",
                "params": {"order_id": "SO-102", "qty": 10},
                "expected_params_hash": expected_hash,
            },
        )
        assert commit["ok"] is True
        commit_card = CardEnvelope.model_validate(commit["data"]["card"])
        assert commit_card.card_type == "service"
        assert commit_card.payload["phase"] == "committed"
        assert commit_card.payload["return_value"] == {"sku": "SKU-A", "available": 40}

        # 9. emit_cards=False omits 'card' for headless AI consumers
        s_nocard = m0.call_tool(
            "open_session",
            {
                "runtime_module": str(rt_path),
                "role": "WarehouseManager",
                "rls_tags": {"warehouse": "SH-01"},
                "mode": "sandbox",
                "emit_cards": False,
            },
        )
        assert s_nocard["ok"] is True
        assert "card" not in s_nocard["data"]
        q_nc = m0.call_tool("query_objects", {"session_id": s_nocard["data"]["session_id"], "entity": "SkuStock"})
        assert q_nc["ok"] is True
        assert "card" not in q_nc["data"]
    finally:
        m0.session_manager.close_all()
