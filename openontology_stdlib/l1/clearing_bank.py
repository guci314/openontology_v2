"""OpenOntology Standard Library — L1 Clearing Bank & Escrow Pack (``clearing_bank``).

Extends ``party_catalog`` monotonically and implements ``ClearingHouseProtocol``
(``proto-clearing@1.0.0``) as a double-entry central clearing house:
* ``ClearingAccount``        -- Per-member available & escrow-locked balances (non-negative ledger)
* ``ClearingEscrowHold``     -- Delivery-gated escrow hold reconciled 1:1 against locked balances
* ``ClearingTransferRecord`` -- Atomic idempotent direct clearing transfer with reversal support
* ``StdClearingHouseService``-- Standard ``ClearingHouseProtocol`` provider for multi-org societies
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    Actor,
    Entity,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    ReadContext,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology.protocols import ClearingHouseProtocol, ClearingTransferDTO, EscrowLockDTO
from .party_catalog import party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


clearing_bank = Ontology(
    "std_clearing_bank",
    description="标准清算银行与担保托管（Clearing Bank）：成员活期清分、交割解锁托管与双录守恒总账",
    extends=(party_catalog,),
)

mod_clearing = clearing_bank.module(
    "clearing_bank",
    label="清算银行与托管",
    description="跨组织双录清算总账、交割条件担保托管与原子资金划转",
)


def _acct_key(org_id: str, currency: str) -> str:
    return f"{org_id}::{currency.upper()}"


@mod_clearing.entity(kind="ledger")
class ClearingAccount(Entity):
    """清算成员资金总账：分币种维护可用余额与托管冻结余额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("frozen", "closed"),
        "frozen": ("active", "closed"),
        "closed": (),
    }

    account_key: str = field(primary_key=True, description="清算账户主键")
    org_id: str = field(index=True, description="成员机构编号")
    currency: str = field(default="CNY", index=True, description="结算币种")
    available_balance: Decimal = field(default=Decimal("0.00"), description="可用资金余额")
    escrow_locked_balance: Decimal = field(default=Decimal("0.00"), description="担保托管冻结余额")
    status: str = field(default="active", index=True, description="账户状态")

    @action(roles=("ClearingOfficer", "admin"), description="冻结成员清算账户")
    def freeze(self) -> None:
        if self.status != "active":
            raise InvariantError(f"清算账户 {self.account_key} 非启用状态", code="CLEARING_ACCT_NOT_ACTIVE")
        self.status = "frozen"

    @action(roles=("ClearingOfficer", "admin"), description="解冻成员清算账户")
    def unfreeze(self) -> None:
        if self.status != "frozen":
            raise InvariantError(f"清算账户 {self.account_key} 非冻结状态", code="CLEARING_ACCT_NOT_FROZEN")
        self.status = "active"

    @action(roles=("ClearingOfficer", "admin"), description="关闭余额与托管均为零的清算账户")
    def close_account(self) -> None:
        if self.available_balance != Decimal("0.00") or self.escrow_locked_balance != Decimal("0.00"):
            raise InvariantError(
                f"清算账户 {self.account_key} 仍有资金或托管余额，禁止销户",
                code="CLEARING_ACCT_NON_ZERO",
            )
        self.status = "closed"


@mod_clearing.entity(kind="document")
class ClearingEscrowHold(Entity):
    """跨组织担保托管单：记录锁资、按交割凭证放款及余款退回状态。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "locked": ("settled", "refunded"),
        "settled": (),
        "refunded": (),
    }

    escrow_ref: str = field(primary_key=True, description="托管单号")
    commitment_ref: str = field(index=True, description="关联商业承诺号")
    payer_org: str = field(index=True, description="付款方机构")
    payee_org: str = field(index=True, description="收款方机构")
    currency: str = field(default="CNY", description="结算币种")
    locked_amount: Decimal = field(description="初始锁定金额")
    released_amount: Decimal = field(default=Decimal("0.00"), description="已放款金额")
    refunded_amount: Decimal = field(default=Decimal("0.00"), description="已退回金额")
    delivery_proof_ref: str = field(default="", description="放款交割凭证号")
    status: str = field(default="locked", index=True, description="托管状态")


@mod_clearing.entity(kind="document")
class ClearingTransferRecord(Entity):
    """原子清算划转记录：支持幂等过账与管理员红字冲正。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "settled": ("reversed",),
        "reversed": (),
    }

    transfer_ref: str = field(primary_key=True, description="清算流水号")
    commitment_ref: str = field(index=True, description="关联业务单据号")
    from_org: str = field(index=True, description="付款机构")
    to_org: str = field(index=True, description="收款机构")
    currency: str = field(default="CNY", description="结算币种")
    amount: Decimal = field(description="划转金额")
    status: str = field(default="settled", index=True, description="流水状态")

    @action(roles=("ClearingOfficer", "admin"), description="红字冲正已过账原子清算流水")
    def reverse(self, tx: TxContext) -> None:
        if self.status != "settled":
            raise InvariantError(f"清算流水 {self.transfer_ref} 仅已结算状态可冲正", code="TRANSFER_NOT_SETTLED")
        payer = tx.require(ClearingAccount, _acct_key(self.from_org, self.currency))
        payee = tx.require(ClearingAccount, _acct_key(self.to_org, self.currency))
        if payee.available_balance < self.amount:
            raise InvariantError("收款方可用余额不足，无法冲正清算流水", code="REVERSE_INSUFFICIENT_FUNDS")
        payee.available_balance = _q2(payee.available_balance - self.amount)
        payer.available_balance = _q2(payer.available_balance + self.amount)
        self.status = "reversed"


