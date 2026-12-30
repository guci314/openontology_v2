"""公共清算银行本体（Pure PIM）—— 同时服务第一步标准供应链清算与第二步零知识自然语言防幻觉托管。

包含 3 个核心业务对象 + 1 个核心服务 + 1 个公开只读验真服务 + 2 个业务岗位 + 3 条刚性金融红线 + 4 张只读 KPI：
- ``BankAccount``（kind="ledger"）：成员银行账户（企业/自然人），维护可用余额与托管冻结余额；
- ``EscrowVoucher``（kind="document"）：限定付款方、收款方与最高额度的担保托管凭证（`LOCKED -> RELEASED / REFUNDED`）；
- ``ClearingEntry``（kind="document"）：不可篡改的跨主体清算过账流水记录；
- ``BankTreasuryService``（内部服务）：开户入金、锁资签发托管码、验货放款、撤单退款、直接划转与 4 张银行宏观只读 KPI；
- ``BankPublicVerifyService``（public=True）：供外部陌生企业仅凭托管凭证号只读核验“是否真实有效、收款方是否匹配、锁定额度是多少”，严禁暴露任何账户总余额。

零数据库、零网络、零运行态耦合。
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    field,
    op,
    sop,
)

_ZERO = Decimal("0.00")


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


sc_clearing_bank = Ontology(
    "sc_clearing_bank",
    description="供应链公共清算银行：成员存款托管、限定额度与收款方的担保托管凭证、全行四式货币守恒清分",
)


@sc_clearing_bank.entity(kind="ledger")
class BankAccount(Entity):
    """成员清算账户台账：维护企业或自然人的期初发行入金、可用余额与担保托管冻结余额。"""

    account_id: str = field(primary_key=True, description="银行账号（如 ACCT-FARM / ACCT-ROAST / ACCT-CAFE）")
    holder_name: str = field(description="开户主体名称")
    holder_kind: str = field(
        default="enterprise",
        choices=("enterprise", "individual", "institution"),
        choice_labels={"enterprise": "企业法人", "individual": "自然人", "institution": "公共机构"},
        index=True,
        description="主体类型",
    )
    initial_minted: Decimal = field(default=_ZERO, description="期初发行入金（元）")
    available_balance: Decimal = field(default=_ZERO, description="可用存款余额（元）")
    escrow_locked: Decimal = field(default=_ZERO, description="担保托管冻结余额（元）")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "FROZEN", "CLOSED"),
        choice_labels={"ACTIVE": "正常启用", "FROZEN": "已冻结", "CLOSED": "已销户"},
        index=True,
        description="账户状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("FROZEN", "CLOSED"),
        "FROZEN": ("ACTIVE", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "正常启用",
        "FROZEN": "已冻结",
        "CLOSED": "已销户",
    }


@sc_clearing_bank.entity(kind="document")
class EscrowVoucher(Entity):
    """跨主体担保托管凭证：锁定买方资金，限定收款方与上限金额，防止跨企业协作中的口头幻觉或盗刷。"""

    escrow_code: str = field(primary_key=True, auto_generate=True, id_prefix="ESC-", description="托管凭证号")
    payer_account_id: Ref[BankAccount] = field(index=True, description="付款方银行账号")
    payee_account_id: Ref[BankAccount] = field(index=True, description="限定收款方银行账号")
    reference_no: str = field(index=True, description="关联商业单号或洽谈参考号")
    locked_amount: Decimal = field(description="初始锁定金额（元）")
    released_amount: Decimal = field(default=_ZERO, description="实际已放款金额（元）")
    refunded_amount: Decimal = field(default=_ZERO, description="已退回付款方金额（元）")
    delivery_proof: str = field(default="", description="放款交割凭证或退款原因")
    status: str = field(
        default="LOCKED",
        choices=("LOCKED", "RELEASED", "REFUNDED"),
        choice_labels={"LOCKED": "担保锁资中", "RELEASED": "已放款结清", "REFUNDED": "已全额解冻退回"},
        index=True,
        description="托管状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "LOCKED": ("RELEASED", "REFUNDED"),
        "RELEASED": (),
        "REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "LOCKED": "担保锁资中",
        "RELEASED": "已放款结清",
        "REFUNDED": "已全额解冻退回",
    }


@sc_clearing_bank.entity(kind="document")
class ClearingEntry(Entity):
    """银行清分过账流水单：记录每一笔托管放款或原子划转的借贷对应关系。"""

    entry_id: str = field(primary_key=True, auto_generate=True, id_prefix="CLR-", description="清分流水号")
    idempotency_key: str = field(index=True, description="跨世界幂等键")
    payer_account_id: Ref[BankAccount] = field(index=True, description="付款方账号")
    payee_account_id: Ref[BankAccount] = field(index=True, description="收款方账号")
    escrow_code: str = field(default="", index=True, description="关联托管凭证号")
    amount: Decimal = field(description="清分金额（元）")
    memo: str = field(default="", description="清分摘要")
    status: str = field(
        default="SETTLED",
        choices=("SETTLED",),
        choice_labels={"SETTLED": "已最终清分"},
        index=True,
        description="清分状态",
    )


@sc_clearing_bank.invariant(
    code="BANK_ACCOUNT_NON_NEGATIVE_AND_CONSERVATION",
    description="清算银行全行货币总量守恒红线：所有成员可用余额加托管冻结余额必须严格等于全行期初发行入金总和，且各账户余额非负",
)
def inv_bank_total_money_conservation(ctx: ReadContext) -> None:
    accounts = list(ctx.query(BankAccount))
    total_minted = _ZERO
    total_held = _ZERO
    for acct in accounts:
        if _q2(acct.available_balance) < _ZERO or _q2(acct.escrow_locked) < _ZERO or _q2(acct.initial_minted) < _ZERO:
            raise InvariantError(f"银行账户 {acct.account_id} 出现非法负余额", code="BANK_NEGATIVE_BALANCE")
        total_minted = _q2(total_minted + acct.initial_minted)
        total_held = _q2(total_held + acct.available_balance + acct.escrow_locked)
    if total_held != total_minted:
        raise InvariantError(
            f"全行货币守恒失衡：当前持仓总额 {total_held:.2f} != 期初发行总额 {total_minted:.2f}",
            code="BANK_MONETARY_CONSERVATION_BROKEN",
        )


@sc_clearing_bank.invariant(
    code="BANK_ESCROW_MATCHES_LOCKED_BALANCE",
    description="托管凭证与账户冻结余额 1:1 守恒红线：每个账户的托管冻结余额必须严格等于该账户名下所有在途托管凭证锁定金额之和",
)
def inv_bank_escrow_matches_locked_balance(ctx: ReadContext) -> None:
    locked_by_payer: dict[str, Decimal] = {}
    for ev in ctx.query(EscrowVoucher):
        if _q2(ev.locked_amount) <= _ZERO:
            raise InvariantError(f"托管凭证 {ev.escrow_code} 锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if ev.status == "LOCKED":
            locked_by_payer[ev.payer_account_id] = _q2(
                locked_by_payer.get(ev.payer_account_id, _ZERO) + ev.locked_amount
            )
        elif ev.status == "RELEASED":
            if _q2(ev.released_amount + ev.refunded_amount) != _q2(ev.locked_amount):
                raise InvariantError(
                    f"托管凭证 {ev.escrow_code} 放款与退余之和不等于初始锁资额",
                    code="ESCROW_SETTLEMENT_MISMATCH",
                )
        elif ev.status == "REFUNDED":
            if _q2(ev.refunded_amount) != _q2(ev.locked_amount) or _q2(ev.released_amount) != _ZERO:
                raise InvariantError(
                    f"托管凭证 {ev.escrow_code} 退回金额异常",
                    code="ESCROW_REFUND_MISMATCH",
                )
    for acct in ctx.query(BankAccount):
        expected_locked = locked_by_payer.get(acct.account_id, _ZERO)
        if _q2(acct.escrow_locked) != expected_locked:
            raise InvariantError(
                f"账户 {acct.account_id} 托管冻结余额 {acct.escrow_locked:.2f} != 有效托管单合计 {expected_locked:.2f}",
                code="ESCROW_ACCOUNT_MISMATCH",
            )


@sc_clearing_bank.service
class BankTreasuryService(Service):
    """公共清算银行核心清分与担保托管服务。"""

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def open_member_account(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[str, field(description="银行账号（如 ACCT-FARM）")],
        holder_name: Annotated[str, field(description="开户主体名称")],
        initial_deposit: Annotated[Decimal, field(default=_ZERO, description="期初发行入金（元）")] = _ZERO,
        holder_kind: Annotated[
            str,
            field(
                default="enterprise",
                choices=("enterprise", "individual", "institution"),
                choice_labels={"enterprise": "企业法人", "individual": "自然人", "institution": "公共机构"},
                description="主体类型",
            ),
        ] = "enterprise",
    ) -> dict[str, Any]:
        """开设成员清算账户：核定开户主体并登记期初基础货币入金。"""
        aid = account_id.strip()
        hname = holder_name.strip()
        if not aid or not hname:
            raise InvariantError("银行账号与开户主体名称不能为空", code="ACCOUNT_INFO_REQUIRED")
        if tx.get(BankAccount, aid) is not None:
            raise InvariantError(f"银行账号 {aid} 已存在，请勿重复开户", code="ACCOUNT_ALREADY_EXISTS")
        amt = _q2(initial_deposit)
        if amt < _ZERO:
            raise InvariantError("期初入金不得为负", code="BANK_NEGATIVE_BALANCE")
        tx.add(
            BankAccount(
                account_id=aid,
                holder_name=hname,
                holder_kind=holder_kind,
                initial_minted=amt,
                available_balance=amt,
                escrow_locked=_ZERO,
                status="ACTIVE",
            )
        )
        return {"银行账号": aid, "开户主体": hname, "可用余额（元）": f"{amt:.2f}"}

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def set_account_status(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref[BankAccount], field(description="目标银行账号")],
        target_status: Annotated[
            str,
            field(
                choices=("ACTIVE", "FROZEN"),
                choice_labels={"ACTIVE": "正常启用", "FROZEN": "冻结账户"},
                description="目标状态",
            ),
        ],
    ) -> dict[str, str]:
        """调整账户冻结或启用状态：风控合规需要时冻结或解冻清算账户。"""
        acct = tx.require(BankAccount, account_id)
        if acct.status == "CLOSED":
            raise InvariantError(f"账户 {acct.account_id} 已销户，不可变更状态", code="ACCOUNT_CLOSED")
        if target_status not in ("ACTIVE", "FROZEN"):
            raise InvariantError("账户状态仅支持启用或冻结", code="INVALID_ACCOUNT_STATUS")
        if acct.status == target_status:
            raise InvariantError(f"账户 {acct.account_id} 已处于目标状态", code="ACCOUNT_STATUS_UNCHANGED")
        acct.status = "ACTIVE" if target_status == "ACTIVE" else "FROZEN"
        return {"银行账号": acct.account_id, "当前状态": BankAccount.__state_labels__[acct.status]}

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def close_member_account(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref[BankAccount], field(description="待销户银行账号")],
    ) -> dict[str, str]:
        """注销零余额成员账户：仅当可用余额与托管冻结余额均为 0.00 时允许销户。"""
        acct = tx.require(BankAccount, account_id)
        if acct.status == "CLOSED":
            raise InvariantError(f"账户 {acct.account_id} 已销户", code="ACCOUNT_CLOSED")
        if _q2(acct.available_balance) != _ZERO or _q2(acct.escrow_locked) != _ZERO:
            raise InvariantError(f"账户 {acct.account_id} 仍有余额或托管冻结资金，禁止销户", code="ACCOUNT_NON_ZERO")
        acct.status = "CLOSED"
        return {"银行账号": acct.account_id, "当前状态": "已销户"}

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def lock_escrow(
        self,
        tx: TxContext,
        *,
        payer_account_id: Annotated[Ref[BankAccount], field(description="付款方账号")],
        payee_account_id: Annotated[Ref[BankAccount], field(description="限定收款方账号")],
        amount: Annotated[Decimal, field(description="担保锁定金额（元）")],
        reference_no: Annotated[str, field(description="关联采购单或洽谈参考号")],
        escrow_code: Annotated[str, field(default="", description="可选指定托管凭证号（留空自动生成）")] = "",
    ) -> dict[str, Any]:
        """签发担保托管凭证：原子扣减付款方可用余额并锁入托管冻结余额，严禁超额透支。"""
        payer = tx.require(BankAccount, payer_account_id)
        payee = tx.require(BankAccount, payee_account_id)
        if payer.account_id == payee.account_id:
            raise InvariantError("付款方与收款方不能为同一银行账户", code="SAME_ACCOUNT_ESCROW")
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("付款方或收款方银行账户处于冻结状态，禁止锁资", code="ACCOUNT_FROZEN")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("托管锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if _q2(payer.available_balance) < amt:
            raise InvariantError(
                f"付款方 {payer.holder_name} 可用余额 {payer.available_balance:.2f} 元不足锁定 {amt:.2f} 元",
                code="INSUFFICIENT_BANK_BALANCE",
            )
        ref_clean = reference_no.strip()
        if not ref_clean:
            raise InvariantError("关联业务参考号不能为空", code="REFERENCE_NO_REQUIRED")
        code = escrow_code.strip() or tx.generate_id(EscrowVoucher)
        if tx.get(EscrowVoucher, code) is not None:
            raise InvariantError(f"托管凭证号 {code} 已存在，请勿重复使用", code="ESCROW_CODE_ALREADY_EXISTS")
        payer.available_balance = _q2(payer.available_balance - amt)
        payer.escrow_locked = _q2(payer.escrow_locked + amt)
        tx.add(
            EscrowVoucher(
                escrow_code=code,
                payer_account_id=payer.account_id,
                payee_account_id=payee.account_id,
                reference_no=ref_clean,
                locked_amount=amt,
                released_amount=_ZERO,
                refunded_amount=_ZERO,
                status="LOCKED",
            )
        )
        return {
            "托管凭证号": code,
            "付款方": payer.holder_name,
            "收款方": payee.holder_name,
            "锁定金额（元）": f"{amt:.2f}",
            "付款方剩余可用（元）": f"{payer.available_balance:.2f}",
        }

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def release_escrow(
        self,
        tx: TxContext,
        *,
        escrow_code: Annotated[Ref.where(EscrowVoucher, status="LOCKED", price_field="locked_amount"), field(description="待放款的托管凭证")],
        release_amount: Annotated[Decimal, field(description="实付放款金额（元，不得超过锁定金额）")],
        delivery_proof: Annotated[str, field(description="验收入库交割凭证号")],
        idempotency_key: Annotated[str, field(default="", description="跨世界幂等键（可选）")] = "",
    ) -> dict[str, Any]:
        """凭交割凭证放款清分：将实付金额原子转入收款方账户，如有结余自动解冻退回付款方。"""
        ev = tx.require(EscrowVoucher, escrow_code)
        if ev.status != "LOCKED":
            raise InvariantError(f"托管凭证 {ev.escrow_code} 非锁资状态，不可重复放款", code="ESCROW_NOT_LOCKED")
        rel = _q2(release_amount)
        if rel <= _ZERO or rel > _q2(ev.locked_amount):
            raise InvariantError(
                f"放款金额 {rel:.2f} 必须大于零且不超过锁定金额 {ev.locked_amount:.2f}",
                code="ESCROW_RELEASE_OUT_OF_BOUNDS",
            )
        proof = delivery_proof.strip()
        if not proof:
            raise InvariantError("放款必须附带明确交割/验收凭证号", code="DELIVERY_PROOF_REQUIRED")
        payer = tx.require(BankAccount, ev.payer_account_id)
        payee = tx.require(BankAccount, ev.payee_account_id)
        remainder = _q2(ev.locked_amount - rel)
        payer.escrow_locked = _q2(payer.escrow_locked - ev.locked_amount)
        payer.available_balance = _q2(payer.available_balance + remainder)
        payee.available_balance = _q2(payee.available_balance + rel)
        ev.released_amount = rel
        ev.refunded_amount = remainder
        ev.delivery_proof = proof
        ev.status = "RELEASED"
        entry_id = tx.generate_id(ClearingEntry)
        tx.add(
            ClearingEntry(
                entry_id=entry_id,
                idempotency_key=idempotency_key.strip() or f"REL-{ev.escrow_code}",
                payer_account_id=payer.account_id,
                payee_account_id=payee.account_id,
                escrow_code=ev.escrow_code,
                amount=rel,
                memo=f"托管放款({ev.reference_no}/{proof})",
                status="SETTLED",
            )
        )
        return {
            "清分流水号": entry_id,
            "托管凭证号": ev.escrow_code,
            "实付收款方（元）": f"{rel:.2f}",
            "结余退回付款方（元）": f"{remainder:.2f}",
            "收款方新余额（元）": f"{payee.available_balance:.2f}",
        }

    @op(readonly=False, roles=("ClearingOfficerRole", "admin"))
    def refund_escrow(
        self,
        tx: TxContext,
        *,
        escrow_code: Annotated[Ref.where(EscrowVoucher, status="LOCKED", price_field="locked_amount"), field(description="待解冻退回的托管凭证")],
        reason: Annotated[str, field(description="撤单或拒单退回原因")],
    ) -> dict[str, Any]:
        """全额解冻退回托管资金：卖方拒单或协商取消时原路恢复付款方可用余额。"""
        ev = tx.require(EscrowVoucher, escrow_code)
        if ev.status != "LOCKED":
            raise InvariantError(f"托管凭证 {ev.escrow_code} 非锁资状态，无法退回", code="ESCROW_NOT_LOCKED")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("退回原因不能为空", code="REFUND_REASON_REQUIRED")
        payer = tx.require(BankAccount, ev.payer_account_id)
        amt = _q2(ev.locked_amount)
        payer.escrow_locked = _q2(payer.escrow_locked - amt)
        payer.available_balance = _q2(payer.available_balance + amt)
        ev.refunded_amount = amt
        ev.delivery_proof = clean_reason
        ev.status = "REFUNDED"
        return {
            "托管凭证号": ev.escrow_code,
            "退回金额（元）": f"{amt:.2f}",
            "付款方可用余额（元）": f"{payer.available_balance:.2f}",
        }

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=BankAccount, roles=("ClearingOfficerRole", "admin"))
    def kpi_total_deposits(self, ctx: ReadContext) -> Decimal:
        """全行存款总额：所有成员可用余额与担保托管冻结余额之和（宏观基础货币存量）。"""
        return sum((_q2(a.available_balance + a.escrow_locked) for a in ctx.query(BankAccount)), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=EscrowVoucher, roles=("ClearingOfficerRole", "admin"))
    def kpi_in_escrow_amount(self, ctx: ReadContext) -> Decimal:
        """在途担保托管额：当前处于锁定待交割放款状态的托管资金总额。"""
        return sum((_q2(e.locked_amount) for e in ctx.query(EscrowVoucher, status="LOCKED")), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="元", kpi_entity=ClearingEntry, roles=("ClearingOfficerRole", "admin"))
    def kpi_total_cleared_volume(self, ctx: ReadContext) -> Decimal:
        """累计清分总额：全行已完成最终放款划转的跨主体清分流水总额。"""
        return sum((_q2(c.amount) for c in ctx.query(ClearingEntry, status="SETTLED")), _ZERO)

    @op(readonly=True, kpi=True, kpi_unit="元", roles=("ClearingOfficerRole", "admin"))
    def kpi_conservation_drift(self, ctx: ReadContext) -> Decimal:
        """货币守恒偏差：全行持仓总额减期初发行总额的偏差（健康值恒为 0.00）。"""
        accounts = list(ctx.query(BankAccount))
        minted = sum((_q2(a.initial_minted) for a in accounts), _ZERO)
        held = sum((_q2(a.available_balance + a.escrow_locked) for a in accounts), _ZERO)
        return _q2(held - minted)


@sc_clearing_bank.service
class BankPublicVerifyService(Service):
    """对外公开托管凭证核验服务（Provides）：仅核验单张托管凭证的真伪、收款方与锁资额，绝不泄露任何账户余额。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("PublicVerifyRole", "ClearingOfficerRole", "admin"))
    def verify_escrow_voucher(
        self,
        ctx: ReadContext,
        *,
        escrow_code: Annotated[str, field(description="待核验的担保托管凭证号（如 ESC-001）")],
        expected_payee_account_id: Annotated[str, field(default="", description="预期收款方银行账号（可选校验）")] = "",
    ) -> dict[str, Any]:
        """核验担保托管凭证真伪与锁定金额（零余额隐私泄露）。"""
        code = escrow_code.strip()
        ev = ctx.get(EscrowVoucher, code)
        if ev is None:
            return {"有效": False, "原因": f"未找到托管凭证 {code}"}
        exp_payee = expected_payee_account_id.strip()
        if exp_payee and ev.payee_account_id != exp_payee:
            return {
                "有效": False,
                "托管凭证号": ev.escrow_code,
                "原因": f"收款方不匹配（凭证限定收款方为 {ev.payee_account_id}，非 {exp_payee}）",
            }
        return {
            "有效": ev.status == "LOCKED",
            "托管凭证号": ev.escrow_code,
            "付款方账号": ev.payer_account_id,
            "限定收款方账号": ev.payee_account_id,
            "锁定金额（元）": f"{ev.locked_amount:.2f}",
            "托管状态": EscrowVoucher.__state_labels__.get(ev.status, ev.status),
        }


