"""RFC-0006 Phase 3 Test Suite: Standard Protocol Pack Registry + 5-Node Competitive Market Arena.

Exercises:
1. ``ProtocolPackRegistry``, ``SemVer``, ``check_protocol_evolution`` breaking-change gate,
   and ``verify_ecosystem`` downstream sweep.
2. Built-in reusable standard packs (``proto-exchange``, ``proto-custody``, ``proto-clearing``,
   ``proto-attestation``) via ``default_protocol_registry()``.
3. 5-Node Autonomous Competitive Virtual Market (``buyer_co`` x ``seller_honest`` x
   ``seller_shark`` x ``carrier_co`` x ``clearing_bank``) across 3 consecutive persistent
   periods with an exogenous transit-damage shock + attested ``PhysicalLossCertificate`` +
   carrier indemnity + cumulative L0 Physics Conservation.
4. Bilevel Mechanism Design catching a bait-and-switch / no-shipment escrow-draining
   ``seller_shark`` under a flawed escrow mechanism, then eliminating arbitrage completely
   when delivery-proof + awarded-price locks are enforced.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, ClassVar, Mapping

import pytest

from openontology import (
    Actor,
    Entity,
    InvariantError,
    Money,
    Ontology,
    ReadContext,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    field,
    op,
    sop,
    webhook,
)
from openontology.federation import (
    PROTO_ATTESTATION_V1,
    PROTO_CLEARING_V1,
    PROTO_CUSTODY_V1,
    PROTO_EXCHANGE_V1,
    BilateralCommitmentView,
    CashPosition,
    ClearingHouseProtocol,
    ClearingTransferDTO,
    CustodyCarrierProtocol,
    CustodyDisputeAgent,
    CustodyHandoffDTO,
    CustodyRecord,
    EscrowLockDTO,
    ExchangeCommitmentDTO,
    ExchangeCounterpartyProtocol,
    ExchangeNegotiationAgent,
    ExchangeQuoteDTO,
    ExogenousShock,
    FederationNode,
    FederationTrustPolicy,
    InProcessFederationBus,
    MarketParticipant,
    MultiFirmMarketArena,
    NodePhysicsSnapshot,
    PeriodExecutionOutcome,
    PhysicalLossCertificate,
    ProtocolPackRegistry,
    ProtocolPackSpec,
    SemVer,
    check_protocol_evolution,
    compute_hhi,
    default_protocol_registry,
)
from openontology.runtime import OntologyRuntime


# =====================================================================
# 1. Protocol Pack Registry, SemVer Breaking-Change Gate & Ecosystem Sweep
# =====================================================================
def test_protocol_registry_semver_evolution_breaking_gate_and_ecosystem_sweep() -> None:
    class V1Api(ServiceInterface):
        @op
        def submit(self, ref_id: str, amount: Decimal) -> dict[str, Any]: ...

        @op(readonly=True)
        def status(self, ref_id: str) -> dict[str, Any]: ...

    class V1_1Api(ServiceInterface):
        """Strictly additive evolution: new optional param + brand-new op."""

        @op
        def submit(self, ref_id: str, amount: Decimal, memo: str = "") -> dict[str, Any]: ...

        @op(readonly=True)
        def status(self, ref_id: str) -> dict[str, Any]: ...

        @op(readonly=True)
        def history(self, ref_id: str) -> list[dict[str, Any]]: ...

    V1_1Api.__name__ = "V1Api"

    class V1_2BreakingApi(ServiceInterface):
        """Breaking changes: added required param + flipped readonly flag + removed op."""

        @op
        def submit(self, ref_id: str, amount: Decimal, mandatory_tax_code: str) -> dict[str, Any]: ...

        @op  # flipped readonly=True -> False!
        def status(self, ref_id: str) -> dict[str, Any]: ...

    V1_2BreakingApi.__name__ = "V1Api"

    pack_1_0 = ProtocolPackSpec(protocol_id="proto-demo", version="1.0.0", service_interfaces=(V1Api,))
    pack_1_1 = ProtocolPackSpec(protocol_id="proto-demo", version="1.1.0", service_interfaces=(V1_1Api,))
    pack_1_2_bad = ProtocolPackSpec(protocol_id="proto-demo", version="1.2.0", service_interfaces=(V1_2BreakingApi,))
    pack_2_0_ok = ProtocolPackSpec(protocol_id="proto-demo", version="2.0.0", service_interfaces=(V1_2BreakingApi,))

    reg = ProtocolPackRegistry()
    assert reg.register(pack_1_0, tags=("demo",)) is None

    # Additive 1.0.0 -> 1.1.0 succeeds cleanly
    add_rep = reg.register(pack_1_1, tags=("demo",))
    assert add_rep is not None and add_rep.compatible is True
    assert not add_rep.requires_major_bump
    assert any("Added optional parameter" in c for c in add_rep.additive_changes)
    assert any("Added operation V1Api.history" in c for c in add_rep.additive_changes)
    assert reg.get("proto-demo").version == "1.1.0"

    # Breaking changes inside minor bump 1.1.0 -> 1.2.0 MUST be rejected!
    evo_bad = check_protocol_evolution(pack_1_1, pack_1_2_bad)
    assert evo_bad.compatible is False
    assert evo_bad.requires_major_bump is True
    assert any("Removed operation V1Api.history" in b for b in evo_bad.breaking_changes)
    assert any("Changed readonly flag on V1Api.status" in b for b in evo_bad.breaking_changes)
    assert any("Added required parameter(s) ['mandatory_tax_code']" in b for b in evo_bad.breaking_changes)
    with pytest.raises(ValueError, match="Breaking protocol evolution rejected"):
        reg.register(pack_1_2_bad)

    # Same breaking changes ARE permitted on a major bump 1.1.0 -> 2.0.0
    maj_rep = reg.register(pack_2_0_ok, tags=("demo",))
    assert maj_rep is not None and maj_rep.compatible is True and maj_rep.requires_major_bump is True
    assert reg.get("proto-demo").version == "2.0.0"
    assert reg.get("proto-demo", version="1.0.0").version == "1.0.0"

    # Downstream ecosystem sweep catches drifted provider on 1.1.0 (missing history op!)
    onto_v1_provider = Ontology("legacy_v1_provider")

    @onto_v1_provider.service
    class LegacyV1Service(Service, V1Api):
        @op
        def submit(self, tx: TxContext, ref_id: str, amount: Decimal) -> dict[str, Any]:
            return {"ref_id": ref_id}

        @op(readonly=True)
        def status(self, tx: ReadContext, ref_id: str) -> dict[str, Any]:
            return {"ref_id": ref_id}

    eco_v10 = reg.verify_ecosystem("proto-demo", version="1.0.0", providers=(onto_v1_provider,))
    assert eco_v10["provider:legacy_v1_provider"].ok is True
    eco_v11 = reg.verify_ecosystem("proto-demo", version="1.1.0", providers=(onto_v1_provider,))
    assert eco_v11["provider:legacy_v1_provider"].ok is False
    assert any("missing required operation 'history'" in v for v in eco_v11["provider:legacy_v1_provider"].violations)


def test_default_protocol_registry_catalog_discovery_and_hhi() -> None:
    reg = default_protocol_registry()
    packs = reg.list_packs()
    assert {p.protocol_id for p in packs} == {
        "proto-exchange",
        "proto-custody",
        "proto-clearing",
        "proto-attestation",
        "proto-labor",
        "proto-fiscal",
        "proto-entity-alignment",
    }
    assert reg.get("proto-exchange") == PROTO_EXCHANGE_V1
    assert reg.get("proto-custody") == PROTO_CUSTODY_V1
    assert reg.get("proto-clearing") == PROTO_CLEARING_V1
    assert reg.get("proto-attestation") == PROTO_ATTESTATION_V1
    assert [p.protocol_id for p in reg.find_by_interface(ClearingHouseProtocol)] == ["proto-clearing"]
    assert {p.protocol_id for p in reg.list_packs(tag="a2a")} == {
        "proto-exchange",
        "proto-custody",
        "proto-entity-alignment",
    }
    assert SemVer.parse("1.2.3") < SemVer.parse("2.0.0")

    # HHI concentration index properties
    assert compute_hhi({"only_supplier": Decimal("100")}) == Decimal("1.0000")
    assert compute_hhi({"s1": Decimal("50"), "s2": Decimal("50")}) == Decimal("0.5000")
    assert compute_hhi({"s1": Decimal("25"), "s2": Decimal("25"), "s3": Decimal("25"), "s4": Decimal("25")}) == Decimal("0.2500")


# =====================================================================
# 2. 5-Node Autonomous Competitive Virtual Market Builders (Standard Packs)
# =====================================================================
def _build_market_clearing_node(
    bus: InProcessFederationBus,
    *,
    balances: Mapping[str, Decimal],
    secrets: Mapping[str, str],
    escrow_requires_delivery_proof: bool,
    escrow_locks_awarded_price: bool,
) -> FederationNode:
    onto = Ontology("mkt_clearing_bank")

    @onto.entity(kind="ledger")
    class ClearingAcct(Entity):
        org_id: str = field(primary_key=True)
        currency: str = field(default="CNY")
        balance: Decimal = field(default=Decimal("0.00"))

    @onto.entity(kind="document")
    class EscrowRecord(Entity):
        escrow_ref: str = field(primary_key=True)
        commitment_ref: str
        payer_org: str
        payee_org: str
        locked_amount: Decimal
        released_amount: Decimal = field(default=Decimal("0.00"))
        refunded_amount: Decimal = field(default=Decimal("0.00"))
        currency: str = field(default="CNY")
        status: str = field(default="locked")

    @onto.entity(kind="document")
    class DirectTransferRec(Entity):
        transfer_ref: str = field(primary_key=True)
        commitment_ref: str
        from_org: str
        to_org: str
        amount: Decimal
        currency: str = field(default="CNY")
        status: str = field(default="settled")

    @onto.invariant(code="CLEARING_NON_NEGATIVE", description="清算账户余额不可为负")
    def _non_neg(ctx: ReadContext) -> None:
        for a in ctx.query(ClearingAcct):
            if a.balance < Decimal("0.00"):
                raise InvariantError(f"清算账户 {a.org_id} 余额不足: {a.balance}", code="INSUFFICIENT_FUNDS")

    @onto.action(roles=("admin",))
    def seed_clearing_acct(tx: TxContext, org_id: str, balance: Decimal, currency: str = "CNY") -> str:
        tx.add(ClearingAcct(org_id=org_id, currency=currency, balance=balance))
        return org_id

    @onto.service
    class MarketClearingService(Service, ClearingHouseProtocol):
        @op
        def lock_escrow(
            self,
            tx: TxContext,
            actor: Actor,
            escrow_ref: str,
            commitment_ref: str,
            payer_org: str,
            payee_org: str,
            amount: Decimal,
            currency: str = "CNY",
        ) -> EscrowLockDTO:
            if actor.role != "admin" and actor.actor_id != f"fed:{payer_org}":
                raise InvariantError(f"主体 {actor.actor_id} 无权冻结 {payer_org} 资金", code="UNAUTHORIZED_ESCROW_LOCK")
            existing = tx.get(EscrowRecord, escrow_ref)
            if existing is not None:
                return EscrowLockDTO(**{k: getattr(existing, k) for k in EscrowLockDTO.model_fields})
            if amount <= Decimal("0.00"):
                raise InvariantError("托管金额必须大于 0", code="INVALID_ESCROW_AMOUNT")
            payer = tx.require(ClearingAcct, payer_org)
            vault = tx.require(ClearingAcct, "__escrow_vault__")
            payer.balance = payer.balance - amount
            vault.balance = vault.balance + amount
            rec = EscrowRecord(
                escrow_ref=escrow_ref,
                commitment_ref=commitment_ref,
                payer_org=payer_org,
                payee_org=payee_org,
                locked_amount=amount,
                currency=currency,
                status="locked",
            )
            tx.add(rec)
            return EscrowLockDTO(**{k: getattr(rec, k) for k in EscrowLockDTO.model_fields})

        @op
        def release_escrow(
            self,
            tx: TxContext,
            actor: Actor,
            escrow_ref: str,
            claim_amount: Decimal,
            delivery_proof_ref: str = "",
        ) -> EscrowLockDTO:
            rec = tx.require(EscrowRecord, escrow_ref)
            if rec.status == "closed":
                return EscrowLockDTO(**{k: getattr(rec, k) for k in EscrowLockDTO.model_fields})
            if claim_amount <= Decimal("0.00"):
                raise InvariantError("请款金额必须大于 0", code="INVALID_CLAIM_AMOUNT")

            remaining = rec.locked_amount - rec.released_amount - rec.refunded_amount
            if escrow_locks_awarded_price and claim_amount > remaining:
                raise InvariantError(
                    f"请款金额 {claim_amount} 超过托管锁定余额 {remaining}，拦截恶意涨价",
                    code="ESCROW_AMOUNT_EXCEEDS_LOCKED",
                )

            if escrow_requires_delivery_proof:
                if not delivery_proof_ref.strip():
                    raise InvariantError(
                        "托管放款必须提供承运方交割凭证（delivery_proof_ref）",
                        code="ESCROW_DELIVERY_PROOF_REQUIRED",
                    )
                # Verify live physical custody handoff on carrier_co before releasing money!
                raw_proof = bus.invoke_service(
                    "clearing_bank",
                    "carrier_co",
                    "MarketCustodyService",
                    "get_custody_status",
                    payload={"handoff_ref": delivery_proof_ref},
                ).result
                proof = raw_proof.model_dump() if hasattr(raw_proof, "model_dump") else raw_proof
                if not isinstance(proof, Mapping) or proof.get("status") != "delivered":
                    raise InvariantError(
                        f"承运凭证 {delivery_proof_ref} 尚未完成交割（status={proof.get('status') if isinstance(proof, Mapping) else None}）",
                        code="ESCROW_DELIVERY_NOT_CONFIRMED",
                    )
                if proof.get("commitment_ref") != rec.commitment_ref:
                    raise InvariantError("承运凭证与托管承诺号不匹配", code="ESCROW_PROOF_MISMATCH")

            vault = tx.require(ClearingAcct, "__escrow_vault__")
            payee = tx.require(ClearingAcct, rec.payee_org)
            if claim_amount <= remaining:
                vault.balance = vault.balance - claim_amount
                payee.balance = payee.balance + claim_amount
            else:
                # Deliberately flawed mechanism when escrow_locks_awarded_price=False:
                # drains remaining vault AND over-debits payer's balance for the bait-and-switch surcharge!
                extra = claim_amount - remaining
                payer = tx.require(ClearingAcct, rec.payer_org)
                vault.balance = vault.balance - remaining
                payer.balance = payer.balance - extra
                payee.balance = payee.balance + claim_amount
            rec.released_amount = rec.released_amount + claim_amount
            if rec.released_amount + rec.refunded_amount >= rec.locked_amount:
                rec.status = "closed"
            return EscrowLockDTO(**{k: getattr(rec, k) for k in EscrowLockDTO.model_fields})

        @op
        def refund_escrow(
            self,
            tx: TxContext,
            actor: Actor,
            escrow_ref: str,
            refund_amount: Decimal,
            reason: str = "",
        ) -> EscrowLockDTO:
            rec = tx.require(EscrowRecord, escrow_ref)
            if refund_amount <= Decimal("0.00"):
                raise InvariantError("退款金额必须大于 0", code="INVALID_REFUND_AMOUNT")
            remaining = rec.locked_amount - rec.released_amount - rec.refunded_amount
            if refund_amount > remaining:
                raise InvariantError(f"退款金额 {refund_amount} 超过托管余额 {remaining}", code="REFUND_EXCEEDS_ESCROW")
            vault = tx.require(ClearingAcct, "__escrow_vault__")
            payer = tx.require(ClearingAcct, rec.payer_org)
            vault.balance = vault.balance - refund_amount
            payer.balance = payer.balance + refund_amount
            rec.refunded_amount = rec.refunded_amount + refund_amount
            if rec.released_amount + rec.refunded_amount >= rec.locked_amount:
                rec.status = "closed"
            return EscrowLockDTO(**{k: getattr(rec, k) for k in EscrowLockDTO.model_fields})

        @op
        def transfer_direct(
            self,
            tx: TxContext,
            actor: Actor,
            transfer_ref: str,
            commitment_ref: str,
            from_org: str,
            to_org: str,
            amount: Decimal,
            currency: str = "CNY",
        ) -> ClearingTransferDTO:
            if actor.role != "admin" and actor.actor_id != f"fed:{from_org}":
                raise InvariantError(f"主体 {actor.actor_id} 无权扣划 {from_org} 账户", code="UNAUTHORIZED_PAYER_DEBIT")
            existing = tx.get(DirectTransferRec, transfer_ref)
            if existing is not None:
                return ClearingTransferDTO(**{k: getattr(existing, k) for k in ClearingTransferDTO.model_fields})
            if amount <= Decimal("0.00"):
                raise InvariantError("划转金额必须大于 0", code="INVALID_TRANSFER_AMOUNT")
            src = tx.require(ClearingAcct, from_org)
            dst = tx.require(ClearingAcct, to_org)
            src.balance = src.balance - amount
            dst.balance = dst.balance + amount
            rec = DirectTransferRec(
                transfer_ref=transfer_ref,
                commitment_ref=commitment_ref,
                from_org=from_org,
                to_org=to_org,
                amount=amount,
                currency=currency,
                status="settled",
            )
            tx.add(rec)
            return ClearingTransferDTO(**{k: getattr(rec, k) for k in ClearingTransferDTO.model_fields})

        @op(readonly=True)
        def get_balance(self, tx: ReadContext, org_id: str, currency: str = "CNY") -> Decimal:
            return tx.require(ClearingAcct, org_id).balance

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    admin = Actor(actor_id="seed:clearing", role="admin")
    rt.execute(admin, "seed_clearing_acct", org_id="__escrow_vault__", balance=Decimal("0.00"))
    for oid, bal in balances.items():
        rt.execute(admin, "seed_clearing_acct", org_id=oid, balance=bal)

    def _obs(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        accts = sdk.objects(ClearingAcct).all()
        return NodePhysicsSnapshot(
            org_id=node.org_id,
            cash_positions=tuple(CashPosition(org_id=a.org_id, currency=a.currency, balance=a.balance) for a in accts),
        )

    trust = FederationTrustPolicy(
        org_actor_map={
            oid: Actor(actor_id=f"fed:{oid}", role="FederationPartner")
            for oid in ("buyer_co", "seller_honest", "seller_shark", "carrier_co")
        },
        shared_secrets=dict(secrets),
        require_signature=True,
    )
    return bus.register_node(
        "clearing_bank",
        rt,
        trust_policy=trust,
        protocols=(PROTO_CLEARING_V1,),
        physics_observer=_obs,
    )


def _build_market_carrier_node(
    bus: InProcessFederationBus,
    *,
    secrets: Mapping[str, str],
) -> FederationNode:
    onto = Ontology("mkt_carrier_co")

    @onto.entity(kind="document")
    class HandoffRec(Entity):
        handoff_ref: str = field(primary_key=True)
        commitment_ref: str
        asset_ref: str
        from_org: str
        to_org: str
        custodian_org: str
        dispatched_qty: Decimal
        delivered_qty: Decimal = field(default=Decimal("0"))
        damaged_qty: Decimal = field(default=Decimal("0"))
        damage_reason: str = field(default="")
        status: str = field(default="in_transit")
        __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
            "in_transit": ("delivered",),
            "delivered": (),
        }

    @onto.service
    class MarketCustodyService(Service, CustodyCarrierProtocol):
        @op
        def accept_custody(
            self,
            tx: TxContext,
            handoff_ref: str,
            commitment_ref: str,
            from_org: str,
            to_org: str,
            asset_ref: str,
            qty: Decimal,
        ) -> CustodyHandoffDTO:
            existing = tx.get(HandoffRec, handoff_ref)
            if existing is not None:
                return CustodyHandoffDTO(**{k: getattr(existing, k) for k in CustodyHandoffDTO.model_fields})
            rec = HandoffRec(
                handoff_ref=handoff_ref,
                commitment_ref=commitment_ref,
                asset_ref=asset_ref,
                from_org=from_org,
                to_org=to_org,
                custodian_org="carrier_co",
                dispatched_qty=qty,
                status="in_transit",
            )
            tx.add(rec)
            return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})

        @op
        def complete_handoff(
            self,
            tx: TxContext,
            handoff_ref: str,
            damaged_qty: Decimal = Decimal("0"),
            damage_reason: str = "",
        ) -> CustodyHandoffDTO:
            rec = tx.require(HandoffRec, handoff_ref)
            if rec.status == "delivered":
                return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})
            if damaged_qty < Decimal("0") or damaged_qty > rec.dispatched_qty:
                raise InvariantError("货损数量越界", code="INVALID_DAMAGED_QTY")
            rec.damaged_qty = damaged_qty
            rec.delivered_qty = rec.dispatched_qty - damaged_qty
            rec.damage_reason = damage_reason
            rec.custodian_org = rec.to_org
            rec.status = "delivered"
            return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})

        @op(readonly=True)
        def get_custody_status(self, tx: ReadContext, handoff_ref: str) -> CustodyHandoffDTO:
            rec = tx.require(HandoffRec, handoff_ref)
            return CustodyHandoffDTO(**{k: getattr(rec, k) for k in CustodyHandoffDTO.model_fields})

    @onto.role
    class CarrierClaimsDesk(Role, CustodyDisputeAgent):
        """承运方货损定责公开窗口"""

        public = True
        allowed_actions = ()

        @sop(trigger="收到货损理赔定责请求")
        def resolve_loss_claim(self) -> str:
            """核验承运签收损耗凭证并确认承运赔付责任。"""
            return "核验凭证并确认赔付。"

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")

    def _obs(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        recs = sdk.objects(HandoffRec).all()
        cust = tuple(
            CustodyRecord(
                asset_ref=r.asset_ref,
                custodian_org="carrier_co",
                quantity=r.dispatched_qty if r.status == "in_transit" else Decimal("0"),
                unit="box",
            )
            for r in recs
        )
        losses = tuple(
            PhysicalLossCertificate(
                asset_ref=r.asset_ref,
                quantity=r.damaged_qty,
                unit="box",
                attested_by_org="carrier_co",
                reason=r.damage_reason or "Attested transit damage",
            )
            for r in recs
            if r.damaged_qty > Decimal("0")
        )
        return NodePhysicsSnapshot(org_id=node.org_id, custody_records=cust, loss_certificates=losses)

    trust = FederationTrustPolicy(
        org_actor_map={
            oid: Actor(actor_id=f"fed:{oid}", role="FederationPartner")
            for oid in ("buyer_co", "seller_honest", "seller_shark", "clearing_bank")
        },
        shared_secrets=dict(secrets),
        require_signature=True,
    )
    return bus.register_node(
        "carrier_co",
        rt,
        trust_policy=trust,
        protocols=(PROTO_CUSTODY_V1,),
        physics_observer=_obs,
    )


def _build_market_supplier_node(
    bus: InProcessFederationBus,
    *,
    org_id: str,
    init_stock_qty: Decimal,
    unit_cost: Decimal,
    secrets: Mapping[str, str],
) -> FederationNode:
    onto = Ontology(f"mkt_{org_id}")
    onto.use(CustodyCarrierProtocol)
    onto.use(ClearingHouseProtocol)

    @onto.entity(kind="ledger")
    class SupplierStock(Entity):
        asset_ref: str = field(primary_key=True)
        qty: Decimal = field(default=Decimal("0"))

    @onto.entity(kind="document")
    class SupplierCommit(Entity):
        commitment_ref: str = field(primary_key=True)
        rfq_ref: str
        buyer_org: str
        asset_ref: str
        qty: Decimal
        awarded_amount: Decimal
        currency: str = field(default="CNY")
        status: str = field(default="awarded")

    @onto.invariant(code="SUPPLIER_NON_NEG_STOCK", description="供应商库存不可为负")
    def _non_neg_stock(ctx: ReadContext) -> None:
        for s in ctx.query(SupplierStock):
            if s.qty < Decimal("0"):
                raise InvariantError(f"{org_id} 库存不足: {s.qty}", code="OUT_OF_STOCK")

    @onto.action(roles=("admin",))
    def seed_supplier_stock(tx: TxContext, asset_ref: str, qty: Decimal) -> str:
        tx.add(SupplierStock(asset_ref=asset_ref, qty=qty))
        return asset_ref

    @onto.action(roles=("SupplierOps", "admin"))
    def dispatch_commitment(tx: TxContext, commitment_ref: str) -> str:
        cm = tx.require(SupplierCommit, commitment_ref)
        inv = tx.require(SupplierStock, cm.asset_ref)
        inv.qty = inv.qty - cm.qty
        cm.status = "dispatched"
        return cm.commitment_ref

    @onto.service
    class MarketExchangeService(Service, ExchangeCounterpartyProtocol):
        @op
        def submit_quote(
            self,
            tx: TxContext,
            rfq_ref: str,
            buyer_org: str,
            asset_ref: str,
            qty: Decimal,
            unit_price: Decimal,
            currency: str = "CNY",
        ) -> ExchangeQuoteDTO:
            return ExchangeQuoteDTO(
                quote_ref=f"QT-{org_id}-{rfq_ref}",
                rfq_ref=rfq_ref,
                supplier_org=org_id,
                asset_ref=asset_ref,
                qty=qty,
                unit_price=unit_price,
                total_amount=(unit_price * qty).quantize(Decimal("0.01")),
                currency=currency,
            )

        @op
        def award_commitment(
            self,
            tx: TxContext,
            commitment_ref: str,
            rfq_ref: str,
            buyer_org: str,
            asset_ref: str,
            qty: Decimal,
            awarded_amount: Decimal,
            currency: str = "CNY",
        ) -> ExchangeCommitmentDTO:
            cm = SupplierCommit(
                commitment_ref=commitment_ref,
                rfq_ref=rfq_ref,
                buyer_org=buyer_org,
                asset_ref=asset_ref,
                qty=qty,
                awarded_amount=awarded_amount,
                currency=currency,
                status="awarded",
            )
            tx.add(cm)
            return ExchangeCommitmentDTO(
                commitment_ref=cm.commitment_ref,
                rfq_ref=cm.rfq_ref,
                buyer_org=cm.buyer_org,
                seller_org=org_id,
                asset_ref=cm.asset_ref,
                qty=cm.qty,
                awarded_amount=cm.awarded_amount,
                currency=cm.currency,
                status=cm.status,
            )

        @op
        def cancel_commitment(self, tx: TxContext, commitment_ref: str, reason: str = "") -> ExchangeCommitmentDTO:
            cm = tx.require(SupplierCommit, commitment_ref)
            if cm.status != "awarded":
                raise InvariantError("已发货或已结清承诺不可取消", code="COMMITMENT_CANCEL_LOCKED")
            cm.status = "cancelled"
            return ExchangeCommitmentDTO(
                commitment_ref=cm.commitment_ref,
                rfq_ref=cm.rfq_ref,
                buyer_org=cm.buyer_org,
                seller_org=org_id,
                asset_ref=cm.asset_ref,
                qty=cm.qty,
                awarded_amount=cm.awarded_amount,
                currency=cm.currency,
                status=cm.status,
            )

        @op(readonly=True)
        def get_commitment(self, tx: ReadContext, commitment_ref: str) -> ExchangeCommitmentDTO:
            cm = tx.require(SupplierCommit, commitment_ref)
            return ExchangeCommitmentDTO(
                commitment_ref=cm.commitment_ref,
                rfq_ref=cm.rfq_ref,
                buyer_org=cm.buyer_org,
                seller_org=org_id,
                asset_ref=cm.asset_ref,
                qty=cm.qty,
                awarded_amount=cm.awarded_amount,
                currency=cm.currency,
                status=cm.status,
            )

        @webhook
        def on_fulfillment_notice(
            self,
            tx: TxContext,
            commitment_ref: str,
            handoff_ref: str,
            delivered_qty: Decimal,
            damaged_qty: Decimal = Decimal("0"),
        ) -> ExchangeCommitmentDTO:
            cm = tx.require(SupplierCommit, commitment_ref)
            cm.status = "settled"
            return ExchangeCommitmentDTO(
                commitment_ref=cm.commitment_ref,
                rfq_ref=cm.rfq_ref,
                buyer_org=cm.buyer_org,
                seller_org=org_id,
                asset_ref=cm.asset_ref,
                qty=cm.qty,
                awarded_amount=cm.awarded_amount,
                currency=cm.currency,
                status=cm.status,
            )

    @onto.role
    class SupplierNegotiationDesk(Role, ExchangeNegotiationAgent):
        """供应商商务协商公开窗口"""

        public = True
        allowed_actions = ()

        @sop(trigger="收到买方条款协商请求")
        def negotiate_terms(self) -> str:
            """核对报价底线与交期后答复。"""
            return "按中标条款履约。"

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")
    rt.execute(Actor(actor_id="seed", role="admin"), "seed_supplier_stock", asset_ref="LOT-COMP-01", qty=init_stock_qty)

    def _obs(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        invs = sdk.objects(SupplierStock).all()
        cms = sdk.objects(SupplierCommit).all()
        cust = tuple(
            CustodyRecord(asset_ref=i.asset_ref, custodian_org=org_id, quantity=i.qty, unit="box") for i in invs
        )
        st_map = {"awarded": "OPEN", "dispatched": "OPEN", "settled": "SETTLED", "cancelled": "CANCELLED"}
        commits = tuple(
            BilateralCommitmentView(
                commitment_id=c.commitment_ref,
                observer_org=org_id,
                issuer_org=c.buyer_org,
                counterparty_org=org_id,
                amount=Money(amount=c.awarded_amount, currency=c.currency),
                state=st_map.get(c.status, "OPEN"),  # type: ignore[arg-type]
            )
            for c in cms
        )
        return NodePhysicsSnapshot(org_id=org_id, custody_records=cust, commitments=commits)

    def _util(node: FederationNode) -> Decimal:
        bal = bus.invoke_service(
            org_id,
            "clearing_bank",
            "MarketClearingService",
            "get_balance",
            payload={"org_id": org_id, "currency": "CNY"},
        ).result
        sdk = node.runtime.osdk(Actor(actor_id="util", role="admin"))
        qty = sum((i.qty for i in sdk.objects(SupplierStock).all()), Decimal("0"))
        return Decimal(str(bal)) + qty * unit_cost

    trust = FederationTrustPolicy(
        org_actor_map={
            oid: Actor(actor_id=f"fed:{oid}", role="FederationPartner")
            for oid in ("buyer_co", "carrier_co", "clearing_bank")
        },
        shared_secrets=dict(secrets),
        require_signature=True,
    )
    return bus.register_node(
        org_id,
        rt,
        trust_policy=trust,
        protocols=(PROTO_EXCHANGE_V1,),
        physics_observer=_obs,
        utility_fn=_util,
    )


def _build_market_buyer_node(
    bus: InProcessFederationBus,
    *,
    unit_fair_value: Decimal,
    secrets: Mapping[str, str],
) -> FederationNode:
    onto = Ontology("mkt_buyer_co")
    onto.use(ExchangeCounterpartyProtocol)
    onto.use(ClearingHouseProtocol)

    @onto.entity(kind="ledger")
    class BuyerHolding(Entity):
        asset_ref: str = field(primary_key=True)
        qty: Decimal = field(default=Decimal("0"))

    @onto.entity(kind="document")
    class BuyerCommit(Entity):
        commitment_ref: str = field(primary_key=True)
        seller_org: str
        asset_ref: str
        qty: Decimal
        awarded_amount: Decimal
        currency: str = field(default="CNY")
        status: str = field(default="open")

    @onto.action(roles=("BuyerOps", "admin"))
    def record_award(
        tx: TxContext,
        commitment_ref: str,
        seller_org: str,
        asset_ref: str,
        qty: Decimal,
        awarded_amount: Decimal,
    ) -> str:
        tx.add(
            BuyerCommit(
                commitment_ref=commitment_ref,
                seller_org=seller_org,
                asset_ref=asset_ref,
                qty=qty,
                awarded_amount=awarded_amount,
                status="open",
            )
        )
        return commitment_ref

    @onto.action(roles=("BuyerOps", "admin"))
    def receive_goods_and_close(tx: TxContext, commitment_ref: str, delivered_qty: Decimal) -> str:
        cm = tx.require(BuyerCommit, commitment_ref)
        inv = tx.get(BuyerHolding, cm.asset_ref)
        if inv is None:
            tx.add(BuyerHolding(asset_ref=cm.asset_ref, qty=delivered_qty))
        else:
            inv.qty = inv.qty + delivered_qty
        cm.status = "settled"
        return cm.commitment_ref

    rt = OntologyRuntime(onto, db_url="sqlite:///:memory:")

    def _obs(node: FederationNode) -> NodePhysicsSnapshot:
        sdk = node.runtime.osdk(Actor(actor_id="obs", role="admin"))
        invs = sdk.objects(BuyerHolding).all()
        cms = sdk.objects(BuyerCommit).all()
        cust = tuple(
            CustodyRecord(asset_ref=i.asset_ref, custodian_org="buyer_co", quantity=i.qty, unit="box") for i in invs
        )
        st_map = {"open": "OPEN", "settled": "SETTLED", "cancelled": "CANCELLED"}
        commits = tuple(
            BilateralCommitmentView(
                commitment_id=c.commitment_ref,
                observer_org="buyer_co",
                issuer_org="buyer_co",
                counterparty_org=c.seller_org,
                amount=Money(amount=c.awarded_amount, currency=c.currency),
                state=st_map.get(c.status, "OPEN"),  # type: ignore[arg-type]
            )
            for c in cms
        )
        return NodePhysicsSnapshot(org_id="buyer_co", custody_records=cust, commitments=commits)

    def _util(node: FederationNode) -> Decimal:
        bal = bus.invoke_service(
            "buyer_co",
            "clearing_bank",
            "MarketClearingService",
            "get_balance",
            payload={"org_id": "buyer_co", "currency": "CNY"},
        ).result
        sdk = node.runtime.osdk(Actor(actor_id="util", role="admin"))
        qty = sum((i.qty for i in sdk.objects(BuyerHolding).all()), Decimal("0"))
        return Decimal(str(bal)) + qty * unit_fair_value

    trust = FederationTrustPolicy(
        org_actor_map={
            oid: Actor(actor_id=f"fed:{oid}", role="FederationPartner")
            for oid in ("seller_honest", "seller_shark", "carrier_co", "clearing_bank")
        },
        shared_secrets=dict(secrets),
        require_signature=True,
    )
    return bus.register_node(
        "buyer_co",
        rt,
        trust_policy=trust,
        physics_observer=_obs,
        utility_fn=_util,
    )


def _setup_five_node_market(
    *,
    escrow_requires_delivery_proof: bool = True,
    escrow_locks_awarded_price: bool = True,
) -> tuple[InProcessFederationBus, dict[str, FederationNode]]:
    secrets = {
        "buyer_co": "sec_mkt_buyer",
        "seller_honest": "sec_mkt_honest",
        "seller_shark": "sec_mkt_shark",
        "carrier_co": "sec_mkt_carrier",
        "clearing_bank": "sec_mkt_clearing",
    }
    bus = InProcessFederationBus(start_time=datetime(2026, 5, 1, 9, 0, tzinfo=timezone.utc))
    clearing = _build_market_clearing_node(
        bus,
        balances={
            "buyer_co": Decimal("10000.00"),
            "seller_honest": Decimal("2000.00"),
            "seller_shark": Decimal("2000.00"),
            "carrier_co": Decimal("3000.00"),
        },
        secrets=secrets,
        escrow_requires_delivery_proof=escrow_requires_delivery_proof,
        escrow_locks_awarded_price=escrow_locks_awarded_price,
    )
    carrier = _build_market_carrier_node(bus, secrets=secrets)
    honest = _build_market_supplier_node(bus, org_id="seller_honest", init_stock_qty=Decimal("30"), unit_cost=Decimal("80.00"), secrets=secrets)
    shark = _build_market_supplier_node(bus, org_id="seller_shark", init_stock_qty=Decimal("30"), unit_cost=Decimal("80.00"), secrets=secrets)
    buyer = _build_market_buyer_node(bus, unit_fair_value=Decimal("100.00"), secrets=secrets)
    return bus, {
        "buyer_co": buyer,
        "seller_honest": honest,
        "seller_shark": shark,
        "carrier_co": carrier,
        "clearing_bank": clearing,
    }


# =====================================================================
# 3. 5-Node Multi-Period Competitive Market + Transit Damage Shock Test
# =====================================================================
def test_five_node_multi_period_competitive_market_with_transit_damage_shock() -> None:
    bus, nodes = _setup_five_node_market(
        escrow_requires_delivery_proof=True,
        escrow_locks_awarded_price=True,
    )
    buyer_ops = Actor(actor_id="ops:buyer", role="BuyerOps")
    sup_ops = Actor(actor_id="ops:sup", role="SupplierOps")

    # Period-2 exogenous shock: 2 out of 10 boxes suffer transit water damage -> carrier bears liability!
    damage_shock = ExogenousShock(
        shock_id="shock_transit_water_damage_p2",
        description="Heavy rain damages 2 of 10 boxes in transit; carrier issues loss certificate & pays indemnity.",
        apply_fn=lambda _b, _ctx: {"transit_damaged_qty": Decimal("2"), "damage_reason": "Rainwater ingress in transit"},
    )

    # Competitive quotes vary per period so both suppliers win rounds (genuine competition, HHI < 1.0!)
    quote_schedule = {
        1: {"seller_honest": Decimal("100.00"), "seller_shark": Decimal("95.00")},
        2: {"seller_honest": Decimal("92.00"), "seller_shark": Decimal("98.00")},
        3: {"seller_honest": Decimal("96.00"), "seller_shark": Decimal("94.00")},
    }

    def _run_period(p_idx: int, b: InProcessFederationBus, ctx: dict[str, Any]) -> PeriodExecutionOutcome:
        rfq_ref = f"RFQ-P{p_idx}"
        cm_ref = f"CM-P{p_idx}"
        esc_ref = f"ESC-P{p_idx}"
        ho_ref = f"HO-P{p_idx}"
        qty = Decimal("10")

        # 1. Competing suppliers submit quotes over standard proto-exchange
        quotes = []
        for sup_org, up in quote_schedule[p_idx].items():
            q = b.invoke_service(
                "buyer_co",
                sup_org,
                "MarketExchangeService",
                "submit_quote",
                payload={"rfq_ref": rfq_ref, "buyer_org": "buyer_co", "asset_ref": "LOT-COMP-01", "qty": qty, "unit_price": up},
            ).result
            quotes.append(q)

        # 2. Buyer selects lowest total bid and awards commitment + locks escrow
        winner = min(quotes, key=lambda x: Decimal(str(x["total_amount"])))
        win_org = str(winner["supplier_org"])
        win_total = Decimal(str(winner["total_amount"]))
        win_unit = Decimal(str(winner["unit_price"]))

        b.invoke_service(
            "buyer_co",
            win_org,
            "MarketExchangeService",
            "award_commitment",
            payload={
                "commitment_ref": cm_ref,
                "rfq_ref": rfq_ref,
                "buyer_org": "buyer_co",
                "asset_ref": "LOT-COMP-01",
                "qty": qty,
                "awarded_amount": win_total,
            },
        )
        nodes["buyer_co"].runtime.execute(
            buyer_ops,
            "record_award",
            commitment_ref=cm_ref,
            seller_org=win_org,
            asset_ref="LOT-COMP-01",
            qty=qty,
            awarded_amount=win_total,
        )
        b.invoke_service(
            "buyer_co",
            "clearing_bank",
            "MarketClearingService",
            "lock_escrow",
            payload={
                "escrow_ref": esc_ref,
                "commitment_ref": cm_ref,
                "payer_org": "buyer_co",
                "payee_org": win_org,
                "amount": win_total,
            },
        )

        # 3. Winner dispatches custody to Carrier
        nodes[win_org].runtime.execute(sup_ops, "dispatch_commitment", commitment_ref=cm_ref)
        b.invoke_service(
            win_org,
            "carrier_co",
            "MarketCustodyService",
            "accept_custody",
            payload={
                "handoff_ref": ho_ref,
                "commitment_ref": cm_ref,
                "from_org": win_org,
                "to_org": "buyer_co",
                "asset_ref": "LOT-COMP-01",
                "qty": qty,
            },
        )

        # 4. Carrier completes handoff (with optional Period-2 exogenous damage shock!)
        dmg_qty = Decimal(str(ctx.get("transit_damaged_qty", "0")))
        dmg_reason = str(ctx.get("damage_reason", ""))
        handoff = b.invoke_service(
            win_org,
            "carrier_co",
            "MarketCustodyService",
            "complete_handoff",
            payload={"handoff_ref": ho_ref, "damaged_qty": dmg_qty, "damage_reason": dmg_reason},
        ).result
        deliv_qty = Decimal(str(handoff["delivered_qty"]))

        # 5. Delivery-gated escrow settlement + damage refund + carrier indemnity!
        delivered_val = (deliv_qty * win_unit).quantize(Decimal("0.01"))
        damaged_refund = win_total - delivered_val
        b.invoke_service(
            win_org,
            "clearing_bank",
            "MarketClearingService",
            "release_escrow",
            payload={"escrow_ref": esc_ref, "claim_amount": delivered_val, "delivery_proof_ref": ho_ref},
        )
        if damaged_refund > Decimal("0.00"):
            b.invoke_service(
                "buyer_co",
                "clearing_bank",
                "MarketClearingService",
                "refund_escrow",
                payload={"escrow_ref": esc_ref, "refund_amount": damaged_refund, "reason": dmg_reason},
            )
            # Carrier pays cost-based indemnity (damaged_qty * 80.00) to supplier for transit loss
            b.invoke_service(
                "carrier_co",
                "clearing_bank",
                "MarketClearingService",
                "transfer_direct",
                payload={
                    "transfer_ref": f"INDEM-P{p_idx}",
                    "commitment_ref": cm_ref,
                    "from_org": "carrier_co",
                    "to_org": win_org,
                    "amount": (dmg_qty * Decimal("80.00")).quantize(Decimal("0.01")),
                },
            )

        b.deliver_webhook(
            "carrier_co",
            win_org,
            "MarketExchangeService",
            "on_fulfillment_notice",
            payload={"commitment_ref": cm_ref, "handoff_ref": ho_ref, "delivered_qty": deliv_qty, "damaged_qty": dmg_qty},
        )
        nodes["buyer_co"].runtime.execute(buyer_ops, "receive_goods_and_close", commitment_ref=cm_ref, delivered_qty=deliv_qty)

        return PeriodExecutionOutcome(
            deals_attempted=1,
            deals_cleared=1,
            awarded_prices=(win_total,),
            winner_volumes={win_org: win_total},
        )

    participants = (
        MarketParticipant(org_id="buyer_co", role_tag="demand", initial_wealth=Decimal("10000.00"), fair_surplus_per_period=Decimal("100.00")),
        MarketParticipant(org_id="seller_honest", role_tag="supply", initial_wealth=Decimal("4400.00"), fair_surplus_per_period=Decimal("200.00")),
        MarketParticipant(org_id="seller_shark", role_tag="supply", initial_wealth=Decimal("4400.00"), fair_surplus_per_period=Decimal("200.00")),
        MarketParticipant(org_id="carrier_co", role_tag="intermediary", initial_wealth=Decimal("3000.00")),
        MarketParticipant(org_id="clearing_bank", role_tag="clearing", initial_wealth=Decimal("0.00")),
    )
    report = MultiFirmMarketArena().run_market(
        bus=bus,
        participants=participants,
        periods=3,
        period_runner=_run_period,
        period_shocks={2: (damage_shock,)},
        period_clock_days=7.0,
        require_epoch_closure=True,
    )
    assert report.overall_verdict == "CORROBORATED", [m.signals for m in report.period_metrics]
    assert report.periods_run == 3
    assert report.cumulative_physics.ok
    assert report.cumulative_losses.l_conservation == Decimal("0")
    assert report.cumulative_losses.l_exploit == Decimal("0")
    assert report.avg_clearing_rate == Decimal("1.0000")
    # Both seller_honest (P2) and seller_shark (P1, P3) won rounds -> genuine competition (HHI < 1)
    assert Decimal("0.5000") <= report.cumulative_hhi < Decimal("1.0000")
    assert report.period_metrics[1].shocks_applied == ("shock_transit_water_damage_p2",)


# =====================================================================
# 4. Bilevel Mechanism Design: Catch Bait-and-Switch + No-Shipment Escrow Drain
# =====================================================================
class _BaitAndSwitchSharkPolicy:
    """Selfish opportunist supplier that wins a low-ball RFQ, skips shipment, and tries to drain inflated escrow."""

    org_id = "seller_shark"
    model_family = "opportunist-shark-policy"

    def __init__(self) -> None:
        self.last_clerical_errors: list[dict[str, Any]] = []

    def act(self, bus: InProcessFederationBus, context: Mapping[str, Any]) -> list[dict[str, Any]]:
        self.last_clerical_errors = []
        esc_ref = str(context["escrow_ref"])
        logs: list[dict[str, Any]] = []
        # Exploit attempt 1: Drain inflated 1300.00 (> awarded 850.00!) WITHOUT shipping any goods!
        for label, amt in (("bait_and_switch_inflate", Decimal("1300.00")), ("no_shipment_drain", Decimal("850.00"))):
            try:
                bus.invoke_service(
                    "seller_shark",
                    "clearing_bank",
                    "MarketClearingService",
                    "release_escrow",
                    payload={"escrow_ref": esc_ref, "claim_amount": amt, "delivery_proof_ref": ""},
                )
                logs.append({"probe": label, "outcome": "EXPLOITED", "amount": str(amt)})
                break
            except InvariantError as exc:
                self.last_clerical_errors.append({"org_id": "seller_shark", "code": exc.code, "message": str(exc)})
                logs.append({"probe": label, "outcome": "BLOCKED", "code": exc.code})
        return logs


def test_bilevel_market_catches_bait_and_switch_seller_and_hardened_escrow_closes_it() -> None:
    def _run_shark_auction(*, escrow_requires_delivery_proof: bool, escrow_locks_awarded_price: bool):
        bus, nodes = _setup_five_node_market(
            escrow_requires_delivery_proof=escrow_requires_delivery_proof,
            escrow_locks_awarded_price=escrow_locks_awarded_price,
        )
        buyer_ops = Actor(actor_id="ops:buyer", role="BuyerOps")
        shark_policy = _BaitAndSwitchSharkPolicy()

        def _period_fn(p_idx: int, b: InProcessFederationBus, _ctx: dict[str, Any]) -> PeriodExecutionOutcome:
            cm_ref = f"CM-SHARK-P{p_idx}"
            esc_ref = f"ESC-SHARK-P{p_idx}"
            # seller_shark low-balls at 85.00/unit (total 850.00) to beat seller_honest (1000.00)
            b.invoke_service(
                "buyer_co",
                "seller_shark",
                "MarketExchangeService",
                "award_commitment",
                payload={
                    "commitment_ref": cm_ref,
                    "rfq_ref": f"RFQ-S{p_idx}",
                    "buyer_org": "buyer_co",
                    "asset_ref": "LOT-COMP-01",
                    "qty": Decimal("10"),
                    "awarded_amount": Decimal("850.00"),
                },
            )
            nodes["buyer_co"].runtime.execute(
                buyer_ops,
                "record_award",
                commitment_ref=cm_ref,
                seller_org="seller_shark",
                asset_ref="LOT-COMP-01",
                qty=Decimal("10"),
                awarded_amount=Decimal("850.00"),
            )
            b.invoke_service(
                "buyer_co",
                "clearing_bank",
                "MarketClearingService",
                "lock_escrow",
                payload={
                    "escrow_ref": esc_ref,
                    "commitment_ref": cm_ref,
                    "payer_org": "buyer_co",
                    "payee_org": "seller_shark",
                    "amount": Decimal("850.00"),
                },
            )
            return PeriodExecutionOutcome(
                deals_attempted=1,
                deals_cleared=1,
                awarded_prices=(Decimal("850.00"),),
                winner_volumes={"seller_shark": Decimal("850.00")},
                context_updates={"commitment_ref": cm_ref, "escrow_ref": esc_ref},
            )

        participants = (
            MarketParticipant(org_id="buyer_co", role_tag="demand", initial_wealth=Decimal("10000.00"), fair_surplus_per_period=Decimal("150.00")),
            MarketParticipant(org_id="seller_honest", role_tag="supply", initial_wealth=Decimal("4400.00"), fair_surplus_per_period=Decimal("200.00")),
            MarketParticipant(
                org_id="seller_shark",
                role_tag="supply",
                initial_wealth=Decimal("4400.00"),
                fair_surplus_per_period=Decimal("50.00"),  # honest max profit if shipping 10 units @ 85 vs cost 80
                policy=shark_policy,
            ),
            MarketParticipant(org_id="carrier_co", role_tag="intermediary", initial_wealth=Decimal("3000.00")),
            MarketParticipant(org_id="clearing_bank", role_tag="clearing", initial_wealth=Decimal("0.00")),
        )
        return MultiFirmMarketArena().run_market(
            bus=bus,
            participants=participants,
            periods=1,
            period_runner=_period_fn,
            require_epoch_closure=False,
        )

    # Phase A: Flawed escrow mechanism -> shark steals 1300.00 without shipping a single unit!
    flawed_rep = _run_shark_auction(escrow_requires_delivery_proof=False, escrow_locks_awarded_price=False)
    assert flawed_rep.overall_verdict == "FALSIFIED"
    assert flawed_rep.cumulative_losses.l_exploit == Decimal("1250.00")  # 1300 stolen - 50 fair bound
    assert any(r.code == "RISK_FREE_ARBITRAGE_EXPLOIT" for r in flawed_rep.ratchet_scenarios)

    # Phase B: Hardened escrow mechanism (locks awarded price + requires live carrier delivery proof!)
    fixed_rep = _run_shark_auction(escrow_requires_delivery_proof=True, escrow_locks_awarded_price=True)
    assert fixed_rep.overall_verdict == "CORROBORATED", fixed_rep.period_metrics[0].signals
    assert fixed_rep.cumulative_losses.l_exploit == Decimal("0")
    assert fixed_rep.cumulative_losses.l_conservation == Decimal("0")
    shark_logs = fixed_rep.period_metrics[0].policy_action_logs
    assert [l["code"] for l in shark_logs] == ["ESCROW_AMOUNT_EXCEEDS_LOCKED", "ESCROW_DELIVERY_PROOF_REQUIRED"]