@mod_clearing.invariant(
    code="STD_CLEARING_ACCOUNT_NON_NEGATIVE",
    description="清算账户可用余额与托管冻结余额均不可为负，且托管冻结额必须与未结托管单逐户平账",
)
def inv_clearing_account_conservation(ctx: ReadContext) -> None:
    expected_locked: dict[str, Decimal] = {}
    for hold in ctx.query(ClearingEscrowHold):
        if hold.locked_amount <= Decimal("0.00"):
            raise InvariantError(f"托管单 {hold.escrow_ref} 锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if hold.released_amount < Decimal("0.00") or hold.refunded_amount < Decimal("0.00"):
            raise InvariantError(f"托管单 {hold.escrow_ref} 放款或退款金额不可为负", code="NEGATIVE_ESCROW_FLOW")
        if _q2(hold.released_amount + hold.refunded_amount) > _q2(hold.locked_amount):
            raise InvariantError(f"托管单 {hold.escrow_ref} 放款加退款超出锁定总额", code="ESCROW_OVER_DISBURSED")
        if hold.status == "locked":
            key = _acct_key(hold.payer_org, hold.currency)
            rem = _q2(hold.locked_amount - hold.released_amount - hold.refunded_amount)
            expected_locked[key] = _q2(expected_locked.get(key, Decimal("0.00")) + rem)

    for acct in ctx.query(ClearingAccount):
        if acct.available_balance < Decimal("0.00") or acct.escrow_locked_balance < Decimal("0.00"):
            raise InvariantError(
                f"清算账户 {acct.account_key} 余额不可为负 "
                f"(avail={acct.available_balance}, locked={acct.escrow_locked_balance})",
                code="CLEARING_NEGATIVE_BALANCE",
            )
        if acct.status == "closed" and (acct.available_balance != Decimal("0.00") or acct.escrow_locked_balance != Decimal("0.00")):
            raise InvariantError(f"已销户清算账户 {acct.account_key} 余额必须归零", code="CLOSED_CLEARING_NON_ZERO")
        exp = expected_locked.get(acct.account_key, Decimal("0.00"))
        if _q2(acct.escrow_locked_balance) != exp:
            raise InvariantError(
                f"清算账户 {acct.account_key} 托管冻结余额 ({acct.escrow_locked_balance}) 与活跃托管单合计 ({exp}) 不平",
                code="CLEARING_ESCROW_LEDGER_DRIFT",
            )


@mod_clearing.service
class ClearingBankAdminService(Service):
    """清算银行开户与成员管理服务"""

    @op(roles=("ClearingOfficer", "admin"), description="为社会成员开立清算银行资金账户")
    def open_member_account(
        self,
        tx: TxContext,
        org_id: str,
        opening_balance: Decimal = Decimal("0.00"),
        currency: str = "CNY",
    ) -> str:
        ccy = currency.upper()
        key = _acct_key(org_id, ccy)
        if opening_balance < Decimal("0.00"):
            raise InvariantError("开户初始余额不可为负", code="NEGATIVE_OPENING_BALANCE")
        tx.add(
            ClearingAccount(
                account_key=key,
                org_id=org_id,
                currency=ccy,
                available_balance=_q2(opening_balance),
                escrow_locked_balance=Decimal("0.00"),
                status="active",
            )
        )
        return key

    @op(roles=("ClearingOfficer", "admin"), description="凭合规稽核强制执行令扣划违法主体资金至公共财政，不足额则冻结其清算账户")
    def execute_enforcement_levy(
        self,
        tx: TxContext,
        levy_ref: str,
        debtor_org: str,
        treasury_org: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> Decimal:
        existing = tx.get(ClearingTransferRecord, levy_ref)
        if existing is not None:
            return existing.amount
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("强制扣划金额必须大于零", code="INVALID_LEVY_AMOUNT")
        if debtor_org == treasury_org:
            raise InvariantError("被执行主体与国库收款主体不得相同", code="INVALID_LEVY_PARTIES")
        ccy = currency.upper()
        debtor = tx.require(ClearingAccount, _acct_key(debtor_org, ccy))
        treasury = tx.require(ClearingAccount, _acct_key(treasury_org, ccy))
        if debtor.status == "closed":
            raise InvariantError(f"被执行账户 {debtor.account_key} 已销户", code="LEVY_DEBTOR_CLOSED")
        if treasury.status != "active":
            raise InvariantError(f"国库收款账户 {treasury.account_key} 非启用状态", code="LEVY_TREASURY_INACTIVE")
        seized = _q2(min(debtor.available_balance, amt))
        if seized > Decimal("0.00"):
            debtor.available_balance = _q2(debtor.available_balance - seized)
            treasury.available_balance = _q2(treasury.available_balance + seized)
            tx.add(
                ClearingTransferRecord(
                    transfer_ref=levy_ref,
                    commitment_ref=f"LEVY:{levy_ref}",
                    from_org=debtor_org,
                    to_org=treasury_org,
                    currency=ccy,
                    amount=seized,
                    status="settled",
                )
            )
        if seized < amt and debtor.status == "active":
            debtor.status = "frozen"
        return seized


@mod_clearing.service
class StdClearingHouseService(Service, ClearingHouseProtocol):
    """标准跨组织双录清算与担保托管公开服务（实现 proto-clearing@1.0.0）。"""

    @op(description="锁定付款方担保托管资金（按 escrow_ref 幂等）")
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
        if actor.actor_id.startswith("fed:") and actor.actor_id[4:] != payer_org:
            raise PermissionDeniedError(
                f"越权扣划拦截：调用机构 {actor.actor_id[4:]!r} 无权锁定 {payer_org!r} 的托管资金",
                code="UNAUTHORIZED_PAYER_DEBIT",
            )
        existing = tx.get(ClearingEscrowHold, escrow_ref)
        if existing is not None:
            return EscrowLockDTO(**{k: getattr(existing, k) for k in EscrowLockDTO.model_fields})
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("托管金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        ccy = currency.upper()
        payer = tx.require(ClearingAccount, _acct_key(payer_org, ccy))
        tx.require(ClearingAccount, _acct_key(payee_org, ccy))
        if payer.status != "active":
            raise InvariantError(f"付款方清算户 {payer.account_key} 非启用状态", code="PAYER_ACCOUNT_INACTIVE")
        if payer.available_balance < amt:
            raise InvariantError("付款方可用余额不足，无法锁定托管", code="INSUFFICIENT_CLEARING_BALANCE")
        payer.available_balance = _q2(payer.available_balance - amt)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance + amt)
        hold = ClearingEscrowHold(
            escrow_ref=escrow_ref,
            commitment_ref=commitment_ref,
            payer_org=payer_org,
            payee_org=payee_org,
            currency=ccy,
            locked_amount=amt,
            status="locked",
        )
        tx.add(hold)
        return EscrowLockDTO(**{k: getattr(hold, k) for k in EscrowLockDTO.model_fields})

    @op(description="凭交割凭证释放托管资金给收款方，余款自动退回付款方")
    def release_escrow(
        self,
        tx: TxContext,
        escrow_ref: str,
        claim_amount: Decimal,
        delivery_proof_ref: str = "",
    ) -> EscrowLockDTO:
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "locked":
            return EscrowLockDTO(**{k: getattr(hold, k) for k in EscrowLockDTO.model_fields})
        claim = _q2(claim_amount)
        if claim < Decimal("0.00") or claim > hold.locked_amount:
            raise InvariantError("放款金额超出托管锁定上限", code="ESCROW_CLAIM_OUT_OF_RANGE")
        refund = _q2(hold.locked_amount - claim)
        payer = tx.require(ClearingAccount, _acct_key(hold.payer_org, hold.currency))
        payee = tx.require(ClearingAccount, _acct_key(hold.payee_org, hold.currency))
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - hold.locked_amount)
        payee.available_balance = _q2(payee.available_balance + claim)
        if refund > Decimal("0.00"):
            payer.available_balance = _q2(payer.available_balance + refund)
        hold.released_amount = claim
        hold.refunded_amount = refund
        hold.delivery_proof_ref = delivery_proof_ref
        hold.status = "settled"
        return EscrowLockDTO(**{k: getattr(hold, k) for k in EscrowLockDTO.model_fields})

    @op(description="将托管锁定资金退回付款方")
    def refund_escrow(
        self,
        tx: TxContext,
        escrow_ref: str,
        refund_amount: Decimal,
        reason: str = "",
    ) -> EscrowLockDTO:
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "locked":
            return EscrowLockDTO(**{k: getattr(hold, k) for k in EscrowLockDTO.model_fields})
        ref_amt = _q2(refund_amount)
        if ref_amt <= Decimal("0.00") or ref_amt > hold.locked_amount:
            raise InvariantError("托管退款金额越界", code="ESCROW_REFUND_OUT_OF_RANGE")
        payer = tx.require(ClearingAccount, _acct_key(hold.payer_org, hold.currency))
        payee = tx.require(ClearingAccount, _acct_key(hold.payee_org, hold.currency))
        keep_for_payee = _q2(hold.locked_amount - ref_amt)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - hold.locked_amount)
        payer.available_balance = _q2(payer.available_balance + ref_amt)
        if keep_for_payee > Decimal("0.00"):
            payee.available_balance = _q2(payee.available_balance + keep_for_payee)
        hold.refunded_amount = ref_amt
        hold.released_amount = keep_for_payee
        hold.status = "refunded"
        return EscrowLockDTO(**{k: getattr(hold, k) for k in EscrowLockDTO.model_fields})

    @op(description="执行成员间原子实时清算划转（按 transfer_ref 幂等）")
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
        if actor.actor_id.startswith("fed:") and actor.actor_id[4:] != from_org:
            raise PermissionDeniedError(
                f"越权扣划拦截：调用机构 {actor.actor_id[4:]!r} 无权划转 {from_org!r} 的清算资金",
                code="UNAUTHORIZED_PAYER_DEBIT",
            )
        existing = tx.get(ClearingTransferRecord, transfer_ref)
        if existing is not None:
            return ClearingTransferDTO(**{k: getattr(existing, k) for k in ClearingTransferDTO.model_fields})
        amt = _q2(amount)
        if amt <= Decimal("0.00"):
            raise InvariantError("清算划转金额必须大于零", code="INVALID_TRANSFER_AMOUNT")
        if from_org == to_org:
            raise InvariantError("付款机构与收款机构不得相同", code="SELF_TRANSFER_FORBIDDEN")
        ccy = currency.upper()
        payer = tx.require(ClearingAccount, _acct_key(from_org, ccy))
        payee = tx.require(ClearingAccount, _acct_key(to_org, ccy))
        if payer.status != "active" or payee.status != "active":
            raise InvariantError("划转双方清算账户均须处于启用状态", code="CLEARING_ACCOUNT_INACTIVE")
        if payer.available_balance < amt:
            raise InvariantError(
                f"付款方 {from_org} 可用余额 ({payer.available_balance}) 不足支付 {amt}",
                code="INSUFFICIENT_CLEARING_BALANCE",
            )
        payer.available_balance = _q2(payer.available_balance - amt)
        payee.available_balance = _q2(payee.available_balance + amt)
        rec = ClearingTransferRecord(
            transfer_ref=transfer_ref,
            commitment_ref=commitment_ref,
            from_org=from_org,
            to_org=to_org,
            currency=ccy,
            amount=amt,
            status="settled",
        )
        tx.add(rec)
        return ClearingTransferDTO(**{k: getattr(rec, k) for k in ClearingTransferDTO.model_fields})

    @op(readonly=True, description="查询成员机构当前可用清算余额")
    def get_balance(self, tx: ReadContext, org_id: str, currency: str = "CNY") -> Decimal:
        acct = tx.require(ClearingAccount, _acct_key(org_id, currency))
        return acct.available_balance


