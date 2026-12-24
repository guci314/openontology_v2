"""OpenOntology Standard Library — L1 Record-to-Report / General Ledger Pack (``general_ledger``).

Extends ``party_catalog`` monotonically (diamond-safe) and brings full double-entry
accounting & irreversible fiscal period closing (v1 ``std_r2r`` superset) into v2 pure PIM:
* ``FiscalPeriod``         -- Irreversible ``open -> closing -> closed`` accounting period
* ``GlAccount``            -- Five-category general ledger account (``ASSET|LIABILITY|EQUITY|REVENUE|EXPENSE``)
* ``JournalEntry``         -- Double-entry journal voucher with manual-threshold approval WorkItem & red reversal
* ``TrialBalanceSnapshot`` -- Immutable period-end verification proof enforcing ``ASSET + EXPENSE == LIABILITY + EQUITY + REVENUE``
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, ClassVar

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    WorkItem,
    action,
    field,
    op,
    skill,
    sop,
)
from .party_catalog import AccountingEntity, party_catalog

MANUAL_JOURNAL_APPROVAL_THRESHOLD = Decimal("5000.00")
_GL_CATEGORIES = ("ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE")
_GL_NORMAL_SIDES = ("DEBIT", "CREDIT")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class GlDirectorOrgan(AgentInterface):
    """大额手工总账凭证财务总监审批终端"""

    @skill
    def review_manual_journal(self) -> str: ...


general_ledger = Ontology(
    "std_general_ledger",
    description="标准复式总账与财务关账（R2R）：多法人会计期间、五大类总账科目、复式凭证过账红冲与试算平衡关账",
    extends=(party_catalog,),
)
general_ledger.use(GlDirectorOrgan, trust="organ")

mod_r2r = general_ledger.module(
    "general_ledger",
    label="复式总账与关账 R2R",
    description="会计期间管理、五大类总账科目、复式记账凭证过账与红字冲正及试算平衡快照关账闭环",
)


def _compute_tb_dict(ctx: ReadContext, entity_id: str, period_id: str = "") -> dict[str, Any]:
    accounts = [a for a in ctx.query(GlAccount) if a.entity_id == entity_id]
    tot_debit = _q2(sum((a.debit_total for a in accounts), Decimal("0.00")))
    tot_credit = _q2(sum((a.credit_total for a in accounts), Decimal("0.00")))
    nets: dict[str, Decimal] = {k: Decimal("0.00") for k in _GL_CATEGORIES}
    for acc in accounts:
        if acc.category in ("ASSET", "EXPENSE"):
            nets[acc.category] = _q2(nets[acc.category] + acc.debit_total - acc.credit_total)
        else:
            nets[acc.category] = _q2(nets[acc.category] + acc.credit_total - acc.debit_total)
    lhs = _q2(nets["ASSET"] + nets["EXPENSE"])
    rhs = _q2(nets["LIABILITY"] + nets["EQUITY"] + nets["REVENUE"])
    entries = [
        e
        for e in ctx.query(JournalEntry)
        if e.entity_id == entity_id
        and (not period_id or e.period_id == period_id)
        and e.status in ("posted", "reversed")
    ]
    return {
        "entity_id": entity_id,
        "period_id": period_id,
        "account_count": len(accounts),
        "entry_count": len(entries),
        "total_debit": str(tot_debit),
        "total_credit": str(tot_credit),
        "is_balanced": tot_debit == tot_credit,
        "asset_plus_expense": str(lhs),
        "liability_equity_revenue": str(rhs),
        "accounting_equation_holds": lhs == rhs,
        "category_nets": {k: str(v) for k, v in nets.items()},
    }


@mod_r2r.entity
class GlManualApprovalWorkItem(WorkItem):
    """大额手工总账凭证审批待办：无来源业务事件且达到审批阈值的手工凭证自动送财务总监审核。"""

    entry_id: str = field(index=True, description="记账凭证号")


@mod_r2r.entity(kind="master", archetype="policy")
class FiscalPeriod(Entity):
    """标准会计期间：单向不可逆关账状态机（open -> closing -> closed），关账后严禁过账与红冲。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("closing", "closed"),
        "closing": ("closed",),
        "closed": (),
    }

    period_id: str = field(primary_key=True, description="会计期间编号")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    start_date: str = field(description="期间开始日期")
    end_date: str = field(description="期间结束日期")
    status: str = field(default="open", index=True, description="期间状态")

    @action(roles=("ChiefAccountant", "admin"), description="启动会计期间结账，冻结日常凭证过账")
    def start_closing(self) -> None:
        if self.status != "open":
            raise InvariantError(f"会计期间 {self.period_id} 非开放状态，无法启动结账", code="PERIOD_NOT_OPEN")
        self.status = "closing"

    @action(roles=("ChiefAccountant", "admin"), description="校验全法人试算平衡与会计恒等式并正式不可逆关账")
    def close_period(self, tx: TxContext, snapshot_id: str = "") -> str:
        if self.status not in ("open", "closing"):
            raise InvariantError(f"会计期间 {self.period_id} 已关账", code="PERIOD_ALREADY_CLOSED")
        tb = _compute_tb_dict(tx, self.entity_id, self.period_id)
        if not tb["is_balanced"] or not tb["accounting_equation_holds"]:
            raise InvariantError(
                f"法人 {self.entity_id} 试算不平衡（借 {tb['total_debit']} != 贷 {tb['total_credit']}），禁止关账",
                code="TRIAL_BALANCE_UNBALANCED",
            )
        sid = snapshot_id.strip() or f"TBS-{self.entity_id}-{self.period_id}"
        tx.add(
            TrialBalanceSnapshot(
                snapshot_id=sid,
                entity_id=self.entity_id,
                period_id=self.period_id,
                total_debit=Decimal(tb["total_debit"]),
                total_credit=Decimal(tb["total_credit"]),
                is_balanced=True,
                entry_count=int(tb["entry_count"]),
                status="verified",
            )
        )
        self.status = "closed"
        return sid


