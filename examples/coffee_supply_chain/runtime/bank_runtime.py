"""公共清算银行运行态装配（PSM）—— 支持第一步标准清算与第二步零知识托管核验。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from openontology import Actor, InvariantError, WorldRef, make_world_uri
from openontology.runtime import DefiniteRejectError, OntologyRuntime, SQLiteFederationRelay

from ._relay_utils import resolve_sc_relay_path
from ..domain.bank_domain import (
    BankPublicVerifyService,
    BankTreasuryService,
    ClearingOfficerRole,
    PublicVerifyRole,
    sc_clearing_bank,
)


def process_bank_relay_inbox(rt: OntologyRuntime, relay: SQLiteFederationRelay) -> int:
    """排空并幂等处理发往公共清算银行的跨世界锁资、放款与退资清算指令。"""
    admin = Actor(actor_id="system:bank_relay", role="admin", unmasked=True)
    sdk = rt.osdk(admin)
    handled = 0
    candidate_uris = {rt.world_uri, make_world_uri(sc_clearing_bank.name, "default")}
    for target_uri in sorted(candidate_uris):
        for msg in relay.pending_messages_for(target_uri):
            def _handle(payload: dict[str, Any], op_name: str = msg.operation, idem: str = msg.idempotency_key) -> dict[str, Any]:
                try:
                    if op_name == "lock_escrow_voucher":
                        amt_raw = payload.get("lock_amount") or payload.get("amount")
                        res = sdk.services.invoke(
                            BankTreasuryService,
                            "lock_escrow",
                            payer_account_id=str(payload["payer_account_id"]),
                            payee_account_id=str(payload["payee_account_id"]),
                            amount=Decimal(str(amt_raw)),
                            reference_no=str(payload["reference_no"]),
                            escrow_code=str(payload.get("escrow_code") or ""),
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "release_escrow_voucher":
                        res = sdk.services.invoke(
                            BankTreasuryService,
                            "release_escrow",
                            escrow_code=str(payload["escrow_code"]),
                            release_amount=Decimal(str(payload["amount"])),
                            delivery_proof=str(payload["delivery_proof"]),
                            idempotency_key=idem,
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "refund_escrow_voucher":
                        res = sdk.services.invoke(
                            BankTreasuryService,
                            "refund_escrow",
                            escrow_code=str(payload["escrow_code"]),
                            reason=str(payload.get("reason") or "交易取消退回"),
                        ).return_value
                        return {"ok": True, **res}

                    if op_name == "verify_escrow_voucher":
                        res = sdk.services.invoke(
                            BankPublicVerifyService,
                            "verify_escrow_voucher",
                            escrow_code=str(payload["escrow_code"]),
                            expected_payee_account_id=str(payload.get("expected_payee_account_id") or ""),
                        )
                        return {"ok": bool(res.get("有效")), **res}
                except InvariantError as exc:
                    raise DefiniteRejectError(str(exc), code=exc.code) from exc

                raise DefiniteRejectError(f"银行不支持的操作：{op_name!r}", code="UNKNOWN_BANK_OP")

            relay.deliver_message(msg.message_id, handler=_handle)
            handled += 1
    return handled


def verify_escrow_via_relay(
    relay: SQLiteFederationRelay | None,
    *,
    escrow_code: str,
    expected_payee_account_id: str,
    min_amount: Decimal,
) -> tuple[bool, str]:
    """卖方经共享中继向公共清算银行公开接口核验买方托管凭证真伪、收款方与额度（零账户余额泄露）。"""
    if relay is None:
        return True, ""
    from ._relay_utils import find_persisted_world

    chosen = find_persisted_world(relay, sc_clearing_bank.name)
    if chosen is None:
        return False, "虚拟社会尚未上线公共清算银行，无法核验担保托管凭证"
    prov = chosen.get("provides") if isinstance(chosen.get("provides"), dict) else {}
    inst_id = str(prov.get("instance_id") or chosen.get("instance_id") or "default")
    bank_rt = build_runtime(
        db_url=str(chosen["db_path"]),
        relay_db_path=relay.db_path,
        instance_id=inst_id,
        display_name=str(chosen.get("display_name") or ""),
        world_uri=str(chosen.get("world_uri") or ""),
    )
    try:
        pub = bank_rt.osdk(Actor(actor_id="public:escrow_verifier", role="PublicVerifyRole"))
        res = pub.services.invoke(
            BankPublicVerifyService,
            "verify_escrow_voucher",
            escrow_code=escrow_code,
            expected_payee_account_id=expected_payee_account_id,
        )
        if not res.get("有效"):
            return False, str(res.get("原因") or f"托管凭证 {escrow_code} 无效或非锁资状态")
        locked = Decimal(str(res.get("锁定金额（元）") or "0"))
        if locked < min_amount:
            return False, f"托管凭证 {escrow_code} 锁定金额 {locked:.2f} 元不足覆盖订单总额 {min_amount:.2f} 元"
        return True, ""
    finally:
        bank_rt.close()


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
    """装配供应链公共清算银行运行态（支持独立持久化、虚拟社会注册与中继清分）。"""
    eff_inst = str(instance_id or "default").strip() or "default"
    eff_uri = str(world_uri or "").strip() or make_world_uri(sc_clearing_bank.name, eff_inst)
    rt = OntologyRuntime(
        sc_clearing_bank,
        db_url=db_url or brain_db_url,
        auto_dispatch=True,
        world_uri=eff_uri,
    )
    if autonomous_roles:
        rt.bind_role(ClearingOfficerRole)
    else:
        rt.bind_human_role(ClearingOfficerRole)
    rt.bind_human_role(PublicVerifyRole)

    admin = Actor(actor_id="system:bootstrap", role="admin")
    if rt.actors.get("human:clearing_officer") is None:
        rt.actors.register(
            display_name="默认清算专员",
            actor_id="human:clearing_officer",
            target_name="ClearingOfficerRole",
            target_kind="role",
            rls_tags={},
            by_actor=admin,
        )

    rel_path = resolve_sc_relay_path(relay_db_path=relay_db_path, adapter_state_dir=adapter_state_dir)
    relay = SQLiteFederationRelay(rel_path) if rel_path is not None else None
    if relay is not None:
        relay.register_world(
            WorldRef(
                world_uri=rt.world_uri,
                display_name=display_name or "供应链公共清算银行",
                kind="ontology",
            ),
            runtime_module="examples.coffee_supply_chain.runtime.bank_runtime",
            db_path=rt.db_url,
            provides={
                "category": "institution",
                "instance_id": eff_inst,
                "roles": ["ClearingOfficerRole", "PublicVerifyRole"],
                "services": ["BankTreasuryService", "BankPublicVerifyService"],
                "public_services": ["BankPublicVerifyService"],
                "public_roles": [{"name": "PublicVerifyRole", "label": "托管核验柜台"}],
            },
        )
        process_bank_relay_inbox(rt, relay)
    rt._federation_relay = relay  # type: ignore[attr-defined]
    return rt


__all__ = ["build_runtime", "process_bank_relay_inbox", "verify_escrow_via_relay"]
