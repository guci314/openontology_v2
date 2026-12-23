"""OpenOntology Standard Library — L2 China VAT Invoicing Overlay (``cn_vat_invoicing``).

Orthogonal L2 regulatory overlay extending ``order_to_cash`` via a strict 1:1 companion
entity (``CnVatInvoiceProfile`` -> ``Ref[O2CReceivableInvoice]``) + hard overlay ``@invariant``.
Composes cleanly with ``cn_e_archive`` and other overlays without concrete multiple inheritance.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from openontology import (
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Service,
    TxContext,
    field,
    op,
)
from openontology.protocols import PublicFiscalProtocol
from ..l1.order_to_cash import O2CReceivableInvoice, order_to_cash
from ..l1.party_catalog import CashAccount

_VALID_CN_VAT_RATES = (Decimal("0.00"), Decimal("0.01"), Decimal("0.03"), Decimal("0.06"), Decimal("0.09"), Decimal("0.13"))
_VALID_VAT_CATEGORIES = ("special_vat", "normal_vat")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


cn_vat_invoicing = Ontology(
    "std_cn_vat_invoicing",
    description="中国增值税发票法域覆层（L2）：纳税人识别号、法定税率、价税分离与销项税申报缴库",
    extends=(order_to_cash,),
)
cn_vat_invoicing.use(PublicFiscalProtocol)

mod_vat = cn_vat_invoicing.module(
    "cn_vat",
    label="中国增值税合规覆层",
    description="基于 1:1 伴生实体为标准应收发票叠加中国增值税专票/普票与红冲合规约束",
)


@mod_vat.entity(kind="document")
class CnVatInvoiceProfile(Entity):
    """中国增值税发票伴生档案（与标准应收发票 1:1 关联）。"""

    profile_id: str = field(primary_key=True, description="税务伴生档案号")
    invoice_id: Ref[O2CReceivableInvoice] = field(index=True, description="关联应收发票")
    buyer_tax_no: str = field(description="购方纳税人识别号")
    vat_category: str = field(default="special_vat", description="发票票种")
    tax_rate: Decimal = field(default=Decimal("0.13"), description="适用增值税率")
    net_amount: Decimal = field(description="不含税金额")
    tax_amount: Decimal = field(description="增值税税额")
    tax_remitted: bool = field(default=False, description="销项增值税是否已申报解缴国库")
    red_flush_ref: str = field(default="", description="红字信息表编号")


@mod_vat.invariant(
    code="CN_VAT_ISSUED_REQUIRES_PROFILE",
    description="中国法域下已签发或已结清应收发票必须具备合法税号与价税守恒的中国增值税档案",
)
def inv_cn_vat_issued_requires_profile(ctx: ReadContext) -> None:
    for inv in ctx.query(O2CReceivableInvoice):
        if inv.status not in ("issued", "settled"):
            continue
        profs = ctx.query(CnVatInvoiceProfile, invoice_id=inv.invoice_id)
        if not profs:
            raise InvariantError(
                f"发票 {inv.invoice_id} 签发前必须登记中国增值税伴生税务档案",
                code="CN_VAT_PROFILE_REQUIRED",
            )
        prof = profs[0]
        tax_no = prof.buyer_tax_no.strip()
        if len(tax_no) < 15 or len(tax_no) > 20 or not tax_no.isalnum():
            raise InvariantError(
                f"发票 {inv.invoice_id} 购方纳税人识别号 {tax_no!r} 不符合 15~20 位法定格式",
                code="CN_VAT_INVALID_TAX_NO",
            )
        if prof.tax_rate not in _VALID_CN_VAT_RATES:
            raise InvariantError(f"不支持的中国增值税率: {prof.tax_rate}", code="CN_VAT_INVALID_RATE")
        if abs(_q2(prof.net_amount + prof.tax_amount) - _q2(inv.amount)) > Decimal("0.01"):
            raise InvariantError(
                f"发票 {inv.invoice_id} 价税合计 ({prof.net_amount} + {prof.tax_amount}) 与开票金额 ({inv.amount}) 不一致",
                code="CN_VAT_AMOUNT_MISMATCH",
            )


@mod_vat.service
class CnVatComplianceService(Service):
    """中国增值税合规登记与红冲服务"""

    @op(roles=("ReceivablesAccountant", "admin"), description="为应收发票登记中国增值税税号与价税分离档案")
    def attach_cn_vat_profile(
        self,
        tx: TxContext,
        profile_id: str,
        invoice_id: Ref[O2CReceivableInvoice],
        buyer_tax_no: str,
        tax_rate: Decimal = Decimal("0.13"),
        vat_category: str = "special_vat",
    ) -> str:
        if vat_category not in _VALID_VAT_CATEGORIES:
            raise InvariantError(f"不支持的票种: {vat_category!r}", code="CN_VAT_INVALID_CATEGORY")
        if tax_rate not in _VALID_CN_VAT_RATES:
            raise InvariantError(f"不支持的中国增值税率: {tax_rate}", code="CN_VAT_INVALID_RATE")
        inv = tx.require(O2CReceivableInvoice, invoice_id)
        net_amt = _q2(inv.amount / (Decimal("1") + tax_rate))
        tax_amt = _q2(inv.amount - net_amt)
        tx.add(
            CnVatInvoiceProfile(
                profile_id=profile_id,
                invoice_id=invoice_id,
                buyer_tax_no=buyer_tax_no.strip().upper(),
                vat_category=vat_category,
                tax_rate=tax_rate,
                net_amount=net_amt,
                tax_amount=tax_amt,
            )
        )
        return profile_id

    @op(roles=("ReceivablesAccountant", "admin"), description="登记增值税红字冲销信息表编号")
    def record_red_flush_notice(self, tx: TxContext, profile_id: str, red_flush_ref: str) -> str:
        prof = tx.require(CnVatInvoiceProfile, profile_id)
        if not red_flush_ref.strip():
            raise InvariantError("红字信息表编号不可为空", code="CN_VAT_EMPTY_RED_FLUSH")
        prof.red_flush_ref = red_flush_ref.strip()
        return profile_id

    @op(roles=("ReceivablesAccountant", "admin"), description="将已签发增值税发票的销项税额从企业资金户解缴国库")
    def remit_vat_tax(
        self,
        tx: TxContext,
        profile_id: str,
        account_id: Ref[CashAccount],
    ) -> Decimal:
        prof = tx.require(CnVatInvoiceProfile, profile_id)
        if prof.tax_remitted:
            raise InvariantError(f"税务档案 {profile_id} 销项税已解缴，禁止重复扣税", code="CN_VAT_ALREADY_REMITTED")
        inv = tx.require(O2CReceivableInvoice, prof.invoice_id)
        if inv.status not in ("issued", "settled"):
            raise InvariantError("仅已签发或已结清发票可执行增值税解缴", code="CN_VAT_INVOICE_NOT_ISSUED")
        acct = tx.require(CashAccount, account_id)
        if acct.status != "active":
            raise InvariantError(f"缴税资金户 {acct.account_id} 已冻结", code="ACCOUNT_FROZEN")
        acct.balance = _q2(acct.balance - prof.tax_amount)
        prof.tax_remitted = True
        return prof.tax_amount


__all__ = [
    "cn_vat_invoicing",
    "CnVatInvoiceProfile",
    "CnVatComplianceService",
]