@mod_r2r.entity(kind="ledger")
class GlAccount(Entity):
    """标准总账会计科目台账：按法人主体与五大类别维护累计借贷发生额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("frozen", "closed"),
        "frozen": ("active", "closed"),
        "closed": (),
    }

    account_code: str = field(primary_key=True, description="会计科目编码")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    name: str = field(description="科目名称")
    category: str = field(index=True, description="科目五大类别")
    normal_side: str = field(description="余额正常方向")
    debit_total: Decimal = field(default=Decimal("0.00"), description="累计借方发生额")
    credit_total: Decimal = field(default=Decimal("0.00"), description="累计贷方发生额")
    status: str = field(default="active", index=True, description="科目状态")

    @action(roles=("ChiefAccountant", "admin"), description="冻结总账科目")
    def freeze(self) -> None:
        if self.status != "active":
            raise InvariantError(f"科目 {self.account_code} 非启用状态", code="GL_ACCOUNT_NOT_ACTIVE")
        self.status = "frozen"

    @action(roles=("ChiefAccountant", "admin"), description="解冻恢复总账科目")
    def unfreeze(self) -> None:
        if self.status != "frozen":
            raise InvariantError(f"科目 {self.account_code} 非冻结状态", code="GL_ACCOUNT_NOT_FROZEN")
        self.status = "active"

    @action(roles=("ChiefAccountant", "admin"), description="结清余额后关闭总账科目")
    def close_account(self) -> None:
        if _q2(self.debit_total) != _q2(self.credit_total):
            raise InvariantError(f"科目 {self.account_code} 仍有未结清余额，禁止停用销户", code="GL_ACCOUNT_NON_ZERO")
        self.status = "closed"


@mod_r2r.entity(kind="document")
class JournalEntry(Entity):
    """标准复式记账凭证：已过账凭证不可直接修改删除，仅允许在开放期间红字冲正。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("pending_approval", "posted", "cancelled"),
        "pending_approval": ("posted", "cancelled"),
        "posted": ("reversed",),
        "reversed": (),
        "cancelled": (),
    }

    entry_id: str = field(primary_key=True, description="记账凭证号")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    period_id: Ref[FiscalPeriod] = field(index=True, description="所属会计期间")
    source_event_ref: str = field(default="", index=True, description="来源业务履约单号（为空表示手工调账）")
    debit_account_code: Ref[GlAccount] = field(index=True, description="借方总账科目")
    credit_account_code: Ref[GlAccount] = field(index=True, description="贷方总账科目")
    amount: Decimal = field(description="凭证记账金额")
    memo: str = field(default="", description="凭证摘要")
    reversal_of: str = field(default="", index=True, description="被红冲原凭证号")
    status: str = field(default="draft", index=True, description="凭证状态")

    @action(roles=("ChiefAccountant", "admin"), description="复式总账凭证过账：校验同法人/开放期间，大额手工调账自动送批")
    def post(self, tx: TxContext, actor: Actor) -> str:
        if self.status != "draft":
            raise InvariantError(f"凭证 {self.entry_id} 仅草稿状态可过账", code="ENTRY_NOT_DRAFT")
        debit_acc = tx.require(GlAccount, self.debit_account_code)
        credit_acc = tx.require(GlAccount, self.credit_account_code)
        period = tx.require(FiscalPeriod, self.period_id)
        if (
            debit_acc.entity_id != self.entity_id
            or credit_acc.entity_id != self.entity_id
            or period.entity_id != self.entity_id
        ):
            raise InvariantError(f"凭证 {self.entry_id} 严禁跨法人核算主体串户记账", code="CROSS_ENTITY_JOURNAL_FORBIDDEN")
        if debit_acc.status != "active" or credit_acc.status != "active":
            raise InvariantError(f"凭证 {self.entry_id} 关联的总账科目已冻结或停用", code="GL_ACCOUNT_FROZEN")
        if period.status != "open":
            raise InvariantError(f"会计期间 {period.period_id} 已结账或关闭，禁止过账", code="PERIOD_CLOSED_POSTING_FORBIDDEN")

        is_manual = not self.source_event_ref.strip()
        if is_manual and _q2(self.amount) >= MANUAL_JOURNAL_APPROVAL_THRESHOLD and actor.role != "admin":
            self.status = "pending_approval"
            wid = f"WI-GL-{self.entry_id}"
            tx.add(
                GlManualApprovalWorkItem(
                    item_id=wid,
                    entry_id=self.entry_id,
                    from_role=actor.role,
                    reply_role="ChiefAccountant",
                    to_target="GlDirectorOrgan",
                    operation="review_manual_journal",
                    summary=f"【大额手工凭证审批】{self.entry_id} · 金额 {self.amount}",
                    payload={"entry_id": self.entry_id, "amount": str(self.amount), "memo": self.memo},
                )
            )
            return wid

        amt = _q2(self.amount)
        debit_acc.debit_total = _q2(debit_acc.debit_total + amt)
        credit_acc.credit_total = _q2(credit_acc.credit_total + amt)
        self.status = "posted"
        return self.entry_id

    @action(roles=("ChiefAccountant", "admin"), description="核销财务总监审批回执：通过则现场重验期间后过账，驳回则作废")
    def approve_manual_journal(self, tx: TxContext, approved: bool = True, comment: str = "") -> None:
        if self.status != "pending_approval":
            raise InvariantError(f"凭证 {self.entry_id} 不处于待审批状态", code="ENTRY_NOT_PENDING_APPROVAL")
        wi = tx.get(GlManualApprovalWorkItem, f"WI-GL-{self.entry_id}")
        if comment:
            self.memo = f"{self.memo} [审批:{comment}]".strip()
        if not approved:
            self.status = "cancelled"
            if wi is not None:
                wi.status = "REJECTED"
            return
        debit_acc = tx.require(GlAccount, self.debit_account_code)
        credit_acc = tx.require(GlAccount, self.credit_account_code)
        period = tx.require(FiscalPeriod, self.period_id)
        if debit_acc.status != "active" or credit_acc.status != "active":
            raise InvariantError("过账时关联科目已冻结", code="GL_ACCOUNT_FROZEN")
        if period.status != "open":
            raise InvariantError(f"审批放行时会计期间 {period.period_id} 已关闭，禁止过账", code="PERIOD_CLOSED_POSTING_FORBIDDEN")
        amt = _q2(self.amount)
        debit_acc.debit_total = _q2(debit_acc.debit_total + amt)
        credit_acc.credit_total = _q2(credit_acc.credit_total + amt)
        self.status = "posted"
        if wi is not None:
            wi.status = "COMPLETED"

    @action(roles=("ChiefAccountant", "admin"), description="对已过账凭证生成借贷互换红字冲正凭证（禁重复红冲或跨关账期间红冲）")
    def reverse(
        self,
        tx: TxContext,
        reversal_entry_id: str = "",
        target_period_id: str = "",
        memo: str = "",
    ) -> str:
        if self.reversal_of:
            raise InvariantError(f"凭证 {self.entry_id} 本身为红冲凭证，禁止二次红冲", code="CANNOT_REVERSE_REVERSAL_ENTRY")
        if self.status == "reversed":
            raise InvariantError(f"凭证 {self.entry_id} 已完成红字冲正，禁止重复冲正", code="ENTRY_ALREADY_REVERSED")
        if self.status != "posted":
            raise InvariantError(f"凭证 {self.entry_id} 仅已过账状态可红字冲正", code="ENTRY_NOT_POSTED")
        pid = target_period_id.strip() or self.period_id
        period = tx.require(FiscalPeriod, pid)
        if period.entity_id != self.entity_id:
            raise InvariantError("红冲目标会计期间归属法人不一致", code="CROSS_ENTITY_JOURNAL_FORBIDDEN")
        if period.status != "open":
            raise InvariantError(f"目标会计期间 {period.period_id} 非开放状态，禁止红冲", code="PERIOD_CLOSED_POSTING_FORBIDDEN")
        orig_debit = tx.require(GlAccount, self.debit_account_code)
        orig_credit = tx.require(GlAccount, self.credit_account_code)
        if orig_debit.status != "active" or orig_credit.status != "active":
            raise InvariantError("关联总账科目已冻结，无法红冲", code="GL_ACCOUNT_FROZEN")
        rev_id = reversal_entry_id.strip() or f"REV-{self.entry_id}"
        amt = _q2(self.amount)
        tx.add(
            JournalEntry(
                entry_id=rev_id,
                entity_id=self.entity_id,
                period_id=period.period_id,
                source_event_ref=self.source_event_ref,
                debit_account_code=self.credit_account_code,
                credit_account_code=self.debit_account_code,
                amount=amt,
                memo=memo.strip() or f"红字冲正 {self.entry_id}",
                reversal_of=self.entry_id,
                status="posted",
            )
        )
        orig_credit.debit_total = _q2(orig_credit.debit_total + amt)
        orig_debit.credit_total = _q2(orig_debit.credit_total + amt)
        self.status = "reversed"
        return rev_id

    @action(roles=("ChiefAccountant", "admin"), description="作废未过账草稿或待批记账凭证")
    def cancel(self, reason: str = "") -> None:
        if self.status not in ("draft", "pending_approval"):
            raise InvariantError(f"凭证 {self.entry_id} 已过账，严禁作废删除（请走红字冲正）", code="POSTED_ENTRY_IMMUTABLE")
        if reason:
            self.memo = f"{self.memo} [作废:{reason}]".strip()
        self.status = "cancelled"