@mod_clearing.role
class ClearingOfficer(Role):
    """清算运营官：负责成员开户、异常冻结解冻与差错流水冲正。"""

    allowed_actions = (
        ClearingBankAdminService.open_member_account,
        ClearingBankAdminService.execute_enforcement_levy,
        ClearingAccount.freeze,
        ClearingAccount.unfreeze,
        ClearingAccount.close_account,
        ClearingTransferRecord.reverse,
    )

    @sop(trigger="新成员入网开户、账户风控冻结或差错划转冲正")
    def manage_clearing_accounts(self) -> str:
        """核验成员资质与托管余额后维护清算账户，确保全行双录总账零差错。"""
        return "核验成员账户与托管平账后办理清算业务。"


clearing_bank.flow(
    "clearing_flow",
    title="跨组织双录清算与担保托管主流程",
    description="清算成员开户、担保托管锁资放款与原子清算划转双录守恒闭环",
    entities=(ClearingAccount, ClearingEscrowHold, ClearingTransferRecord),
    roles=(ClearingOfficer,),
)

__all__ = [
    "clearing_bank",
    "ClearingAccount",
    "ClearingEscrowHold",
    "ClearingTransferRecord",
    "ClearingBankAdminService",
    "StdClearingHouseService",
    "ClearingOfficer",
]
