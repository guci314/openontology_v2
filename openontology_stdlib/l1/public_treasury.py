"""OpenOntology Standard Library — L1 Public Treasury & Fiscal Redistribution Pack (``public_treasury``).

Extends ``party_catalog`` monotonically and implements ``PublicFiscalProtocol``
(``proto-fiscal@1.0.0``). Closes the public-finance loop so taxes collected from
enterprises (e.g., VAT computed by ``cn_vat_invoicing``) flow back into the society
via governed public transfers or public procurement without creating a deflationary sink:
* ``FiscalBudgetLedger``    -- Annual/program fiscal collection & disbursement ledger
* ``TaxAssessmentReceipt``  -- Filed tax remittance receipt collected into Treasury ``CashAccount``
* ``FiscalDisbursementDoc`` -- Governed public transfer / subsidy disbursement back to society
* ``StdPublicFiscalService``-- Standard ``PublicFiscalProtocol`` provider
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import ClassVar

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    action,
    field,
    op,
    sop,
)
from openontology.protocols import (
    ClearingHouseProtocol,
    ExchangeCounterpartyProtocol,
    FiscalDisbursementDTO,
    PublicFiscalProtocol,
    TaxRemittanceDTO,
)
from .party_catalog import CashAccount, party_catalog


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


public_treasury = Ontology(
    "std_public_treasury",
    description="标准公共财政与税收再分配（Public Treasury）：税收征缴入库、预算台账与公共支出回流闭环",
    extends=(party_catalog,),
)
public_treasury.use(ClearingHouseProtocol)
public_treasury.use(ExchangeCounterpartyProtocol)

mod_fiscal = public_treasury.module(
    "public_treasury",
    label="公共财政与税收再分配",
    description="税务申报入库、公共预算收支台账与民生转移支付或公共采购支出闭环",
)


@mod_fiscal.entity(kind="ledger")
class FiscalBudgetLedger(Entity):
    """公共财政收支预算台账：按年度与项目追踪税收总收入与公共支出总额。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("closed",),
        "closed": (),
    }

    budget_id: str = field(primary_key=True, description="预算台账编号")
    fiscal_year: str = field(index=True, description="财政年度")
    program_code: str = field(index=True, description="公共支出项目编码")
    treasury_account_id: Ref[CashAccount] = field(index=True, description="关联国库资金账户")
    total_tax_collected: Decimal = field(default=Decimal("0.00"), description="累计入库税款")
    total_disbursed: Decimal = field(default=Decimal("0.00"), description="累计公共支出")
    status: str = field(default="active", index=True, description="预算状态")

    @action(roles=("TreasuryOfficer", "admin"), description="年度决算关闭公共预算台账")
    def close_budget(self) -> None:
        self.status = "closed"