@mod_r2r.entity(kind="document")
class TrialBalanceSnapshot(Entity):
    """不可变关账试算平衡核验快照凭证。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "verified": (),
    }

    snapshot_id: str = field(primary_key=True, description="试算快照编号")
    entity_id: Ref[AccountingEntity] = field(index=True, description="法人核算主体")
    period_id: Ref[FiscalPeriod] = field(index=True, description="关账会计期间")
    total_debit: Decimal = field(description="累计借方总发生额")
    total_credit: Decimal = field(description="累计贷方总发生额")
    is_balanced: bool = field(default=True, description="是否试算平衡")
    entry_count: int = field(default=0, description="期间已过账凭证笔数")
    status: str = field(default="verified", index=True, description="核验状态")


@mod_r2r.invariant(
    code="STD_GL_DOUBLE_ENTRY_BALANCE",
    description="总账科目五大类别与方向必须合法、发生额非负，且同一法人全科目累计借贷恒等，试算快照严格平衡",
)
def inv_gl_double_entry_balance(ctx: ReadContext) -> None:
    debit_by_ent: dict[str, Decimal] = {}
    credit_by_ent: dict[str, Decimal] = {}
    for acc in ctx.query(GlAccount):
        if acc.category not in _GL_CATEGORIES:
            raise InvariantError(f"总账科目 {acc.account_code} 类别非法: {acc.category!r}", code="INVALID_GL_CATEGORY")
        if acc.normal_side not in _GL_NORMAL_SIDES:
            raise InvariantError(f"总账科目 {acc.account_code} 方向非法: {acc.normal_side!r}", code="INVALID_GL_NORMAL_SIDE")
        if acc.debit_total < Decimal("0.00") or acc.credit_total < Decimal("0.00"):
            raise InvariantError(f"总账科目 {acc.account_code} 累计借贷发生额不可为负", code="NEGATIVE_GL_TOTAL")
        debit_by_ent[acc.entity_id] = _q2(debit_by_ent.get(acc.entity_id, Decimal("0.00")) + acc.debit_total)
        credit_by_ent[acc.entity_id] = _q2(credit_by_ent.get(acc.entity_id, Decimal("0.00")) + acc.credit_total)
    for ent_id in debit_by_ent:
        if debit_by_ent[ent_id] != credit_by_ent[ent_id]:
            raise InvariantError(
                f"法人主体 {ent_id} 总账试算失衡：借方 {debit_by_ent[ent_id]} != 贷方 {credit_by_ent[ent_id]}",
                code="GL_LEDGER_UNBALANCED",
            )
    for snap in ctx.query(TrialBalanceSnapshot):
        if not snap.is_balanced or _q2(snap.total_debit) != _q2(snap.total_credit):
            raise InvariantError(f"试算平衡快照 {snap.snapshot_id} 不平衡", code="INVALID_TRIAL_BALANCE_SNAPSHOT")


@mod_r2r.invariant(
    code="STD_GL_JOURNAL_INTEGRITY",
    description="复式记账凭证金额必须大于零且借贷方严禁为同一会计科目",
)
def inv_gl_journal_integrity(ctx: ReadContext) -> None:
    for entry in ctx.query(JournalEntry):
        if entry.amount <= Decimal("0.00"):
            raise InvariantError(f"记账凭证 {entry.entry_id} 金额必须大于零", code="NON_POSITIVE_JOURNAL_AMOUNT")
        if entry.debit_account_code == entry.credit_account_code:
            raise InvariantError(
                f"记账凭证 {entry.entry_id} 借贷方不得为同一科目 ({entry.debit_account_code})",
                code="SELF_BALANCING_ACCOUNT_FORBIDDEN",
            )


@mod_r2r.service
class GeneralLedgerService(Service):
    """复式总账与会计期间管理服务"""

    @op(roles=("ChiefAccountant", "admin"), description="开设法人会计期间")
    def open_fiscal_period(
        self,
        tx: TxContext,
        period_id: str,
        entity_id: Ref[AccountingEntity],
        start_date: str,
        end_date: str,
    ) -> str:
        tx.require(AccountingEntity, entity_id)
        tx.add(
            FiscalPeriod(
                period_id=period_id,
                entity_id=entity_id,
                start_date=start_date,
                end_date=end_date,
                status="open",
            )
        )
        return period_id

    @op(roles=("ChiefAccountant", "admin"), description="设立五大类标准总账会计科目")
    def create_gl_account(
        self,
        tx: TxContext,
        account_code: str,
        entity_id: Ref[AccountingEntity],
        name: str,
        category: str,
        normal_side: str,
    ) -> str:
        tx.require(AccountingEntity, entity_id)
        tx.add(
            GlAccount(
                account_code=account_code,
                entity_id=entity_id,
                name=name,
                category=category.upper(),
                normal_side=normal_side.upper(),
                status="active",
            )
        )
        return account_code

    @op(roles=("ChiefAccountant", "admin"), description="编制复式记账凭证草稿")
    def create_journal_entry(
        self,
        tx: TxContext,
        entry_id: str,
        entity_id: Ref[AccountingEntity],
        period_id: Ref[FiscalPeriod],
        debit_account_code: Ref[GlAccount],
        credit_account_code: Ref[GlAccount],
        amount: Decimal,
        source_event_ref: str = "",
        memo: str = "",
    ) -> str:
        tx.require(AccountingEntity, entity_id)
        tx.require(FiscalPeriod, period_id)
        tx.require(GlAccount, debit_account_code)
        tx.require(GlAccount, credit_account_code)
        tx.add(
            JournalEntry(
                entry_id=entry_id,
                entity_id=entity_id,
                period_id=period_id,
                source_event_ref=source_event_ref,
                debit_account_code=debit_account_code,
                credit_account_code=credit_account_code,
                amount=_q2(amount),
                memo=memo,
                status="draft",
            )
        )
        return entry_id

    @op(readonly=True, roles=("ChiefAccountant", "admin"), description="实时计算法人核算主体借贷试算平衡与会计恒等式")
    def compute_trial_balance(
        self,
        tx: ReadContext,
        entity_id: str,
        period_id: str = "",
    ) -> dict[str, Any]:
        tx.require(AccountingEntity, entity_id)
        return _compute_tb_dict(tx, entity_id, period_id.strip())


@mod_r2r.role
class ChiefAccountant(Role):
    """总账主管会计：负责会计期间维护、科目管理、复式凭证过账红冲与期末试算平衡关账。"""

    allowed_actions = (
        GeneralLedgerService.open_fiscal_period,
        FiscalPeriod.start_closing,
        FiscalPeriod.close_period,
        GeneralLedgerService.create_gl_account,
        GlAccount.freeze,
        GlAccount.unfreeze,
        GlAccount.close_account,
        GeneralLedgerService.create_journal_entry,
        JournalEntry.post,
        JournalEntry.approve_manual_journal,
        JournalEntry.reverse,
        JournalEntry.cancel,
    )
    can_delegate_to = ("GlDirectorOrgan",)

    @sop(trigger="收到业务履约单据入账请求、手工调账或会计期末结账关账")
    def manage_general_ledger(self) -> str:
        """核验借贷科目与开放会计期间后执行过账；大额手工凭证须经财务总监批复；期末试算平衡后锁账。"""
        return "核验借贷科目、法人归属与开放期间后过账，期末试算平衡无误后不可逆关账。"


general_ledger.flow(
    "r2r_flow",
    title="复式总账凭证过账与会计期间关账主流程",
    description="开立会计期间与总账科目、复式凭证过账/红冲、大额手工调账审批及试算平衡关账快照闭环",
    entities=(FiscalPeriod, GlAccount, JournalEntry, TrialBalanceSnapshot),
    work_items=(GlManualApprovalWorkItem,),
    roles=(ChiefAccountant,),
)

__all__ = [
    "general_ledger",
    "MANUAL_JOURNAL_APPROVAL_THRESHOLD",
    "GlDirectorOrgan",
    "GlManualApprovalWorkItem",
    "FiscalPeriod",
    "GlAccount",
    "JournalEntry",
    "TrialBalanceSnapshot",
    "GeneralLedgerService",
    "ChiefAccountant",
]
