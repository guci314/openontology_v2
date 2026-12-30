"""第一步 · 中游精品烘焙工厂运行态装配（PSM — 标准供应链交换契约）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology import Actor, InvariantError, WorldRef, make_world_uri
from openontology.runtime import DefiniteRejectError, OntologyRuntime, SQLiteFederationRelay, ServiceAdapter

from ._relay_utils import deliver_to_persisted_world, find_persisted_world, resolve_sc_relay_path
from .bank_runtime import build_runtime as build_bank_runtime, process_bank_relay_inbox, verify_escrow_via_relay
from .farm_runtime import (
    build_runtime as build_farm_runtime,
    process_farm_relay_inbox,
    query_farm_catalog_via_relay,
)
from ..domain.protocol import BankClearingContract, BuyerLogisticsContract, SupplierTradeContract
from ..domain.roastery_domain import (
    RoasteryOpsService,
    RoasteryPlannerRole,
    RoasteryPublicCatalogService,
    RoasteryPublicCounterRole,
    RoasteryStock,
    sc_coffee_roastery,
)

ROASTERY_BANK_ACCOUNT = "ACCT-ROAST"


def process_roastery_relay_inbox(rt: OntologyRuntime, relay: SQLiteFederationRelay) -> int:
    """排空发往烘焙工厂的跨世界消息：上游发货 ASN、下游采购单、下游签收确认。"""
    admin = Actor(actor_id="system:roastery_relay", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    handled = 0
    candidate_uris = {rt.world_uri, make_world_uri(sc_coffee_roastery.name, "default")}
    for target_uri in sorted(candidate_uris):
        for msg in relay.pending_messages_for(target_uri):
            def _handle(payload: dict[str, Any], op_name: str = msg.operation) -> dict[str, Any]:
                try:
                    if op_name == "notify_shipment_dispatched":
                        res = sdk.services.invoke(
                            RoasteryOpsService,
                            "mark_green_po_in_transit",
                            po_id=str(payload["buyer_po_id"]),
                            shipment_id=str(payload["shipment_id"]),
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "submit_purchase_order":
                        sku = str(payload["sku_code"])
                        qty = Decimal(str(payload["quantity_kg"]))
                        escrow_code = str(payload.get("escrow_code") or "")
                        fin = sdk.objects(RoasteryStock).get(sku)
                        if fin is None or fin.item_kind != "ROASTED":
                            raise DefiniteRejectError(f"烘焙厂无此熟豆编码：{sku}", code="SKU_NOT_FOUND")
                        expected_amt = (qty * fin.unit_price_per_kg).quantize(Decimal("0.01"))
                        ok_esc, esc_err = verify_escrow_via_relay(
                            relay,
                            escrow_code=escrow_code,
                            expected_payee_account_id=ROASTERY_BANK_ACCOUNT,
                            min_amount=expected_amt,
                        )
                        if not ok_esc:
                            raise DefiniteRejectError(esc_err, code="ESCROW_VERIFICATION_FAILED")
                        res = sdk.services.invoke(
                            RoasteryOpsService,
                            "accept_retailer_order",
                            buyer_org=str(payload["buyer_org"]),
                            buyer_po_id=str(payload["buyer_po_id"]),
                            sku_code=sku,
                            quantity_kg=qty,
                            escrow_code=escrow_code,
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "acknowledge_goods_receipt":
                        res = sdk.services.invoke(
                            RoasteryOpsService,
                            "settle_retailer_receipt",
                            so_id=str(payload["seller_so_id"]),
                            accepted_kg=Decimal(str(payload["accepted_kg"])),
                        ).return_value
                        return {"ok": True, **res}
                except InvariantError as exc:
                    raise DefiniteRejectError(str(exc), code=exc.code) from exc

                raise DefiniteRejectError(f"烘焙厂不支持的操作：{op_name!r}", code="UNKNOWN_ROASTERY_OP")

            relay.deliver_message(msg.message_id, handler=_handle)
            handled += 1
    return handled


def _make_supplier_trade_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    admin = Actor(actor_id="system:roastery_trade", role="admin", unmasked=True)

    def _query_public_catalog(sku_code: str = "") -> list[dict[str, Any]]:
        return query_farm_catalog_via_relay(relay, sku_code=sku_code)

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
                RoasteryOpsService, "mark_green_po_confirmed", po_id=buyer_po_id, supplier_so_id=f"LOCAL-{buyer_po_id}"
            )
            return {"ok": True, "local_only": True}
        farm_row = find_persisted_world(relay, "sc_bean_farm")
        target_uri = str(farm_row["world_uri"]) if farm_row is not None else make_world_uri("sc_bean_farm", "default")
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
        deliver_to_persisted_world(relay, "sc_bean_farm", build_farm_runtime, process_farm_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        if final_msg is not None and final_msg.status == "delivered":
            so_id = str((final_msg.response or {}).get("庄园销售单号") or "")
            rt.osdk(admin).services.invoke(
                RoasteryOpsService, "mark_green_po_confirmed", po_id=buyer_po_id, supplier_so_id=so_id
            )
            return {"ok": True, "status": "confirmed", "supplier_so_id": so_id}
        if final_msg is not None and final_msg.status == "definite_reject":
            relay.mark_compensated(msg.message_id, note=f"farm_rejected:{final_msg.error_message}")
            rt.osdk(admin).services.invoke(
                RoasteryOpsService,
                "mark_green_po_rejected",
                po_id=buyer_po_id,
                reason=final_msg.error_message or "庄园明确拒单",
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
        farm_row = find_persisted_world(relay, "sc_bean_farm")
        target_uri = str(farm_row["world_uri"]) if farm_row is not None else make_world_uri("sc_bean_farm", "default")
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
        deliver_to_persisted_world(relay, "sc_bean_farm", build_farm_runtime, process_farm_relay_inbox)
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
            return {"ok": True, "local_only": True}
        ret_row = find_persisted_world(relay, "sc_coffee_retailer")
        target_uri = (
            str(ret_row["world_uri"]) if ret_row is not None else make_world_uri("sc_coffee_retailer", "default")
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
        from .retailer_runtime import build_runtime as build_retailer_runtime, process_retailer_relay_inbox

        deliver_to_persisted_world(relay, "sc_coffee_retailer", build_retailer_runtime, process_retailer_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {"ok": bool(final_msg is not None and final_msg.status == "delivered"), "relay_message_id": msg.message_id}

    return ServiceAdapter(
        {"notify_shipment_dispatched": _notify_shipment_dispatched},
        federated_relay_bound=(relay is not None),
    )


def make_bank_clearing_adapter(rt: OntologyRuntime, relay: SQLiteFederationRelay | None) -> ServiceAdapter:
    """通用公共清算银行中继适配器（供烘焙厂与门店复用，仅在最终放款清分时携带 amount 供总控台统计）。"""

    def _bank_uri() -> str:
        assert relay is not None
        row = find_persisted_world(relay, "sc_clearing_bank")
        return str(row["world_uri"]) if row is not None else make_world_uri("sc_clearing_bank", "default")

    def _lock_escrow_voucher(
        idempotency_key: str,
        payer_account_id: str,
        payee_account_id: str,
        amount: Decimal,
        reference_no: str,
        escrow_code: str = "",
    ) -> dict[str, Any]:
        if relay is None:
            return {"ok": True, "local_only": True, "escrow_code": escrow_code}
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=_bank_uri(),
            interface_name="BankClearingContract",
            operation="lock_escrow_voucher",
            payload={
                "payer_account_id": payer_account_id,
                "payee_account_id": payee_account_id,
                "lock_amount": str(amount),
                "reference_no": reference_no,
                "escrow_code": escrow_code,
            },
        )
        deliver_to_persisted_world(relay, "sc_clearing_bank", build_bank_runtime, process_bank_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {"ok": bool(final_msg and final_msg.status == "delivered"), "response": final_msg.response if final_msg else {}}

    def _release_escrow_voucher(
        idempotency_key: str,
        escrow_code: str,
        release_amount: Decimal,
        delivery_proof: str,
    ) -> dict[str, Any]:
        if relay is None:
            return {"ok": True, "local_only": True}
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=_bank_uri(),
            interface_name="BankClearingContract",
            operation="release_escrow_voucher",
            payload={
                "escrow_code": escrow_code,
                "amount": str(release_amount),
                "flow_direction": "push",
                "delivery_proof": delivery_proof,
            },
        )
        deliver_to_persisted_world(relay, "sc_clearing_bank", build_bank_runtime, process_bank_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {"ok": bool(final_msg and final_msg.status == "delivered"), "response": final_msg.response if final_msg else {}}

    def _refund_escrow_voucher(
        idempotency_key: str,
        escrow_code: str,
        reason: str,
    ) -> dict[str, Any]:
        if relay is None:
            return {"ok": True, "local_only": True}
        msg, _dup = relay.send_service_message(
            idempotency_key=f"{rt.world_ref.instance_id}:{idempotency_key}",
            from_world_uri=rt.world_uri,
            to_world_uri=_bank_uri(),
            interface_name="BankClearingContract",
            operation="refund_escrow_voucher",
            payload={"escrow_code": escrow_code, "reason": reason},
        )
        deliver_to_persisted_world(relay, "sc_clearing_bank", build_bank_runtime, process_bank_relay_inbox)
        final_msg = relay.get_message(msg.message_id)
        return {"ok": bool(final_msg and final_msg.status == "delivered"), "response": final_msg.response if final_msg else {}}

    return ServiceAdapter(
        {
            "lock_escrow_voucher": _lock_escrow_voucher,
            "release_escrow_voucher": _release_escrow_voucher,
            "refund_escrow_voucher": _refund_escrow_voucher,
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
    """装配中游精品烘焙工厂运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(sc_coffee_roastery.name, eff_inst)
    rt = OntologyRuntime(
        sc_coffee_roastery,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(RoasteryPlannerRole)
    else:
        rt.bind_human_role(RoasteryPlannerRole)
    rt.bind_human_role(RoasteryPublicCounterRole)

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:roastery_planner") is None:
        rt.actors.register(
            display_name="默认烘焙主管",
            actor_id="human:roastery_planner",
            target_name="RoasteryPlannerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(SupplierTradeContract, _make_supplier_trade_adapter(rt, relay))
    rt.bind(BuyerLogisticsContract, _make_buyer_logistics_adapter(rt, relay))
    rt.bind(BankClearingContract, make_bank_clearing_adapter(rt, relay))

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "精品烘焙工厂",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.runtime.roastery_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["RoasteryPlannerRole", "RoasteryPublicCounterRole"],
                "services": ["RoasteryOpsService", "RoasteryPublicCatalogService"],
                "public_services": ["RoasteryPublicCatalogService"],
                "public_roles": [{"name": "RoasteryPublicCounterRole", "label": "烘焙厂对外销售柜台"}],
            },
        )
        process_roastery_relay_inbox(rt, relay)
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


def query_roastery_catalog_via_relay(relay: SQLiteFederationRelay | None, sku_code: str = "") -> list[dict[str, Any]]:
    if relay is None:
        return []
    chosen = find_persisted_world(relay, sc_coffee_roastery.name)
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
        pub = rt.osdk(Actor(actor_id="public:catalog_reader", role="RoasteryPublicCounterRole"))
        rows = pub.services.invoke(RoasteryPublicCatalogService, "list_public_catalog")
        if sku_code:
            return [r for r in rows if r.get("标准编码") == sku_code]
        return rows
    finally:
        rt.close()


__all__ = [
    "ROASTERY_BANK_ACCOUNT",
    "build_runtime",
    "make_bank_clearing_adapter",
    "process_roastery_relay_inbox",
    "query_roastery_catalog_via_relay",
]