@sc_clearing_bank.role(label="清算专员")
class ClearingOfficerRole(Role):
    """公共清算银行清算专员：负责成员开户、担保托管锁资、验货放款清分、拒单退款与全行货币守恒监控。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BankTreasuryService.open_member_account",
        "BankTreasuryService.set_account_status",
        "BankTreasuryService.close_member_account",
        "BankTreasuryService.lock_escrow",
        "BankTreasuryService.release_escrow",
        "BankTreasuryService.refund_escrow",
    )
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "BankTreasuryService.kpi_total_deposits",
        "BankTreasuryService.kpi_in_escrow_amount",
        "BankTreasuryService.kpi_total_cleared_volume",
        "BankTreasuryService.kpi_conservation_drift",
        "BankPublicVerifyService.verify_escrow_voucher",
    )

    @sop(trigger="成员开户、担保托管锁资、交割放款与货币守恒核对")
    def guide(self) -> str:
        """1. 为供应链成员开设清算账户并登记期初入金；2. 交易下单前锁资签发限定收款方与上限额度的托管凭证；3. 凭买方验收入库凭证放款，遇卖方拒单或取消全额解冻退回，确保全行守恒偏差恒为 0.00。"""
        return "严守全行货币总量守恒与托管 1:1 对应红线"


@sc_clearing_bank.role(public=True, label="托管核验柜台")
class PublicVerifyRole(Role):
    """对外公开托管凭证核验岗（public=True）：仅开放托管单真伪与额度核验，严禁触碰任何账户存款余额。"""

    allowed_actions: ClassVar[tuple[str, ...]] = ()
    allowed_readonly_services: ClassVar[tuple[str, ...]] = (
        "BankPublicVerifyService.verify_escrow_voucher",
    )

    @sop(trigger="外部交易对手核验银行担保托管凭证真伪与锁资额度时")
    def guide(self) -> str:
        """仅凭托管凭证号与预期收款方账号核验托管有效性、锁资金额与当前状态，严禁透露任何成员存款总余额。"""
        return "只核验单张托管凭证，绝不泄露成员账户余额"


__all__ = [
    "sc_clearing_bank",
    "BankAccount",
    "EscrowVoucher",
    "ClearingEntry",
    "BankTreasuryService",
    "BankPublicVerifyService",
    "ClearingOfficerRole",
    "PublicVerifyRole",
]
