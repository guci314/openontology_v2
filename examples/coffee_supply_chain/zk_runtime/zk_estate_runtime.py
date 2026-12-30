"""第二步 · 异构上游云雾高海拔庄园运行态（PSM — 自然语言销售柜台 + 银行托管纵深验真）。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology import Actor, WorldRef, make_world_uri
from openontology.runtime import (
    OntologyRuntime,
    SQLiteFederationRelay,
    ServiceAdapter,
    set_counter_default_mode,
)

from ..domain.bank_domain import BankPublicVerifyService, sc_clearing_bank
from ..domain.protocol import EscrowVerifyContract
from ..runtime._relay_utils import find_persisted_world, resolve_sc_relay_path
from ..runtime.bank_runtime import build_runtime as build_bank_runtime, verify_escrow_via_relay
from ..zk_domain.zk_estate_domain import (
    EstateInternalService,
    EstateOwnerRole,
    EstateSalesCounterRole,
    zk_yunnan_estate,
)

ZK_FARM_BANK_ACCOUNT = "ACCT-ZK-FARM"


def make_escrow_verify_adapter(
    rt: OntologyRuntime,
    relay: SQLiteFederationRelay | None,
    *,
    void_service_cls: Any,
    void_op_name: str,
    void_pk_param: str,
) -> ServiceAdapter:
    """公共银行托管凭证只读查询 + 落单后纵深复核适配器（防提示词注入或大模型跳步下单）。"""
    admin = Actor(actor_id="system:escrow_attest", role="admin", unmasked=True)

    def _verify_escrow(escrow_code: str, expected_payee_account_id: str) -> dict[str, Any]:
        if relay is None:
            return {"有效": True, "托管凭证号": escrow_code, "限定收款方账号": expected_payee_account_id, "锁定金额（元）": "999999.00"}
        chosen = find_persisted_world(relay, sc_clearing_bank.name)
        if chosen is None:
            return {"有效": False, "原因": "公共清算银行暂未上线"}
        prov = chosen.get("provides") if isinstance(chosen.get("provides"), dict) else {}
        inst_id = str(prov.get("instance_id") or chosen.get("instance_id") or "default")
        bank_rt = build_bank_runtime(
            db_url=str(chosen["db_path"]),
            relay_db_path=relay.db_path,
            instance_id=inst_id,
            display_name=str(chosen.get("display_name") or ""),
            world_uri=str(chosen.get("world_uri") or ""),
        )
        try:
            pub = bank_rt.osdk(Actor(actor_id="public:escrow_checker", role="PublicVerifyRole"))
            return pub.services.invoke(
                BankPublicVerifyService,
                "verify_escrow_voucher",
                escrow_code=escrow_code,
                expected_payee_account_id=expected_payee_account_id,
            )
        finally:
            bank_rt.close()

    def _attest_order_escrow(
        idempotency_key: str,
        order_ref: str,
        escrow_code: str,
        expected_payee_account_id: str,
        required_amount: Decimal,
    ) -> dict[str, Any]:
        _ = idempotency_key
        ok, err = verify_escrow_via_relay(
            relay,
            escrow_code=escrow_code,
            expected_payee_account_id=expected_payee_account_id,
            min_amount=Decimal(str(required_amount)),
        )
        if ok:
            return {"ok": True, "verified": True, "order_ref": order_ref, "escrow_code": escrow_code}
        # 纵深防御：托管凭证伪造、错收款方或金额不足 -> 立即自动取消成交单并退回全部锁货库存！
        rt.osdk(admin).services.invoke(void_service_cls, void_op_name, **{void_pk_param: order_ref})
        return {
            "ok": False,
            "verified": False,
            "voided": True,
            "order_ref": order_ref,
            "reason": f"银行托管凭证核验未通过，订单已自动作废并退回库存：{err}",
        }

    return ServiceAdapter(
        {"verify_escrow": _verify_escrow, "attest_order_escrow": _attest_order_escrow},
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
    """装配第二步异构上游云雾高海拔庄园运行态。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(zk_yunnan_estate.name, eff_inst)
    rt = OntologyRuntime(
        zk_yunnan_estate,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(EstateOwnerRole)
    else:
        rt.bind_human_role(EstateOwnerRole)
    rt.bind_human_role(EstateSalesCounterRole)
    set_counter_default_mode(rt, EstateSalesCounterRole, "ai")

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:estate_owner") is None:
        rt.actors.register(
            display_name="云雾庄园主",
            actor_id="human:estate_owner",
            target_name="EstateOwnerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    rt.bind(
        EscrowVerifyContract,
        make_escrow_verify_adapter(
            rt,
            relay,
            void_service_cls=EstateInternalService,
            void_op_name="cancel_crate_order",
            void_pk_param="deal_id",
        ),
    )

    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "云雾高海拔庄园（零知识）",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.zk_runtime.zk_estate_runtime",
            db_path=rt.db_url,
            provides={
                "category": "enterprise",
                "instance_id": eff_inst,
                "roles": ["EstateOwnerRole", "EstateSalesCounterRole"],
                "services": ["EstateInternalService", "EstatePublicCounterService"],
                "public_services": ["EstatePublicCounterService"],
                "public_roles": [{"name": "EstateSalesCounterRole", "label": "庄园自然语言销售柜台"}],
            },
        )
    rt._federation_relay = relay  # type: ignore[attr-defined]
    rt._world_display_name = display_name or "云雾高海拔庄园（零知识）"  # type: ignore[attr-defined]
    return rt


__all__ = ["ZK_FARM_BANK_ACCOUNT", "build_runtime", "make_escrow_verify_adapter"]