@mod_fiscal.entity(kind="document")
class TaxAssessmentReceipt(Entity):
    """税收征缴入库凭证：受理企业或个人申报税款并核验入库至国库资金户。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "filed": ("collected", "voided"),
        "collected": (),
        "voided": (),
    }

    remittance_ref: str = field(primary_key=True, description="缴税凭证号")
    budget_id: Ref[FiscalBudgetLedger] = field(index=True, description="归属财政预算")
    taxpayer_org: str = field(index=True, description="纳税主体")
    tax_type: str = field(index=True, description="税种")
    period: str = field(index=True, description="所属税期")
    taxable_base: Decimal = field(description="计税依据金额")
    tax_amount: Decimal = field(description="实缴税额")
    currency: str = field(default="CNY", description="币种")
    status: str = field(default="filed", index=True, description="征缴状态")

    @action(roles=("TreasuryOfficer", "admin"), description="确认税款清分入库并计入国库资金与预算台账")
    def collect(self, tx: TxContext) -> None:
        if self.status != "filed":
            raise InvariantError(f"缴税单 {self.remittance_ref} 仅已申报状态可确认入库", code="TAX_NOT_FILED")
        budget = tx.require(FiscalBudgetLedger, self.budget_id)
        if budget.status != "active":
            raise InvariantError(f"预算台账 {budget.budget_id} 已关闭", code="BUDGET_CLOSED")
        acct = tx.require(CashAccount, budget.treasury_account_id)
        if acct.status != "active":
            raise InvariantError(f"国库资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance + self.tax_amount)
        budget.total_tax_collected = _q2(budget.total_tax_collected + self.tax_amount)
        self.status = "collected"

    @action(roles=("TreasuryOfficer", "admin"), description="作废未入库税务申报单")
    def void(self) -> None:
        if self.status != "filed":
            raise InvariantError("仅未入库税务申报单可作废", code="TAX_CANNOT_VOID")
        self.status = "voided"


@mod_fiscal.entity(kind="document")
class FiscalDisbursementDoc(Entity):
    """公共财政支出拨付单：执行民生转移支付、研发补贴或公共服务拨款，使资金回流社会循环。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "draft": ("disbursed", "cancelled"),
        "disbursed": (),
        "cancelled": (),
    }

    disbursement_ref: str = field(primary_key=True, description="拨款单号")
    budget_id: Ref[FiscalBudgetLedger] = field(index=True, description="支出预算台账")
    recipient_org: str = field(index=True, description="受款机构或居民部门")
    program_code: str = field(description="公共支出项目")
    account_id: Ref[CashAccount] = field(index=True, description="国库拨付账户")
    amount: Decimal = field(description="拨付金额")
    currency: str = field(default="CNY", description="币种")
    status: str = field(default="draft", index=True, description="拨付状态")

    @action(roles=("TreasuryOfficer", "admin"), description="执行财政拨付并扣减国库资金账户")
    def disburse(self, tx: TxContext) -> None:
        if self.status != "draft":
            raise InvariantError(f"拨款单 {self.disbursement_ref} 仅草稿可拨付", code="DISBURSE_NOT_DRAFT")
        budget = tx.require(FiscalBudgetLedger, self.budget_id)
        if budget.status != "active":
            raise InvariantError(f"预算台账 {budget.budget_id} 已关闭", code="BUDGET_CLOSED")
        acct = tx.require(CashAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"国库账户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance - self.amount)
        budget.total_disbursed = _q2(budget.total_disbursed + self.amount)
        self.status = "disbursed"

    @action(roles=("TreasuryOfficer", "admin"), description="取消未拨付财政拨款草稿单")
    def cancel(self) -> None:
        if self.status != "draft":
            raise InvariantError("仅草稿拨款单可取消", code="DISBURSE_NOT_DRAFT")
        self.status = "cancelled"


@mod_fiscal.invariant(
    code="STD_FISCAL_BUDGET_NON_NEGATIVE",
    description="公共财政预算台账的税收累计额、支出累计额及单笔税额拨款额均不得为负",
)
def inv_fiscal_budget_non_negative(ctx: ReadContext) -> None:
    for b in ctx.query(FiscalBudgetLedger):
        if b.total_tax_collected < Decimal("0.00") or b.total_disbursed < Decimal("0.00"):
            raise InvariantError(f"预算台账 {b.budget_id} 收支累计不可为负", code="FISCAL_LEDGER_NEGATIVE")
    for t in ctx.query(TaxAssessmentReceipt):
        if t.tax_amount <= Decimal("0.00") or t.taxable_base < Decimal("0.00"):
            raise InvariantError(f"税单 {t.remittance_ref} 税额或税基非法", code="INVALID_TAX_AMOUNT")


@mod_fiscal.service
class PublicTreasuryAdminService(Service):
    """公共财政预算与拨付管理服务"""

    @op(roles=("TreasuryOfficer", "admin"), description="开设公共财政收支预算台账")
    def open_budget(
        self,
        tx: TxContext,
        budget_id: str,
        fiscal_year: str,
        program_code: str,
        treasury_account_id: Ref[CashAccount],
    ) -> str:
        tx.require(CashAccount, treasury_account_id)
        tx.add(
            FiscalBudgetLedger(
                budget_id=budget_id,
                fiscal_year=fiscal_year,
                program_code=program_code,
                treasury_account_id=treasury_account_id,
                status="active",
            )
        )
        return budget_id

    @op(roles=("TreasuryOfficer", "admin"), description="创建公共财政拨付草稿单")
    def create_disbursement(
        self,
        tx: TxContext,
        disbursement_ref: str,
        budget_id: Ref[FiscalBudgetLedger],
        recipient_org: str,
        program_code: str,
        account_id: Ref[CashAccount],
        amount: Decimal,
        currency: str = "CNY",
    ) -> str:
        tx.require(FiscalBudgetLedger, budget_id)
        tx.require(CashAccount, account_id)
        if amount <= Decimal("0.00"):
            raise InvariantError("财政拨付金额必须大于零", code="INVALID_DISBURSEMENT_AMOUNT")
        tx.add(
            FiscalDisbursementDoc(
                disbursement_ref=disbursement_ref,
                budget_id=budget_id,
                recipient_org=recipient_org,
                program_code=program_code,
                account_id=account_id,
                amount=_q2(amount),
                currency=currency.upper(),
                status="draft",
            )
        )
        return disbursement_ref


@mod_fiscal.service
class StdPublicFiscalService(Service, PublicFiscalProtocol):
    """标准跨组织公共财政公开服务（实现 proto-fiscal@1.0.0）。"""

    @op(description="受理纳税主体申报缴税（按 remittance_ref 幂等）")
    def file_tax_remittance(
        self,
        tx: TxContext,
        remittance_ref: str,
        taxpayer_org: str,
        tax_type: str,
        period: str,
        taxable_base: Decimal,
        tax_amount: Decimal,
        currency: str = "CNY",
    ) -> TaxRemittanceDTO:
        existing = tx.get(TaxAssessmentReceipt, remittance_ref)
        if existing is not None:
            return TaxRemittanceDTO(**{k: getattr(existing, k) for k in TaxRemittanceDTO.model_fields})
        if tax_amount <= Decimal("0.00") or taxable_base < Decimal("0.00"):
            raise InvariantError("申报税额必须大于零且计税依据不可为负", code="INVALID_TAX_REMITTANCE")
        budgets = tx.query(FiscalBudgetLedger, status="active")
        if not budgets:
            raise InvariantError("当前无有效公共财政预算台账可受理税款", code="NO_ACTIVE_BUDGET")
        rec = TaxAssessmentReceipt(
            remittance_ref=remittance_ref,
            budget_id=budgets[0].budget_id,
            taxpayer_org=taxpayer_org,
            tax_type=tax_type,
            period=period,
            taxable_base=_q2(taxable_base),
            tax_amount=_q2(tax_amount),
            currency=currency.upper(),
            status="filed",
        )
        tx.add(rec)
        return TaxRemittanceDTO(**{k: getattr(rec, k) for k in TaxRemittanceDTO.model_fields})

    @op(description="受理公共转移支付申请并登记待拨付单（按 disbursement_ref 幂等）")
    def request_public_transfer(
        self,
        tx: TxContext,
        disbursement_ref: str,
        recipient_org: str,
        program_code: str,
        amount: Decimal,
        currency: str = "CNY",
    ) -> FiscalDisbursementDTO:
        existing = tx.get(FiscalDisbursementDoc, disbursement_ref)
        if existing is not None:
            return FiscalDisbursementDTO(**{k: getattr(existing, k) for k in FiscalDisbursementDTO.model_fields})
        if amount <= Decimal("0.00"):
            raise InvariantError("公共转移支付申请金额必须大于零", code="INVALID_DISBURSEMENT_AMOUNT")
        budgets = tx.query(FiscalBudgetLedger, status="active")
        if not budgets:
            raise InvariantError("当前无有效公共财政预算台账", code="NO_ACTIVE_BUDGET")
        budget = budgets[0]
        doc = FiscalDisbursementDoc(
            disbursement_ref=disbursement_ref,
            budget_id=budget.budget_id,
            recipient_org=recipient_org,
            program_code=program_code,
            account_id=budget.treasury_account_id,
            amount=_q2(amount),
            currency=currency.upper(),
            status="draft",
        )
        tx.add(doc)
        return FiscalDisbursementDTO(**{k: getattr(doc, k) for k in FiscalDisbursementDTO.model_fields})

    @op(readonly=True, description="查询税务申报与入库状态")
    def get_fiscal_receipt(self, tx: ReadContext, remittance_ref: str) -> TaxRemittanceDTO:
        rec = tx.require(TaxAssessmentReceipt, remittance_ref)
        return TaxRemittanceDTO(**{k: getattr(rec, k) for k in TaxRemittanceDTO.model_fields})


@mod_fiscal.role
class TreasuryOfficer(Role):
    """国库财政官：负责税收核验入库、预算管理与公共转移支付拨付。"""

    allowed_actions = (
        PublicTreasuryAdminService.open_budget,
        FiscalBudgetLedger.close_budget,
        TaxAssessmentReceipt.collect,
        TaxAssessmentReceipt.void,
        PublicTreasuryAdminService.create_disbursement,
        FiscalDisbursementDoc.disburse,
        FiscalDisbursementDoc.cancel,
    )
    can_delegate_to = ("ClearingHouseProtocol", "ExchangeCounterpartyProtocol")

    @sop(trigger="收到纳税申报入库请求或公共预算民生支出拨付指令")
    def execute_fiscal_cycle(self) -> str:
        """核验税款清分入库后按预算执行民生或公共服务拨付，保障财政资金回流社会循环。"""
        return "核验税款入库后按预算执行公共支出拨付。"


public_treasury.flow(
    "fiscal_flow",
    title="税收征缴与公共财政再分配主流程",
    description="纳税申报核验入库、国库预算记账与公共支出拨付回流闭环",
    entities=(TaxAssessmentReceipt, FiscalDisbursementDoc, FiscalBudgetLedger),
    roles=(TreasuryOfficer,),
)

__all__ = [
    "public_treasury",
    "FiscalBudgetLedger",
    "TaxAssessmentReceipt",
    "FiscalDisbursementDoc",
    "PublicTreasuryAdminService",
    "StdPublicFiscalService",
    "TreasuryOfficer",
]
