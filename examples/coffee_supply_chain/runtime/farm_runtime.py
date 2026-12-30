"""第一步 · 上游云南生豆庄园运行态装配（PSM — 标准供应链交换契约）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology import Actor, InvariantError, WorldRef, make_world_uri
from openontology.runtime import DefiniteRejectError, OntologyRuntime, SQLiteFederationRelay, ServiceAdapter

from ._relay_utils import deliver_to_persisted_world, find_persisted_world, resolve_sc_relay_path
from .bank_runtime import verify_escrow_via_relay
from ..domain.farm_domain import (
    FarmManagerRole,
    FarmOperationsService,
    FarmPublicCatalogService,
    FarmPublicCounterRole,
    GreenBeanLot,
    sc_bean_farm,
)
from ..domain.protocol import BuyerLogisticsContract

FARM_BANK_ACCOUNT = "ACCT-FARM"


def process_farm_relay_inbox(rt: OntologyRuntime, relay: SQLiteFederationRelay) -> int:
    """排空发往云南生豆庄园的标准采购单与签收确认消息。"""
    admin = Actor(actor_id="system:farm_relay", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    handled = 0
    candidate_uris = {rt.world_uri, make_world_uri(sc_bean_farm.name, "default")}
    for target_uri in sorted(candidate_uris):
        for msg in relay.pending_messages_for(target_uri):
            def _handle(payload: dict[str, Any], op_name: str = msg.operation) -> dict[str, Any]:
                try:
                    if op_name == "submit_purchase_order":
                        sku = str(payload["sku_code"])
                        qty = Decimal(str(payload["quantity_kg"]))
                        escrow_code = str(payload.get("escrow_code") or "")
                        lot = sdk.objects(GreenBeanLot).get(sku)
                        if lot is None:
                            raise DefiniteRejectError(f"庄园无此生豆编码：{sku}", code="SKU_NOT_FOUND")
                        expected_amt = (qty * lot.unit_price_per_kg).quantize(Decimal("0.01"))
                        ok_esc, esc_err = verify_escrow_via_relay(
                            relay,
                            escrow_code=escrow_code,
                            expected_payee_account_id=FARM_BANK_ACCOUNT,
                            min_amount=expected_amt,
                        )
                        if not ok_esc:
                            raise DefiniteRejectError(esc_err, code="ESCROW_VERIFICATION_FAILED")
                        res = sdk.services.invoke(
                            FarmOperationsService,
                            "accept_purchase_order",
                            buyer_org=str(payload["buyer_org"]),
                            buyer_po_id=str(payload["buyer_po_id"]),
                            sku_code=sku,
                            quantity_kg=qty,
                            escrow_code=escrow_code,
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "acknowledge_goods_receipt":
                        res = sdk.services.invoke(
                            FarmOperationsService,
                            "confirm_buyer_receipt",
                            shipment_id=str(payload["shipment_id"]),
                            accepted_kg=Decimal(str(payload["accepted_kg"])),
                        ).return_value
                        return {"ok": True, **res}
                except InvariantError as exc:
                    raise DefiniteRejectError(str(exc), code=exc.code) from exc

                raise DefiniteRejectError(f"庄园不支持的标准贸易操作：{op_name!r}", code="UNKNOWN_FARM_OP")

            relay.deliver_message(msg.message_id, handler=_handle)
            handled += 1
    return handled


def _make_buyer_logistics_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    def _notify_shipment_dispatched(
        idempotency_key: str,
        seller_org: str,
        buyer_po_id: str,
        seller_so_id: str,
        shipment_id: str,
        sku_code: str,
        shipped_kg: Decimal,
    ) -> dict[str, Any]:
        if relay is None:
            return {"ok": True, "local_only": True, "shipment_id": shipment_id}
        roaster_row = find_persisted_world(relay, "sc_coffee_roastery")
        target_uri = (
            str(roaster_row["world_uri"])
            if roaster_row is not None
            else make_world_uri("sc_coffee_roastery", "default")
        )
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=target_uri,
            interface_name="BuyerLogisticsContract",
            operation="notify_shipment_dispatched",
            payload={
                "seller_org": seller_org,
                "buyer_po_id": buyer_po_id,
                "seller_so_id": seller_so_id,
                "shipment_id": shipment_id,
                "sku_code": sku_code,
                "shipped_kg": str(shipped_kg),
            },
        )
        from .roastery_runtime import build_runtime as build_roastery_runtime, process_roastery_relay_inbox

        deliver_to_persisted_world(relay, "sc_coffee_roastery", build_roastery_runtime, process_roastery_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {
            "ok": bool(final_msg is not None and final_msg.status == "delivered"),
            "relay_message_id": msg.message_id,
            "status": final_msg.status if final_msg is not None else "pending",
        }

    return ServiceAdapter(
        {"notify_shipment_dispatched": _notify_shipment_dispatched},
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
    """装配上游云南生豆庄园运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(sc_bean_farm.name, eff_inst)
    rt = OntologyRuntime(
        sc_bean_farm,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(FarmManagerRole)
    else:
        rt.bind_human_role(FarmManagerRole)
    rt.bind_human_role(FarmPublicCounterRole)

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:farm_manager") is None:
        rt.actors.register(
            display_name="默认庄园经理",
            actor_id="human:farm_manager",
            target_name="FarmManagerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(BuyerLogisticsContract, _make_buyer_logistics_adapter(rt, relay))

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "云南生豆庄园",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.runtime.farm_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["FarmManagerRole", "FarmPublicCounterRole"],
                "services": ["FarmOperationsService", "FarmPublicCatalogService"],
                "public_services": ["FarmPublicCatalogService"],
                "public_roles": [{"name": "FarmPublicCounterRole", "label": "庄园对外接单柜台"}],
            },
        )
        process_farm_relay_inbox(rt, relay)
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


def query_farm_catalog_via_relay(relay: SQLiteFederationRelay | None, sku_code: str = "") -> list[dict[str, Any]]:
    if relay is None:
        return []
    chosen = find_persisted_world(relay, sc_bean_farm.name)
    if chosen is None:
        return []
    prov = chosen.get("provides") if isinstance(chosen.get("provides"), dict) else {}
    inst_id = str(prov.get("instance_id") or chosen.get("instance_id") or "default")
    rt = build_runtime(
        db_url=str(chosen["db_path"]),
        relay_db_path=relay.db_path,
        instance_id=inst_id,
        display_name=str(chosen.get("display_name") or ""),
        world_uri=str(chosen.get("world_uri") or ""),
    )
    try:
        pub = rt.osdk(Actor(actor_id="public:catalog_reader", role="FarmPublicCounterRole"))
        rows = pub.services.invoke(FarmPublicCatalogService, "list_public_catalog")
        if sku_code:
            return [r for r in rows if r.get("标准编码") == sku_code]
        return rows
    finally:
        rt.close()


__all__ = ["FARM_BANK_ACCOUNT", "build_runtime", "process_farm_relay_inbox", "query_farm_catalog_via_relay"]
