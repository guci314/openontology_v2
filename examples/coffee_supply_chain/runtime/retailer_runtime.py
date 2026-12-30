"""第一步 · 下游精品咖啡门店运行态装配（PSM — 标准供应链交换契约）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology import Actor, InvariantError, WorldRef, make_world_uri
from openontology.runtime import DefiniteRejectError, OntologyRuntime, SQLiteFederationRelay, ServiceAdapter

from ._relay_utils import deliver_to_persisted_world, find_persisted_world, resolve_sc_relay_path
from ..domain.protocol import BankClearingContract, SupplierTradeContract
from ..domain.retailer_domain import RetailBuyerRole, RetailerSupplyService, sc_coffee_retailer
from .roastery_runtime import (
    build_runtime as build_roastery_runtime,
    make_bank_clearing_adapter,
    process_roastery_relay_inbox,
    query_roastery_catalog_via_relay,
)

RETAILER_BANK_ACCOUNT = "ACCT-CAFE"


def process_retailer_relay_inbox(rt: OntologyRuntime, relay: SQLiteFederationRelay) -> int:
    """排空发往门店的标准发货通知（ASN）。"""
    admin = Actor(actor_id="system:retailer_relay", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    handled = 0
    candidate_uris = {rt.world_uri, make_world_uri(sc_coffee_retailer.name, "default")}
    for target_uri in sorted(candidate_uris):
        for msg in relay.pending_messages_for(target_uri):
            def _handle(payload: dict[str, Any], op_name: str = msg.operation) -> dict[str, Any]:
                try:
                    if op_name == "notify_shipment_dispatched":
                        res = sdk.services.invoke(
                            RetailerSupplyService,
                            "mark_po_in_transit",
                            po_id=str(payload["buyer_po_id"]),
                            shipment_id=str(payload["shipment_id"]),
                        ).return_value
                        return {"ok": True, **res}
                except InvariantError as exc:
                    raise DefiniteRejectError(str(exc), code=exc.code) from exc

                raise DefiniteRejectError(f"门店不支持的操作：{op_name!r}", code="UNKNOWN_RETAILER_OP")

            relay.deliver_message(msg.message_id, handler=_handle)
            handled += 1
    return handled


def _make_roastery_trade_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    admin = Actor(actor_id="system:retailer_trade", role="admin", unmasked=True)

    def _query_public_catalog(sku_code: str = "") -> list[dict[str, Any]]:
        return query_roastery_catalog_via_relay(relay, sku_code=sku_code)

    def _submit_purchase_order(
        idempotency_key: str,
        buyer_org: str,
        buyer_po_id: str,
        sku_code: str,
        quantity_kg: Decimal,
        escrow_code: str,
    ) -> dict[str, Any]:
        if relay is None:
            rt.osdk(admin).services.invoke(
                RetailerSupplyService, "mark_po_confirmed", po_id=buyer_po_id, supplier_so_id=f"LOCAL-{buyer_po_id}"
            )
            return {"ok": True, "local_only": True}
        r_row = find_persisted_world(relay, "sc_coffee_roastery")
        target_uri = (
            str(r_row["world_uri"]) if r_row is not None else make_world_uri("sc_coffee_roastery", "default")
        )
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=target_uri,
            interface_name="SupplierTradeContract",
            operation="submit_purchase_order",
            payload={
                "buyer_org": buyer_org,
                "buyer_po_id": buyer_po_id,
                "sku_code": sku_code,
                "quantity_kg": str(quantity_kg),
                "escrow_code": escrow_code,
            },
        )
        deliver_to_persisted_world(relay, "sc_coffee_roastery", build_roastery_runtime, process_roastery_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        if final_msg is not None and final_msg.status == "delivered":
            so_id = str((final_msg.response or {}).get("烘焙厂销售单号") or "")
            rt.osdk(admin).services.invoke(
                RetailerSupplyService, "mark_po_confirmed", po_id=buyer_po_id, supplier_so_id=so_id
            )
            return {"ok": True, "status": "confirmed", "supplier_so_id": so_id}
        if final_msg is not None and final_msg.status == "definite_reject":
            relay.mark_compensated(msg.message_id, note=f"roastery_rejected:{final_msg.error_message}")
            rt.osdk(admin).services.invoke(
                RetailerSupplyService,
                "mark_po_rejected",
                po_id=buyer_po_id,
                reason=final_msg.error_message or "烘焙厂明确拒单",
            )
            return {"ok": False, "rejected": True, "reason": final_msg.error_message}
        return {"ok": False, "status": final_msg.status if final_msg is not None else "pending"}

    def _acknowledge_goods_receipt(
        idempotency_key: str,
        buyer_org: str,
        seller_so_id: str,
        shipment_id: str,
        accepted_kg: Decimal,
        rejected_kg: Decimal = Decimal("0.00"),
    ) -> dict[str, Any]:
        if relay is None:
            return {"ok": True, "local_only": True}
        r_row = find_persisted_world(relay, "sc_coffee_roastery")
        target_uri = (
            str(r_row["world_uri"]) if r_row is not None else make_world_uri("sc_coffee_roastery", "default")
        )
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=target_uri,
            interface_name="SupplierTradeContract",
            operation="acknowledge_goods_receipt",
            payload={
                "buyer_org": buyer_org,
                "seller_so_id": seller_so_id,
                "shipment_id": shipment_id,
                "accepted_kg": str(accepted_kg),
                "rejected_kg": str(rejected_kg),
            },
        )
        deliver_to_persisted_world(relay, "sc_coffee_roastery", build_roastery_runtime, process_roastery_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {"ok": bool(final_msg is not None and final_msg.status == "delivered"), "relay_message_id": msg.message_id}

    return ServiceAdapter(
        {
            "query_public_catalog": _query_public_catalog,
            "submit_purchase_order": _submit_purchase_order,
            "acknowledge_goods_receipt": _acknowledge_goods_receipt,
        },
        federated_relay_bound=(relay is not None),
    )


def build_runtime(
    brain_db_url: str = "sqlite:///:memory:",
    *,
    db_url: str | None = None,
    adapter_state_dir: str | Path | None = None,
    relay_db_path: str | Path | None = None,
    instance_id: str = "default",
    display_name: str = "",
    world_uri: str = "",
    autonomous_roles: bool = False,
) -> OntologyRuntime:
    """装配下游精品咖啡门店运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(sc_coffee_retailer.name, eff_inst)
    rt = OntologyRuntime(
        sc_coffee_retailer,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(RetailBuyerRole)
    else:
        rt.bind_human_role(RetailBuyerRole)

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:retail_buyer") is None:
        rt.actors.register(
            display_name="默认门店采购店长",
            actor_id="human:retail_buyer",
            target_name="RetailBuyerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(SupplierTradeContract, _make_roastery_trade_adapter(rt, relay))
    rt.bind(BankClearingContract, make_bank_clearing_adapter(rt, relay))

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "巷口咖啡馆（供应链门店）",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.runtime.retailer_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["RetailBuyerRole"],
                "services": ["RetailerSupplyService"],
            },
        )
        process_retailer_relay_inbox(rt, relay)
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


__all__ = ["RETAILER_BANK_ACCOUNT", "build_runtime", "process_retailer_relay_inbox"]
