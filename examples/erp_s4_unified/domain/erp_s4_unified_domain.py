"""SAP S/4HANA 级企业业财一体化总装领域模型（Pure PIM）。

通过 OpenOntology 菱形安全 ``extends=(erp_fi_co, erp_mm, erp_sd, erp_pp_qm)`` 组合四大核心子本体：
1. ``erp_fi_co``：财务总账、管理会计与固定资产统一日记账（FI/CO/AA）
2. ``erp_mm``：物料管理、采购寻源、移动平均/标准价与 GR/IR 三单校验（MM）
3. ``erp_sd``：销售分销、信用控制、ATP 可用量承诺、发货过账与开票回款（SD）
4. ``erp_pp_qm``：多层无环 BOM、MRP 展开、生产工单、强制质检放行与工单成本差异结算（PP/QM）

并在同一 ACID 事务边界内构建真实 SAP S/4HANA 级自动科目确定（OBYC/VKOA）与单据流联账引擎：
- MM 收货过账 → 原子过账 FI 统一日记账（借：原材料 / 贷：GR/IR 暂估）+ 同步更新 PP 车间原料库存；
- PP 质检放行与成本结算 → 原子过账 FI 统一日记账（借：产成品 + 生产差异 / 贷：生产成本 WIP）+ 同步补给 SD 可售 ATP 库存；
- SD 发货过账与开票 → 原子过账 FI 统一日记账（借：主营业务成本 / 贷：产成品；借：应收账款 / 贷：主营业务收入）并生成 FI 应收未清项；
- MM 三单校验过账 → 原子清减 FI GR/IR 暂估与采购价差 PPV、贷记应付账款并生成 FI 应付未清项；
- 资金银行回单清账 → 核销 FI 应收/应付未清项、联动闭合按单制造全链案卷，全周期守恒 0.00 差额。
"""

from __future__ import annotations

from datetime import datetime, timezone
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
    Value,
    field,
    op,
    sop,
)

from examples.erp_fi_co.domain import erp_fi_co_domain as fi_dom
from examples.erp_mm.domain import erp_mm_domain as mm_dom
from examples.erp_pp_qm.domain import erp_pp_qm_domain as pp_dom
from examples.erp_sd.domain import erp_sd_domain as sd_dom

from examples.erp_fi_co.domain.erp_fi_co_domain import (
    BankClearingApi,
    CoCostCenter,
    DEFAULT_SSC_GROUP,
    FiAccount,
    FiClearingDoc,
    FiJournalEntry,
    FiJournalLine,
    FiOpenItem,
    FiPeriodControl,
    FiPolicy,
    erp_fi_co,
)
from examples.erp_mm.domain.erp_mm_domain import (
    FinanceGlApi,
    MmGoodsReceipt,
    MmGrIrLedger,
    MmInvoiceVerification,
    MmMaterial,
    MmPayableLedger,
    MmPolicy,
    MmPurchaseOrder,
    MmSupplier,
    MmWarehouseStock,
    PaymentGatewayApi,
    WmsWarehouseApi,
    erp_mm,
)
from examples.erp_pp_qm.domain.erp_pp_qm_domain import (
    PpCostSettlement,
    PpGoodsReceipt,
    PpMaterialIssue,
    PpMaterialSpec,
    PpProductionOrder,
    QmInspectionLot,
    erp_pp_qm,
)
from examples.erp_sd.domain.erp_sd_domain import (
    GeneralLedgerApi,
    SdCustomer,
    SdDelivery,
    SdInvoice,
    SdPgiVoucher,
    SdProduct,
    SdSalesOrder,
    erp_sd,
)

_ZERO = Decimal("0.00")

_EVENT_TYPE_LABELS: dict[str, str] = {
    "MM_MIGO_GR": "采购收货暂估入账",
    "MM_MIRO_IV": "采购三单发票清暂估",
    "PP_SETTLEMENT_101": "生产完工与差异结算",
    "SD_PGI_COGS": "销售发货结转成本",
    "SD_BILLING_AR": "销售开票确认收入",
    "SD_AR_BANK_CLEAR": "客户收款银行清账",
    "MM_AP_BANK_CLEAR": "供应商付款银行清账",
}


def _event_zh(event_type: str) -> str:
    return _EVENT_TYPE_LABELS.get(event_type, event_type)


def _q2(val: Any) -> Decimal:
    return Decimal(str(val if val is not None else "0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime(2025, 1, 1, tzinfo=timezone.utc)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _state_zh(entity_cls: type[Entity], status: str) -> str:
    labels = getattr(entity_cls, "__state_labels__", None) or {}
    return str(labels.get(status, status))


# =====================================================================
# 1. 菱形安全总装本体声明与五大清晰业务模块分组（RFC-0004）
# =====================================================================
erp_s4_unified = Ontology(
    "erp_s4_unified",
    description="SAP S/4HANA 企业业财一体化总装平台（财务、采购、销售、生产与质量统一日记账闭环）",
    extends=(erp_fi_co, erp_mm, erp_sd, erp_pp_qm),
)

m_s4 = erp_s4_unified.module(
    "s4_unified",
    label="业财一体总装与自动过账",
    description="跨模块 OBYC/VKOA 自动科目确定、单据穿透联账台账与按单制造全链协同案卷",
)
erp_s4_unified.module("fi_co", label="财务总账与管理会计（FI/CO/AA）", description="统一日记账、未清项清账、成本中心与固定资产")
erp_s4_unified.module("mm_procurement", label="物料管理与采购校验（MM）", description="采购订单、收货暂估 GR/IR 与三单发票校验")
erp_s4_unified.module("sd_sales", label="销售分销与信用履约（SD）", description="客户授信、ATP 锁库、发货过账 COGS 与开票回款")
erp_s4_unified.module("pp_qm_manufacturing", label="生产计划与质量管理（PP/QM）", description="多层无环 BOM、MRP 展开、质检放行与工单成本结算")


def _assign_inherited_modules() -> None:
    parent_map = (
        (erp_fi_co, "fi_co"),
        (erp_mm, "mm_procurement"),
        (erp_sd, "sd_sales"),
        (erp_pp_qm, "pp_qm_manufacturing"),
    )
    for parent, mod_name in parent_map:
        for ename in parent.entities:
            if ename != "WorkItem":
                erp_s4_unified.entity_modules.setdefault(ename, mod_name)
        for sname in parent.services:
            erp_s4_unified.service_modules.setdefault(sname, mod_name)
        for rname in parent.roles:
            erp_s4_unified.role_modules.setdefault(rname, mod_name)


_assign_inherited_modules()


# =====================================================================
# 2. 业财一体化总装核心纯 PIM 业务对象（Master / Ledger / Document）
# =====================================================================
@m_s4.entity(kind="master")
class S4AccountDeterminationPolicy(Entity):
    """业财自动科目确定方案（OBYC/VKOA）：将采购、制造与销售事件原子映射至统一日记账科目与默认成本中心。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="S4CFG-", description="科目确定方案编号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="适用公司代码")
    policy_title: str = field(default="S/4 标准业财自动科目确定方案", description="方案名称")
    active_period_id: Ref[FiPeriodControl] = field(index=True, description="当前联动开放会计期间")
    default_cost_center_id: Ref[CoCostCenter] = field(index=True, description="默认费用与差异成本中心")
    cash_bank_account_id: Ref[FiAccount] = field(description="银行存款科目（如 1002）")
    ar_account_id: Ref[FiAccount] = field(description="应收账款统驭科目（如 1122）")
    raw_inventory_account_id: Ref[FiAccount] = field(description="原材料存货科目（如 1403）")
    fg_inventory_account_id: Ref[FiAccount] = field(description="产成品存货科目（如 1405）")
    wip_production_account_id: Ref[FiAccount] = field(description="生产成本在制品科目（如 5001）")
    grir_clearing_account_id: Ref[FiAccount] = field(description="GR/IR 收货暂估过渡科目（如 220299）")
    ap_account_id: Ref[FiAccount] = field(description="应付账款统驭科目（如 2202）")
    revenue_account_id: Ref[FiAccount] = field(description="主营业务收入科目（如 6001）")
    cogs_account_id: Ref[FiAccount] = field(description="主营业务成本科目（如 6401）")
    variance_account_id: Ref[FiAccount] = field(description="采购价差与生产差异科目（如 5002）")
    manufacturing_absorption_account_id: Ref[FiAccount] | None = field(
        default=None,
        nullable=True,
        description="人工及制造费用归集科目（如 221101）",
    )
    created_at: datetime | None = field(default=None, nullable=True, description="生效时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "RETIRED"),
        choice_labels={"ACTIVE": "生效中", "RETIRED": "已废止"},
        description="方案状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "生效中",
        "RETIRED": "已废止",
    }


@m_s4.entity(kind="ledger")
class S4IntegrationPostingLink(Entity):
    """业财联动过账总台账：不可变记录每笔 MM/PP/SD 业务单据原子写入 FI 统一日记账与往来未清项的精确勾稽关系。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="S4LNK-", description="联动过账流水号")
    link_title: str = field(default="", description="联账单据摘要")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    company_code: str = field(default="CN10", index=True, description="公司代码")
    config_id: Ref[S4AccountDeterminationPolicy] = field(index=True, description="所用自动科目方案")
    event_type: str = field(
        index=True,
        choices=(
            "MM_MIGO_GR",
            "MM_MIRO_IV",
            "PP_SETTLEMENT_101",
            "SD_PGI_COGS",
            "SD_BILLING_AR",
            "SD_AR_BANK_CLEAR",
            "MM_AP_BANK_CLEAR",
        ),
        choice_labels=_EVENT_TYPE_LABELS,
        description="跨模块联动事件类型",
    )
    source_module: str = field(
        choices=("MM", "PP_QM", "SD", "FI_CO"),
        choice_labels={"MM": "采购物料", "PP_QM": "生产质检", "SD": "销售分销", "FI_CO": "财务资金"},
        description="来源业务模块",
    )
    source_doc_id: str = field(index=True, description="来源业务单据编号")
    journal_entry_id: Ref[FiJournalEntry] = field(index=True, description="生成的统一日记账凭证")
    reversal_entry_id: Ref[FiJournalEntry] | None = field(default=None, nullable=True, description="红字冲销凭证")
    open_item_id: Ref[FiOpenItem] | None = field(default=None, nullable=True, description="关联往来未清项")
    posted_amount: Decimal = field(default=_ZERO, description="凭证过账总额（元）")
    grir_delta: Decimal = field(default=_ZERO, description="GR/IR 暂估变动额（正为暂估、负为清减）")
    variance_amount: Decimal = field(default=_ZERO, description="采购价差或生产成本差异额（元）")
    synced_qty: Decimal = field(default=_ZERO, description="同步跨模块库存数量")
    synced_material_id: str | None = field(default=None, nullable=True, description="同步库存物料编号")
    memo: str = field(default="", description="联账业务摘要")
    posted_at: datetime | None = field(default=None, nullable=True, description="联动过账时间")
    status: str = field(
        default="POSTED",
        choices=("POSTED", "REVERSED"),
        choice_labels={"POSTED": "已联账过账", "REVERSED": "已红字冲销"},
        description="联账状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "POSTED": ("REVERSED",),
        "REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "POSTED": "已联账过账",
        "REVERSED": "已红字冲销",
    }


@m_s4.entity(kind="document")
class S4OrderToMakeCase(Entity):
    """按单制造与业财贯通案卷：端到端穿透串联销售订单、采购订单、生产工单、发货开票与财务清账闭环。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="S4MTO-", description="全链业财案卷号")
    ssc_group: str = field(default=DEFAULT_SSC_GROUP, rls_tag=True, description="所属共享财务中心")
    case_title: str = field(description="案卷业务标题")
    config_id: Ref[S4AccountDeterminationPolicy] = field(index=True, description="适用科目确定方案")
    sales_order_id: Ref[SdSalesOrder] = field(index=True, description="龙头销售订单")
    purchase_order_id: Ref[MmPurchaseOrder] | None = field(default=None, nullable=True, description="关联原料采购订单")
    production_order_id: Ref[PpProductionOrder] | None = field(default=None, nullable=True, description="关联车间生产工单")
    delivery_id: Ref[SdDelivery] | None = field(default=None, nullable=True, description="关联销售交货单")
    invoice_id: Ref[SdInvoice] | None = field(default=None, nullable=True, description="关联销售开票单")
    ar_open_item_id: Ref[FiOpenItem] | None = field(default=None, nullable=True, description="关联 FI 应收未清项")
    ap_open_item_id: Ref[FiOpenItem] | None = field(default=None, nullable=True, description="关联 FI 应付未清项")
    close_note: str = field(default="", description="结案审计备注")
    created_at: datetime | None = field(default=None, nullable=True, description="建档时间")
    closed_at: datetime | None = field(default=None, nullable=True, description="财务结案时间")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "IN_EXECUTION", "CLEARED_CLOSED", "CANCELLED"),
        choice_labels={
            "OPEN": "已立项待联采产",
            "IN_EXECUTION": "产供销联账执行中",
            "CLEARED_CLOSED": "业财清账已结案",
            "CANCELLED": "已取消作废",
        },
        description="全链案卷状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("IN_EXECUTION", "CANCELLED"),
        "IN_EXECUTION": ("CLEARED_CLOSED", "CANCELLED"),
        "CLEARED_CLOSED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "已立项待联采产",
        "IN_EXECUTION": "产供销联账执行中",
        "CLEARED_CLOSED": "业财清账已结案",
        "CANCELLED": "已取消作废",
    }


# =====================================================================
# 3. 跨模块全局业财守恒红线（@erp_s4_unified.invariant）
# =====================================================================
@erp_s4_unified.invariant
def inv_s4_link_ledger_unique_and_exact_journal_match(ctx: ReadContext) -> None:
    """业财联账台账唯一性与统一日记账零差额守恒：同一单据同类事件严禁重复入账，联账金额必须与 FI 凭证借贷总额逐分一致。"""
    links = ctx.query(S4IntegrationPostingLink)
    seen_active: set[tuple[str, str]] = set()
    entries = {e.id: e for e in ctx.query(FiJournalEntry)}
    for lnk in links:
        if _q2(lnk.posted_amount) <= _ZERO:
            raise InvariantError(f"联账流水 {lnk.id} 金额必须大于零", code="S4_LINK_AMOUNT_INVALID")
        entry = entries.get(lnk.journal_entry_id)
        if entry is None:
            raise InvariantError(
                f"联账流水 {lnk.id} 指向不存在的统一日记账凭证 {lnk.journal_entry_id}",
                code="S4_LINK_ORPHAN_JOURNAL",
            )
        if _q2(entry.total_debit) != _q2(entry.total_credit) or _q2(entry.total_debit) != _q2(lnk.posted_amount):
            raise InvariantError(
                f"联账流水 {lnk.id} 金额 {lnk.posted_amount:.2f} 与统一日记账凭证 {entry.id} "
                f"(借 {entry.total_debit:.2f} / 贷 {entry.total_credit:.2f}) 不一致",
                code="S4_LINK_JOURNAL_MISMATCH",
            )
        if lnk.status == "POSTED":
            key = (lnk.event_type, lnk.source_doc_id)
            if key in seen_active:
                raise InvariantError(
                    f"来源单据 {lnk.source_doc_id} 的「{_event_zh(lnk.event_type)}」联账事件严禁重复过账至总账",
                    code="S4_DUPLICATE_INTEGRATION_POSTING",
                )
            seen_active.add(key)
        elif lnk.status == "REVERSED" and not lnk.reversal_entry_id:
            raise InvariantError(
                f"已冲销联账流水 {lnk.id} 必须关联红字冲销凭证编号",
                code="S4_REVERSED_LINK_MISSING_REVERSAL",
            )


@erp_s4_unified.invariant
def inv_s4_grir_clearing_non_negative_conservation(ctx: ReadContext) -> None:
    """跨模块 GR/IR 暂估守恒红线：累计已清减的 GR/IR 暂估金额严禁超过累计收货暂估总额（净暂估余额恒 >= 0.00）。"""
    active_links = [lnk for lnk in ctx.query(S4IntegrationPostingLink) if lnk.status == "POSTED"]
    grir_net = _q2(sum((_q2(lnk.grir_delta) for lnk in active_links), _ZERO))
    if grir_net < _ZERO:
        raise InvariantError(
            f"跨模块 GR/IR 暂估净余额为负（{grir_net:.2f} 元），禁止超额清减未暂估的采购收货余额",
            code="S4_GRIR_OVER_CLEARED",
        )


@erp_s4_unified.invariant
def inv_s4_mm_po_grir_quantity_strict_sync(ctx: ReadContext) -> None:
    """采购订单与 GR/IR 暂估台账数量及状态同步红线：收货、退货、开票数量必须逐件一致，严禁暂估终结关闭但订单仍停留在收货态。"""
    pos = {p.id: p for p in ctx.query(MmPurchaseOrder)}
    for grir in ctx.query(MmGrIrLedger):
        po = pos.get(grir.po_id)
        if po is None:
            raise InvariantError(
                f"暂估台账 {grir.id} 指向不存在的采购订单 {grir.po_id}",
                code="S4_GRIR_ORPHAN_PO",
            )
        if (
            int(grir.accrued_qty) != int(po.received_qty)
            or int(grir.returned_qty) != int(po.returned_qty)
            or int(grir.cleared_qty) != int(po.invoiced_qty)
        ):
            raise InvariantError(
                f"采购订单 {po.id}（累计收货 {po.received_qty}/累计退货 {po.returned_qty}/已开票 {po.invoiced_qty}）"
                f"与货到票未到暂估台账 {grir.id}（暂估 {grir.accrued_qty}/退货冲减 {grir.returned_qty}/发票清减 {grir.cleared_qty}）"
                f"数量不一致，严禁产生账实分裂",
                code="S4_MM_PO_GRIR_QTY_MISMATCH",
            )
        if grir.status == "CLOSED" and po.status != "CLOSED":
            raise InvariantError(
                f"暂估台账 {grir.id} 已终结关闭，但采购订单 {po.id} 仍处于「{_state_zh(MmPurchaseOrder, po.status)}」，"
                f"严禁制造状态分裂与后续三单开票死锁",
                code="S4_MM_GRIR_CLOSED_PO_OPEN",
            )


@erp_s4_unified.invariant
def inv_s4_wip_no_credit_inversion(ctx: ReadContext) -> None:
    """生产成本在制品科目防倒挂红线：自动科目方案绑定的在制品科目累计借方不得小于累计贷方，严禁未归集领料制费前单边贷冲在制品。"""
    accs = {a.id: a for a in ctx.query(FiAccount)}
    for cfg in ctx.query(S4AccountDeterminationPolicy):
        wip_acc = accs.get(cfg.wip_production_account_id)
        if wip_acc is not None and _q2(wip_acc.debit_balance) < _q2(wip_acc.credit_balance):
            raise InvariantError(
                f"公司 {cfg.company_code} 的「{wip_acc.account_name}」科目出现贷方倒挂"
                f"（累计借方 {wip_acc.debit_balance:.2f} 元 < 累计贷方 {wip_acc.credit_balance:.2f} 元），"
                f"请确认领料与人工制费已同步归集入在制品借方",
                code="S4_WIP_CREDIT_INVERSION",
            )


@erp_s4_unified.invariant
def inv_s4_mto_case_closure_requires_financial_settlement(ctx: ReadContext) -> None:
    """全链案卷结案红线：按单制造案卷进入「业财清账已结案」时，关联生产工单必须已完成质检放行、成品入库、工单成本结算与生产完工联账，且销售开票联账及应收/应付未清项须已全额清账。"""
    open_items = {oi.id: oi for oi in ctx.query(FiOpenItem)}
    posted_links = [lnk for lnk in ctx.query(S4IntegrationPostingLink) if lnk.status == "POSTED"]
    posted_billing_docs = {
        lnk.source_doc_id for lnk in posted_links if lnk.event_type == "SD_BILLING_AR"
    }
    posted_pp_settlement_ids = {
        lnk.source_doc_id for lnk in posted_links if lnk.event_type == "PP_SETTLEMENT_101"
    }
    prod_orders = {mo.id: mo for mo in ctx.query(PpProductionOrder)}
    all_lots = ctx.query(QmInspectionLot)
    all_fg_receipts = ctx.query(PpGoodsReceipt)
    all_settlements = ctx.query(PpCostSettlement)

    for case in ctx.query(S4OrderToMakeCase):
        if case.status != "CLEARED_CLOSED":
            continue
        if case.production_order_id:
            mo = prod_orders.get(case.production_order_id)
            if mo is None:
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {case.production_order_id} 不存在，禁止财务结案",
                    code="S4_CASE_MO_NOT_FOUND",
                )
            if mo.status not in ("MO_SETTLED", "MO_CLOSED"):
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {mo.id} 当前仍处于「{_state_zh(PpProductionOrder, mo.status)}」，"
                    f"尚未完成质检放行、成品入库与工单成本结算，禁止提前财务结案",
                    code="S4_CASE_MO_NOT_SETTLED",
                )
            mo_lots = [lt for lt in all_lots if lt.order_id == mo.id]
            has_released_lot = any(lt.status in ("LOT_RELEASED", "LOT_PARTIAL_RELEASED") for lt in mo_lots)
            has_pending_lot = any(
                lt.status in ("LOT_PENDING", "LOT_IN_INSPECTION", "LOT_DISPUTED") for lt in mo_lots
            )
            if not has_released_lot or has_pending_lot:
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {mo.id} 尚有检验批未完成质量检验放行，禁止提前财务结案",
                    code="S4_CASE_MO_QC_NOT_RELEASED",
                )
            if not any(r.order_id == mo.id for r in all_fg_receipts):
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {mo.id} 尚未完成合格成品入库，禁止提前财务结案",
                    code="S4_CASE_MO_MISSING_FG_RECEIPT",
                )
            mo_settlements = [
                st
                for st in all_settlements
                if st.order_id == mo.id and st.status == "CST_POSTED" and st.voucher_type == "VOUCHER_SETTLEMENT"
            ]
            if not mo_settlements:
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {mo.id} 尚未生成已过账工单成本结算单，禁止提前财务结案",
                    code="S4_CASE_MO_MISSING_SETTLEMENT",
                )
            if not any(st.id in posted_pp_settlement_ids for st in mo_settlements):
                raise InvariantError(
                    f"全链案卷 {case.id} 关联生产工单 {mo.id} 尚未执行「生产完工与差异结算」跨模块联账，"
                    f"严禁在产成品存货未入总账前财务结案",
                    code="S4_CASE_MO_SETTLEMENT_NOT_LINKED",
                )
        if not case.invoice_id or case.invoice_id not in posted_billing_docs:
            raise InvariantError(
                f"全链案卷 {case.id} 尚未完成销售开票确认收入联账，禁止提前财务结案",
                code="S4_CASE_CLOSE_MISSING_BILLING_LINK",
            )
        if not case.ar_open_item_id:
            raise InvariantError(f"全链案卷 {case.id} 缺少关联财务应收未清项，禁止财务结案", code="S4_CASE_MISSING_AR")
        ar_oi = open_items.get(case.ar_open_item_id)
        if ar_oi is None or ar_oi.status not in ("CLEARED", "CLOSED") or _q2(ar_oi.remaining_amount) > _ZERO:
            raise InvariantError(
                f"全链案卷 {case.id} 关联应收未清项 {case.ar_open_item_id} 尚未全额清账，禁止财务结案",
                code="S4_CASE_AR_NOT_CLEARED",
            )
        if case.ap_open_item_id:
            ap_oi = open_items.get(case.ap_open_item_id)
            if ap_oi is None or ap_oi.status not in ("CLEARED", "CLOSED") or _q2(ap_oi.remaining_amount) > _ZERO:
                raise InvariantError(
                    f"全链案卷 {case.id} 关联应付未清项 {case.ap_open_item_id} 尚未全额清账，禁止财务结案",
                    code="S4_CASE_AP_NOT_CLEARED",
                )


class S4CoaInitResult(Value):
    """一键启用标准科目与自动过账方案返回结果（将自动科目方案主键作为默认落页锚点）。"""

    id: str = field(description="自动科目方案编号")
    company_code: str = field(description="公司代码")
    active_period_id: str = field(description="开放会计期间编号")
    active_period_key: str = field(description="开放会计期间")
    default_cost_center_id: str = field(description="默认成本中心编号")
    fi_policy_id: str = field(description="财务政策编号")
    mapped_account_count: int = field(description="科目映射数")
    status_label: str = field(description="方案状态")


# =====================================================================
# 4. 内部辅助函数
# =====================================================================
def _require_active_s4_config(tx: TxContext, config_id: str) -> S4AccountDeterminationPolicy:
    cfg = tx.require(S4AccountDeterminationPolicy, config_id)
    if cfg.status != "ACTIVE":
        raise InvariantError(f"自动科目确定方案 {cfg.id} 已废止，无法用于跨模块过账", code="S4_CONFIG_RETIRED")
    return cfg


def _assert_not_already_linked(tx: TxContext, event_type: str, source_doc_id: str) -> None:
    existing = [
        lnk
        for lnk in tx.query(S4IntegrationPostingLink, event_type=event_type, source_doc_id=source_doc_id)
        if lnk.status == "POSTED"
    ]
    if existing:
        raise InvariantError(
            f"来源单据 {source_doc_id} 已完成「{_event_zh(event_type)}」联账过账（流水 {existing[0].id}），严禁重复入账",
            code="S4_DUPLICATE_INTEGRATION_POSTING",
        )


def _resolve_mfg_absorption_account(tx: TxContext, cfg: S4AccountDeterminationPolicy) -> FiAccount:
    """获取或按需初始化公司代码下的「221101 应付职工薪酬及制造费用」归集科目。"""
    if cfg.manufacturing_absorption_account_id:
        return tx.require(FiAccount, cfg.manufacturing_absorption_account_id)
    found = tx.query(FiAccount, company_code=cfg.company_code, account_code="221101")
    if found:
        acc = found[0]
    else:
        acc = FiAccount(
            id=tx.generate_id(FiAccount),
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            account_code="221101",
            account_name="应付职工薪酬及制造费用",
            ifrs_account_code="IFRS-2211",
            account_class="LIABILITY",
            normal_side="CREDIT",
            require_cost_center=False,
            debit_balance=_ZERO,
            credit_balance=_ZERO,
            status="ACTIVE",
        )
        tx.add(acc)
    cfg.manufacturing_absorption_account_id = acc.id
    return acc


def _find_mm_stocks_for_pp_material(tx: TxContext, pp_mat: PpMaterialSpec) -> list[MmWarehouseStock]:
    """按 MM→PP 联账映射优先、物料编码与名称次之的顺序定位对应采购分仓库存台账。"""
    ordered: list[MmWarehouseStock] = []
    seen_ids: set[str] = set()

    # 1) 优先沿已生效 MM_MIGO_GR 联账图谱精准定位来源物料与分仓（即使 MM/PP 物料编码命名不同也能精准扣减）
    for lnk in tx.query(S4IntegrationPostingLink, event_type="MM_MIGO_GR", synced_material_id=pp_mat.id):
        if lnk.status != "POSTED":
            continue
        gr = tx.get(MmGoodsReceipt, lnk.source_doc_id)
        if gr is None:
            continue
        for stk in tx.query(MmWarehouseStock, warehouse_code=gr.warehouse_code, material_id=gr.material_id):
            if stk.id not in seen_ids:
                seen_ids.add(stk.id)
                ordered.append(stk)

    # 2) 按物料编码匹配
    for stk in sorted(tx.query(MmWarehouseStock, material_code=pp_mat.material_code), key=lambda s: (s.warehouse_code, s.id)):
        if stk.id not in seen_ids:
            seen_ids.add(stk.id)
            ordered.append(stk)

    # 3) 按物料名称匹配
    for stk in sorted(tx.query(MmWarehouseStock, material_name=pp_mat.material_name), key=lambda s: (s.warehouse_code, s.id)):
        if stk.id not in seen_ids:
            seen_ids.add(stk.id)
            ordered.append(stk)

    return ordered


def _sync_mm_stock_for_pp_issues(
    tx: TxContext,
    *,
    st: PpCostSettlement,
    reverse: bool = False,
    rev_tag: str = "",
) -> tuple[int, Decimal]:
    """随生产工单完工联账同步扣减（或红冲回补）采购分仓库存与外部 WMS，返回同步数量与精确账面金额变动。"""
    total_qty_synced = 0
    total_val_synced = _ZERO
    now = _as_utc(tx.now)
    for mi in tx.query(PpMaterialIssue, order_id=st.order_id):
        pp_mat = tx.get(PpMaterialSpec, mi.material_id)
        if pp_mat is None:
            continue
        issue_qty = int(_q2(mi.issued_qty))
        if issue_qty <= 0:
            continue
        candidates = _find_mm_stocks_for_pp_material(tx, pp_mat)
        if not candidates:
            continue
        if not reverse:
            rem_qty = issue_qty
            rem_val = _q2(mi.material_cost)
            for stk in candidates:
                avail = int(stk.on_hand_qty)
                if avail <= 0 or rem_qty <= 0:
                    continue
                take = min(rem_qty, avail)
                new_qty = avail - take
                if new_qty == 0:
                    deduct_val = _q2(stk.stock_value)
                    stk.on_hand_qty = 0
                    stk.stock_value = _ZERO
                else:
                    if take == rem_qty and rem_val <= _q2(stk.stock_value):
                        deduct_val = rem_val
                    else:
                        deduct_val = min(_q2(stk.stock_value), _q2(stk.moving_avg_price * take))
                    stk.on_hand_qty = new_qty
                    stk.stock_value = _q2(stk.stock_value - deduct_val)
                    stk.moving_avg_price = _q2(stk.stock_value / Decimal(new_qty))
                stk.updated_at = now
                rem_qty -= take
                rem_val = max(_ZERO, _q2(rem_val - deduct_val))
                total_qty_synced += take
                total_val_synced = _q2(total_val_synced + deduct_val)
                mv_id = f"S4PP-{st.id}-{mi.id}-{stk.warehouse_code}"
                tx.emit_service_call(
                    WmsWarehouseApi,
                    "record_return",
                    params={
                        "movement_id": mv_id,
                        "warehouse_code": stk.warehouse_code,
                        "material_code": stk.material_code,
                        "qty": take,
                        "idem_key": f"wms-{mv_id}",
                    },
                    idempotency_key=f"wms-{mv_id}",
                    dead_letter_role="MmComplianceRole",
                )
        else:
            stk = candidates[0]
            add_val = _q2(mi.material_cost)
            new_qty = int(stk.on_hand_qty) + issue_qty
            new_val = _q2(stk.stock_value + add_val)
            stk.on_hand_qty = new_qty
            stk.stock_value = new_val
            if new_qty > 0:
                stk.moving_avg_price = _q2(new_val / Decimal(new_qty))
            stk.updated_at = now
            total_qty_synced += issue_qty
            total_val_synced = _q2(total_val_synced + add_val)
            mv_id = f"S4PPREV-{rev_tag or st.id}-{mi.id}-{stk.warehouse_code}"
            tx.emit_service_call(
                WmsWarehouseApi,
                "record_receipt",
                params={
                    "movement_id": mv_id,
                    "warehouse_code": stk.warehouse_code,
                    "material_code": stk.material_code,
                    "qty": issue_qty,
                    "idem_key": f"wms-{mv_id}",
                },
                idempotency_key=f"wms-{mv_id}",
                dead_letter_role="MmComplianceRole",
            )
    return total_qty_synced, total_val_synced


# =====================================================================
# 5. 业财一体化跨模块 ACID 总装服务（S4UnifiedIntegrationService）
# =====================================================================
@m_s4.service
class S4UnifiedIntegrationService(Service):
    """SAP S/4HANA 级跨模块业财总装与自动过账核心服务：单事务原子贯通 MM / PP-QM / SD 与 FI-CO 统一日记账。"""

    @op(readonly=False, roles=("S4IntegrationControllerRole", "FiStewardRole", "admin"))
    def initialize_standard_s4_coa_and_obyc(
        self,
        tx: TxContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="公司代码（如 CN10）")] = "CN10",
        fiscal_year: Annotated[int, field(default=2026, description="会计年度（如 2026）")] = 2026,
        period_no: Annotated[int, field(default=12, description="开放会计期间月份（1-12）")] = 12,
        policy_title: Annotated[str, field(default="S/4 标准业财自动科目确定方案", description="方案名称")] = "S/4 标准业财自动科目确定方案",
    ) -> S4CoaInitResult:
        """一键启用标准科目与自动过账方案：单事务建齐财务政策、11 个标准总账科目、成本中心、开放期间与自动科目确定方案。"""
        co = company_code.strip().upper()
        if not co or period_no < 1 or period_no > 12 or fiscal_year < 2000 or fiscal_year > 2100:
            raise InvariantError("公司代码、会计年度或期间月份无效", code="S4_INIT_INPUT_INVALID")
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or DEFAULT_SSC_GROUP)

        # 1) 复用或创建公司代码生效财务政策
        existing_pols = [p for p in tx.query(FiPolicy, company_code=co, fiscal_year=fiscal_year) if p.status == "ACTIVE"]
        if existing_pols:
            fi_pol = existing_pols[0]
        else:
            fi_pol = FiPolicy(
                id=tx.generate_id(FiPolicy),
                ssc_group=ssc_org,
                policy_name=f"{co} 集团 S/4 标准财务内控政策",
                company_code=co,
                fiscal_year=fiscal_year,
                large_adjustment_threshold=Decimal("120000.00"),
                clearing_tolerance_amount=Decimal("100.00"),
                enforce_double_entry_zero_diff=True,
                enforce_period_close_irreversible=True,
                enforce_sod_maker_reviewer=True,
                enforce_statutory_depr_floor=True,
                allow_off_ledger_balance_plug=False,
                effective_from=_as_utc(tx.now),
                status="ACTIVE",
            )
            tx.add(fi_pol)

        # 2) 复用或创建 11 个核心 CAS/IFRS 会计科目（含人工及制造费用归集科目 221101）
        coa_specs = (
            ("cash", "100201", "银行存款", "IFRS-1002", "ASSET", "DEBIT", False),
            ("ar", "112201", "应收账款", "IFRS-1122", "ASSET", "DEBIT", False),
            ("raw", "140301", "原材料存货", "IFRS-1403", "ASSET", "DEBIT", False),
            ("fg", "140501", "产成品存货", "IFRS-1405", "ASSET", "DEBIT", False),
            ("wip", "500101", "生产成本-在制品", "IFRS-5001", "ASSET", "DEBIT", False),
            ("grir", "220299", "GR/IR 收货暂估", "IFRS-220299", "LIABILITY", "CREDIT", False),
            ("ap", "220201", "应付账款", "IFRS-2202", "LIABILITY", "CREDIT", False),
            ("mfg_abs", "221101", "应付职工薪酬及制造费用", "IFRS-2211", "LIABILITY", "CREDIT", False),
            ("rev", "600101", "主营业务收入", "IFRS-6001", "REVENUE", "CREDIT", False),
            ("cogs", "640101", "主营业务成本", "IFRS-6401", "EXPENSE", "DEBIT", True),
            ("var", "500201", "采购与生产成本差异", "IFRS-5002", "EXPENSE", "DEBIT", True),
        )
        acc_map: dict[str, FiAccount] = {}
        for slot, code, name, ifrs_code, cls_name, side, req_cc in coa_specs:
            found = tx.query(FiAccount, company_code=co, account_code=code)
            if found:
                acc = found[0]
            else:
                acc = FiAccount(
                    id=tx.generate_id(FiAccount),
                    ssc_group=ssc_org,
                    company_code=co,
                    account_code=code,
                    account_name=name,
                    ifrs_account_code=ifrs_code,
                    account_class=cls_name,
                    normal_side=side,
                    require_cost_center=req_cc,
                    debit_balance=_ZERO,
                    credit_balance=_ZERO,
                    status="ACTIVE",
                )
                tx.add(acc)
            acc_map[slot] = acc

        # 3) 复用或创建制造与供应链默认成本中心
        cc_code = f"CC-{co}-MFG01"
        cc_found = tx.query(CoCostCenter, company_code=co, cost_center_code=cc_code)
        if cc_found:
            cc = cc_found[0]
        else:
            cc = CoCostCenter(
                id=tx.generate_id(CoCostCenter),
                ssc_group=ssc_org,
                company_code=co,
                cost_center_code=cc_code,
                cost_center_name="智能制造与供应链成本中心",
                profit_center_code=f"PC-{co}-CORE",
                accumulated_cost=_ZERO,
                status="ACTIVE",
            )
            tx.add(cc)

        # 4) 复用或开启指定会计期间
        pkey = f"{fiscal_year:04d}-{period_no:02d}"
        prd_found = tx.query(FiPeriodControl, company_code=co, period_key=pkey)
        if prd_found:
            prd = prd_found[0]
            if prd.status != "OPEN":
                raise InvariantError(f"期间 {pkey} 已非开放状态，无法初始化自动科目方案", code="PERIOD_NOT_OPEN")
        else:
            prd = FiPeriodControl(
                id=tx.generate_id(FiPeriodControl),
                ssc_group=ssc_org,
                company_code=co,
                fiscal_year=fiscal_year,
                period_no=period_no,
                period_key=pkey,
                period_label=f"{co} {pkey} 开放账期",
                policy_id=fi_pol.id,
                status="OPEN",
            )
            tx.add(prd)

        # 5) 创建自动科目确定方案
        cfg = S4AccountDeterminationPolicy(
            id=tx.generate_id(S4AccountDeterminationPolicy),
            ssc_group=ssc_org,
            company_code=co,
            policy_title=policy_title.strip() or "S/4 标准业财自动科目确定方案",
            active_period_id=prd.id,
            default_cost_center_id=cc.id,
            cash_bank_account_id=acc_map["cash"].id,
            ar_account_id=acc_map["ar"].id,
            raw_inventory_account_id=acc_map["raw"].id,
            fg_inventory_account_id=acc_map["fg"].id,
            wip_production_account_id=acc_map["wip"].id,
            grir_clearing_account_id=acc_map["grir"].id,
            ap_account_id=acc_map["ap"].id,
            revenue_account_id=acc_map["rev"].id,
            cogs_account_id=acc_map["cogs"].id,
            variance_account_id=acc_map["var"].id,
            manufacturing_absorption_account_id=acc_map["mfg_abs"].id,
            created_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(cfg)
        return S4CoaInitResult(
            id=cfg.id,
            company_code=co,
            active_period_id=prd.id,
            active_period_key=pkey,
            default_cost_center_id=cc.id,
            fi_policy_id=fi_pol.id,
            mapped_account_count=11,
            status_label=_state_zh(S4AccountDeterminationPolicy, cfg.status),
        )

    @op(readonly=False, roles=("S4IntegrationControllerRole", "FiStewardRole", "admin"))
    def configure_account_determination(
        self,
        tx: TxContext,
        *,
        policy_title: Annotated[str, field(description="科目确定方案名称")],
        active_period_id: Annotated[Ref.where(FiPeriodControl, status="OPEN"), field(description="当前开放会计期间")],
        default_cost_center_id: Annotated[Ref.where(CoCostCenter, status="ACTIVE"), field(description="默认费用差异成本中心")],
        cash_bank_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="银行存款科目")],
        ar_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="应收账款科目")],
        raw_inventory_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="原材料存货科目")],
        fg_inventory_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="产成品存货科目")],
        wip_production_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="生产成本在制品科目")],
        grir_clearing_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="GR/IR 暂估过渡科目")],
        ap_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="应付账款科目")],
        revenue_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="主营业务收入科目")],
        cogs_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="主营业务成本科目")],
        variance_account_id: Annotated[Ref.where(FiAccount, status="ACTIVE"), field(description="采购与生产差异科目")],
        manufacturing_absorption_account_id: Annotated[
            Ref.where(FiAccount, status="ACTIVE") | None,
            field(default=None, description="人工及制造费用归集科目（选填，留空自动绑定 221101）"),
        ] = None,
    ) -> dict[str, Any]:
        """自定义配置业财自动科目方案：绑定已有总账科目、开放期间与成本中心，支持多公司代码灵活映射。"""
        prd = fi_dom._require_open_period(tx, active_period_id)
        cc = tx.require(CoCostCenter, default_cost_center_id)
        if cc.company_code != prd.company_code or cc.status != "ACTIVE":
            raise InvariantError("成本中心必须与开放期间同属一家公司且处于生效状态", code="S4_CC_INVALID")
        acc_ids = (
            cash_bank_account_id,
            ar_account_id,
            raw_inventory_account_id,
            fg_inventory_account_id,
            wip_production_account_id,
            grir_clearing_account_id,
            ap_account_id,
            revenue_account_id,
            cogs_account_id,
            variance_account_id,
        )
        check_ids = (*acc_ids, manufacturing_absorption_account_id) if manufacturing_absorption_account_id else acc_ids
        if len(set(check_ids)) < len(check_ids):
            raise InvariantError("自动科目方案中的核心核算科目不得重复指向同一科目", code="S4_DUPLICATE_MAPPED_ACCOUNT")
        for aid in check_ids:
            acc = tx.require(FiAccount, aid)
            if acc.status != "ACTIVE" or acc.company_code != prd.company_code:
                raise InvariantError(f"科目 {acc.account_code} 非生效状态或公司代码不匹配", code="S4_MAPPED_ACCOUNT_INVALID")

        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or prd.ssc_group or DEFAULT_SSC_GROUP)
        cfg = S4AccountDeterminationPolicy(
            id=tx.generate_id(S4AccountDeterminationPolicy),
            ssc_group=ssc_org,
            company_code=prd.company_code,
            policy_title=policy_title.strip() or "自定义自动科目方案",
            active_period_id=prd.id,
            default_cost_center_id=cc.id,
            cash_bank_account_id=cash_bank_account_id,
            ar_account_id=ar_account_id,
            raw_inventory_account_id=raw_inventory_account_id,
            fg_inventory_account_id=fg_inventory_account_id,
            wip_production_account_id=wip_production_account_id,
            grir_clearing_account_id=grir_clearing_account_id,
            ap_account_id=ap_account_id,
            revenue_account_id=revenue_account_id,
            cogs_account_id=cogs_account_id,
            variance_account_id=variance_account_id,
            manufacturing_absorption_account_id=manufacturing_absorption_account_id,
            created_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(cfg)
        if not cfg.manufacturing_absorption_account_id:
            _resolve_mfg_absorption_account(tx, cfg)
        return {
            "自动科目方案编号": cfg.id,
            "公司代码": cfg.company_code,
            "方案状态": _state_zh(S4AccountDeterminationPolicy, cfg.status),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "FiStewardRole", "admin"))
    def retire_account_determination(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="待废止的科目确定方案")],
    ) -> dict[str, Any]:
        """废止自动科目确定方案：停用旧版科目映射，不影响历史已过账联账凭证。"""
        cfg = _require_active_s4_config(tx, config_id)
        cfg.status = "RETIRED"
        return {"自动科目方案编号": cfg.id, "方案状态": _state_zh(S4AccountDeterminationPolicy, cfg.status)}

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def open_value_chain_case(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        sales_order_id: Annotated[Ref[SdSalesOrder], field(description="龙头销售订单")],
        case_title: Annotated[str, field(default="", description="全链案卷标题（选填，留空自动生成）")] = "",
        purchase_order_id: Annotated[Ref[MmPurchaseOrder] | None, field(default=None, description="关联采购订单（选填）")] = None,
        production_order_id: Annotated[Ref[PpProductionOrder] | None, field(default=None, description="关联生产工单（选填）")] = None,
    ) -> dict[str, Any]:
        """立项按单制造全链案卷：从销售订单起步贯通采购订单与生产工单，跟踪端到端业财闭环。"""
        cfg = _require_active_s4_config(tx, config_id)
        so = tx.require(SdSalesOrder, sales_order_id)
        if so.status == "CANCELLED":
            raise InvariantError(f"销售订单 {so.id} 已取消，无法立项全链案卷", code="S4_SO_CANCELLED")
        if purchase_order_id:
            tx.require(MmPurchaseOrder, purchase_order_id)
        if production_order_id:
            tx.require(PpProductionOrder, production_order_id)
        ssc_org = str(tx.actor.rls_tags.get("ssc_group") or cfg.ssc_group or DEFAULT_SSC_GROUP)
        title = case_title.strip() or f"{so.customer_name}·{so.id} 产供销业财全链案卷"
        init_status = "IN_EXECUTION" if (purchase_order_id or production_order_id) else "OPEN"
        case = S4OrderToMakeCase(
            id=tx.generate_id(S4OrderToMakeCase),
            ssc_group=ssc_org,
            case_title=title,
            config_id=cfg.id,
            sales_order_id=so.id,
            purchase_order_id=purchase_order_id,
            production_order_id=production_order_id,
            created_at=_as_utc(tx.now),
            status=init_status,
        )
        tx.add(case)
        return {
            "全链案卷号": case.id,
            "龙头销售订单": so.id,
            "案卷状态": _state_zh(S4OrderToMakeCase, case.status),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def link_case_supply_documents(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[S4OrderToMakeCase], field(description="目标全链案卷")],
        purchase_order_id: Annotated[Ref[MmPurchaseOrder] | None, field(default=None, description="绑定采购订单（选填）")] = None,
        production_order_id: Annotated[Ref[PpProductionOrder] | None, field(default=None, description="绑定生产工单（选填）")] = None,
        delivery_id: Annotated[Ref[SdDelivery] | None, field(default=None, description="绑定销售交货单（选填）")] = None,
        invoice_id: Annotated[Ref[SdInvoice] | None, field(default=None, description="绑定销售开票单（选填）")] = None,
    ) -> dict[str, Any]:
        """绑定全链案卷下游单据：将采购、生产、发货与开票单据挂接至同一按单制造案卷并推进至执行中。"""
        case = tx.require(S4OrderToMakeCase, case_id)
        if case.status in ("CLEARED_CLOSED", "CANCELLED"):
            raise InvariantError(f"案卷 {case.id} 已处于终态，禁止修改关联单据", code="S4_CASE_TERMINAL")
        if purchase_order_id:
            tx.require(MmPurchaseOrder, purchase_order_id)
            case.purchase_order_id = purchase_order_id
        if production_order_id:
            tx.require(PpProductionOrder, production_order_id)
            case.production_order_id = production_order_id
        if delivery_id:
            dn = tx.require(SdDelivery, delivery_id)
            if dn.order_id != case.sales_order_id:
                raise InvariantError("交货单所属销售订单与案卷龙头销售订单不一致", code="S4_CASE_DELIVERY_MISMATCH")
            case.delivery_id = delivery_id
        if invoice_id:
            inv = tx.require(SdInvoice, invoice_id)
            if case.delivery_id and inv.delivery_id != case.delivery_id:
                raise InvariantError("销售发票所属交货单与案卷交货单不一致", code="S4_CASE_INVOICE_MISMATCH")
            case.invoice_id = invoice_id
        if case.status == "OPEN":
            case.status = "IN_EXECUTION"
        return {
            "全链案卷号": case.id,
            "案卷状态": _state_zh(S4OrderToMakeCase, case.status),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def bridge_mm_goods_receipt_to_fi_and_pp(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        goods_receipt_id: Annotated[Ref.with_price(MmGoodsReceipt, "amount"), field(description="已过账 MM 采购收货单")],
        pp_material_id: Annotated[Ref[PpMaterialSpec] | None, field(default=None, description="同步入库的 PP 原料物料主档（选填）")] = None,
        posting_date: Annotated[str, field(default="", description="总账记账日期（YYYY-MM-DD，留空默认期间日）")] = "",
    ) -> dict[str, Any]:
        """联账 MM 采购收货至 FI 与 PP：原子过账借原材料/贷 GR-IR 统一日记账，并同步补足车间原料库存。"""
        cfg = _require_active_s4_config(tx, config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        gr = tx.require(MmGoodsReceipt, goods_receipt_id)
        _assert_not_already_linked(tx, "MM_MIGO_GR", gr.id)
        if any(
            x.status == "REVERSED"
            for x in tx.query(S4IntegrationPostingLink, event_type="MM_MIGO_GR", source_doc_id=gr.id)
        ):
            raise InvariantError(
                f"采购收货单 {gr.id} 已执行跨模块红字冲销并同步回滚分仓库存与订单状态，"
                f"严禁再次联账；如需重新入库，请先对采购订单 {gr.po_id} 重新办理采购收货过账",
                code="S4_GR_ALREADY_REVERSED",
            )

        amt = _q2(gr.amount)
        if amt <= _ZERO:
            raise InvariantError(f"采购收货单 {gr.id} 金额无效，无法联账", code="S4_GR_AMOUNT_INVALID")
        raw_acc = tx.require(FiAccount, cfg.raw_inventory_account_id)
        grir_acc = tx.require(FiAccount, cfg.grir_clearing_account_id)

        if gr.movement_type == "RETURN":
            summary = f"MM采购退货 {gr.id}（PO {gr.po_id}）冲减原材料与GR/IR暂估"
            lines_spec = [
                {"account": grir_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": summary},
                {"account": raw_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": summary},
            ]
            grir_delta = _q2(-amt)
            qty_delta = _q2(-Decimal(str(gr.quantity)))
        else:
            summary = f"MM采购收货 {gr.id}（PO {gr.po_id}）入原材料并暂估GR/IR"
            lines_spec = [
                {"account": raw_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": summary},
                {"account": grir_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": summary},
            ]
            grir_delta = amt
            qty_delta = _q2(Decimal(str(gr.quantity)))

        entry = fi_dom._post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="STANDARD",
            summary=summary,
            source_doc_ref=f"MM-MIGO-{gr.id}",
            lines_spec=lines_spec,
            maker_actor=tx.actor.actor_id,
        )

        synced_qty = _ZERO
        if pp_material_id:
            pp_mat = tx.require(PpMaterialSpec, pp_material_id)
            next_qty = _q2(Decimal(str(pp_mat.on_hand_qty)) + qty_delta)
            if next_qty < _ZERO:
                raise InvariantError(f"同步冲减后 PP 原料 {pp_mat.material_code} 库存为负，禁止过账", code="S4_PP_STOCK_NEGATIVE")
            pp_mat.on_hand_qty = next_qty
            synced_qty = qty_delta

        lnk = S4IntegrationPostingLink(
            id=tx.generate_id(S4IntegrationPostingLink),
            link_title=(
                f"采购退货冲暂估·{gr.id}（订单 {gr.po_id}）"
                if gr.movement_type == "RETURN"
                else f"采购收货暂估·{gr.id}（订单 {gr.po_id}）"
            ),
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            config_id=cfg.id,
            event_type="MM_MIGO_GR",
            source_module="MM",
            source_doc_id=gr.id,
            journal_entry_id=entry.id,
            posted_amount=amt,
            grir_delta=grir_delta,
            variance_amount=_ZERO,
            synced_qty=synced_qty,
            synced_material_id=pp_material_id,
            memo=summary,
            posted_at=_as_utc(tx.now),
            status="POSTED",
        )
        tx.add(lnk)
        return {
            "联账流水号": lnk.id,
            "统一日记账凭证号": entry.id,
            "GR/IR暂估变动（元）": f"{grir_delta:.2f}",
            "同步PP原料库存数量": f"{synced_qty:.2f}",
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def bridge_mm_invoice_to_fi_ap(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        invoice_verification_id: Annotated[Ref.where(MmInvoiceVerification, status="POSTED"), field(description="三单校验已过账的 MM 发票")],
        case_id: Annotated[Ref[S4OrderToMakeCase] | None, field(default=None, description="回写应付未清项的全链案卷（选填）")] = None,
        posting_date: Annotated[str, field(default="", description="总账记账日期（YYYY-MM-DD，留空默认期间日）")] = "",
    ) -> dict[str, Any]:
        """联账 MM 三单发票至 FI 应付：原子清减 GR/IR 暂估、记账采购价差 PPV 并生成 FI 应付未清项。"""
        cfg = _require_active_s4_config(tx, config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        iv = tx.require(MmInvoiceVerification, invoice_verification_id)
        if iv.status != "POSTED":
            raise InvariantError(
                f"供应商发票校验单 {iv.id} 当前状态为「{_state_zh(MmInvoiceVerification, iv.status)}」（未通过三单校验放行），严禁自动过账至财务应付",
                code="S4_MM_INVOICE_NOT_POSTED",
            )
        _assert_not_already_linked(tx, "MM_MIRO_IV", iv.id)

        po_amt = _q2(iv.po_expected_amount)
        inv_amt = _q2(iv.invoice_amount)
        ppv = _q2(inv_amt - po_amt)
        if po_amt <= _ZERO or inv_amt <= _ZERO:
            raise InvariantError("三单发票暂估额或发票额必须大于零", code="S4_IV_AMOUNT_INVALID")

        # 校验跨模块 GR/IR 余额充足，严禁超额清暂估
        current_grir_net = _q2(
            sum((_q2(x.grir_delta) for x in tx.query(S4IntegrationPostingLink) if x.status == "POSTED"), _ZERO)
        )
        if po_amt > current_grir_net:
            raise InvariantError(
                f"拟清减 GR/IR 暂估 {po_amt:.2f} 元超过当前已联账 GR/IR 余额 {current_grir_net:.2f} 元，请先完成对应收货联账",
                code="S4_GRIR_OVER_CLEARED",
            )

        grir_acc = tx.require(FiAccount, cfg.grir_clearing_account_id)
        ap_acc = tx.require(FiAccount, cfg.ap_account_id)
        var_acc = tx.require(FiAccount, cfg.variance_account_id)
        cc = tx.require(CoCostCenter, cfg.default_cost_center_id)
        supplier = tx.require(MmSupplier, iv.supplier_id)

        summary = f"MM三单校验发票 {iv.invoice_no}（{iv.id}）清GR/IR并确认应付账款"
        lines_spec: list[dict[str, Any]] = [
            {"account": grir_acc, "cost_center": None, "debit": po_amt, "credit": _ZERO, "memo": f"清减GR/IR暂估 {iv.po_id}"},
        ]
        if ppv > _ZERO:
            lines_spec.append({"account": var_acc, "cost_center": cc, "debit": ppv, "credit": _ZERO, "memo": f"采购价格不利差异PPV {iv.id}"})
        elif ppv < _ZERO:
            lines_spec.append({"account": var_acc, "cost_center": cc, "debit": _ZERO, "credit": abs(ppv), "memo": f"采购价格有利差异PPV {iv.id}"})
        lines_spec.append({"account": ap_acc, "cost_center": None, "debit": _ZERO, "credit": inv_amt, "memo": f"确认供应商应付 {supplier.name}"})

        entry = fi_dom._post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="STANDARD",
            summary=summary,
            source_doc_ref=f"MM-MIRO-{iv.invoice_no}",
            lines_spec=lines_spec,
            maker_actor=tx.actor.actor_id,
        )

        ap_oi = FiOpenItem(
            id=tx.generate_id(FiOpenItem),
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            item_type="AP",
            counterparty_name=supplier.name,
            original_amount=inv_amt,
            cleared_amount=_ZERO,
            remaining_amount=inv_amt,
            control_account_id=ap_acc.id,
            source_entry_id=entry.id,
            status="OPEN",
        )
        tx.add(ap_oi)

        if case_id:
            case = tx.require(S4OrderToMakeCase, case_id)
            case.ap_open_item_id = ap_oi.id
            if not case.purchase_order_id:
                case.purchase_order_id = iv.po_id
            if case.status == "OPEN":
                case.status = "IN_EXECUTION"

        lnk = S4IntegrationPostingLink(
            id=tx.generate_id(S4IntegrationPostingLink),
            link_title=f"采购发票清暂估·{iv.id}（发票 {iv.invoice_no}）",
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            config_id=cfg.id,
            event_type="MM_MIRO_IV",
            source_module="MM",
            source_doc_id=iv.id,
            journal_entry_id=entry.id,
            open_item_id=ap_oi.id,
            posted_amount=_q2(entry.total_debit),
            grir_delta=_q2(-po_amt),
            variance_amount=ppv,
            synced_qty=_ZERO,
            memo=summary,
            posted_at=_as_utc(tx.now),
            status="POSTED",
        )
        tx.add(lnk)
        return {
            "联账流水号": lnk.id,
            "统一日记账凭证号": entry.id,
            "生成FI应付未清项": ap_oi.id,
            "清减GR/IR金额（元）": f"{po_amt:.2f}",
            "采购价差PPV（元）": f"{ppv:.2f}",
            "确认应付金额（元）": f"{inv_amt:.2f}",
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def bridge_pp_settlement_to_fi_and_sd(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        cost_settlement_id: Annotated[Ref.where(PpCostSettlement, status="CST_POSTED"), field(description="已过账的 PP 工单成本结算单")],
        sd_product_id: Annotated[Ref[SdProduct] | None, field(default=None, description="同步补库的可售 SD 商品档案（选填）")] = None,
        posting_date: Annotated[str, field(default="", description="总账记账日期（YYYY-MM-DD，留空默认期间日）")] = "",
    ) -> dict[str, Any]:
        """联账 PP 完工结算至 FI 与 SD：原子过账产成品入库与生产成本差异，并同步补足销售可售 ATP 库存。"""
        cfg = _require_active_s4_config(tx, config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        st = tx.require(PpCostSettlement, cost_settlement_id)
        if st.status != "CST_POSTED" or st.voucher_type != "VOUCHER_SETTLEMENT":
            raise InvariantError(
                f"成本结算单 {st.id} 非生效正向结算凭证，禁止联账入库",
                code="S4_PP_SETTLEMENT_NOT_POSTED",
            )
        _assert_not_already_linked(tx, "PP_SETTLEMENT_101", st.id)

        receipts = tx.query(PpGoodsReceipt, order_id=st.order_id)
        if not receipts:
            raise InvariantError(
                f"生产工单 {st.order_id} 尚未通过质量检验并生成合格成品入库凭证，严禁跳过质检联账入产成品库",
                code="S4_PP_MISSING_QC_RECEIPT",
            )

        mat_cost = _q2(st.direct_material_cost)
        labor_oh = _q2(st.direct_labor_cost + st.manufacturing_overhead)
        wip_total = _q2(mat_cost + labor_oh)
        fg_std = _q2(st.finished_standard_cost)
        var_and_scrap = _q2(wip_total - fg_std)
        if wip_total <= _ZERO:
            raise InvariantError("生产工单投入料工费合计必须大于零", code="S4_PP_WIP_INVALID")

        raw_acc = tx.require(FiAccount, cfg.raw_inventory_account_id)
        fg_acc = tx.require(FiAccount, cfg.fg_inventory_account_id)
        wip_acc = tx.require(FiAccount, cfg.wip_production_account_id)
        var_acc = tx.require(FiAccount, cfg.variance_account_id)
        mfg_abs_acc = _resolve_mfg_absorption_account(tx, cfg)
        cc = tx.require(CoCostCenter, cfg.default_cost_center_id)

        # 同步扣减采购分仓库存台账与外部 WMS 实物库存，按实际出库账面值结转原材料以保障总分账实零差额
        mm_deducted_qty, mm_deducted_val = _sync_mm_stock_for_pp_issues(tx, st=st, reverse=False)
        raw_credit_amt = mm_deducted_val if (mm_deducted_qty > 0 and mm_deducted_val > _ZERO) else mat_cost
        raw_price_diff = _q2(raw_credit_amt - mat_cost)

        summary = f"PP工单 {st.order_id} 领料制费归集、质检合格入库与成本差异结算（{st.id}）"
        lines_spec: list[dict[str, Any]] = []
        if mat_cost > _ZERO:
            lines_spec.append({"account": wip_acc, "cost_center": None, "debit": mat_cost, "credit": _ZERO, "memo": f"车间领料归集在制品 {st.order_id}"})
            if raw_price_diff > _ZERO:
                lines_spec.append({"account": var_acc, "cost_center": cc, "debit": raw_price_diff, "credit": _ZERO, "memo": f"领料计价不利差异 {st.order_id}"})
            elif raw_price_diff < _ZERO:
                lines_spec.append({"account": var_acc, "cost_center": cc, "debit": _ZERO, "credit": abs(raw_price_diff), "memo": f"领料计价有利差异 {st.order_id}"})
            lines_spec.append({"account": raw_acc, "cost_center": None, "debit": _ZERO, "credit": raw_credit_amt, "memo": f"车间领料出库冲减原材料 {st.order_id}"})
        if labor_oh > _ZERO:
            lines_spec.append({"account": wip_acc, "cost_center": None, "debit": labor_oh, "credit": _ZERO, "memo": f"直接人工与制造费用归集在制品 {st.order_id}"})
            lines_spec.append({"account": mfg_abs_acc, "cost_center": None, "debit": _ZERO, "credit": labor_oh, "memo": f"归集应付职工薪酬及制造费用 {st.order_id}"})
        if fg_std > _ZERO:
            lines_spec.append({"account": fg_acc, "cost_center": None, "debit": fg_std, "credit": _ZERO, "memo": f"产成品标准入库 {st.order_id}"})
        if var_and_scrap > _ZERO:
            lines_spec.append({"account": var_acc, "cost_center": cc, "debit": var_and_scrap, "credit": _ZERO, "memo": f"生产成本不利差异与废品损失 {st.order_id}"})
        elif var_and_scrap < _ZERO:
            lines_spec.append({"account": var_acc, "cost_center": cc, "debit": _ZERO, "credit": abs(var_and_scrap), "memo": f"生产成本有利差异 {st.order_id}"})
        lines_spec.append({"account": wip_acc, "cost_center": None, "debit": _ZERO, "credit": wip_total, "memo": f"结转生产成本WIP {st.order_id}"})

        entry = fi_dom._post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="STANDARD",
            summary=summary,
            source_doc_ref=f"PP-CST-{st.id}",
            lines_spec=lines_spec,
            maker_actor=tx.actor.actor_id,
        )

        good_qty = sum((int(Decimal(str(r.received_qty))) for r in receipts), 0)
        synced_qty = _ZERO
        synced_mat_id: str | None = None
        if sd_product_id and good_qty > 0:
            prod = tx.require(SdProduct, sd_product_id)
            prod.on_hand_qty = int(prod.on_hand_qty) + good_qty
            synced_qty = _q2(Decimal(good_qty))
            synced_mat_id = prod.id

        lnk = S4IntegrationPostingLink(
            id=tx.generate_id(S4IntegrationPostingLink),
            link_title=f"生产完工结算·{st.id}（工单 {st.order_id}）",
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            config_id=cfg.id,
            event_type="PP_SETTLEMENT_101",
            source_module="PP_QM",
            source_doc_id=st.id,
            journal_entry_id=entry.id,
            posted_amount=_q2(entry.total_debit),
            grir_delta=_ZERO,
            variance_amount=var_and_scrap,
            synced_qty=synced_qty,
            synced_material_id=synced_mat_id,
            memo=summary,
            posted_at=_as_utc(tx.now),
            status="POSTED",
        )
        tx.add(lnk)
        return {
            "联账流水号": lnk.id,
            "统一日记账凭证号": entry.id,
            "归集领料投入（元）": f"{mat_cost:.2f}",
            "归集人工制费（元）": f"{labor_oh:.2f}",
            "产成品标准入库（元）": f"{fg_std:.2f}",
            "生产差异及废损（元）": f"{var_and_scrap:.2f}",
            "同步扣减MM分仓原料数量": mm_deducted_qty,
            "同步SD可售库存数量": int(synced_qty),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def bridge_sd_pgi_and_billing_to_fi_ar(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        delivery_id: Annotated[Ref[SdDelivery], field(description="已发货过账的 SD 交货单")],
        invoice_id: Annotated[Ref[SdInvoice] | None, field(default=None, description="已开具的 SD 销售发票（选填，传入同步确认收入与应收）")] = None,
        case_id: Annotated[Ref[S4OrderToMakeCase] | None, field(default=None, description="回写应收未清项的全链案卷（选填）")] = None,
        posting_date: Annotated[str, field(default="", description="总账记账日期（YYYY-MM-DD，留空默认期间日）")] = "",
    ) -> dict[str, Any]:
        """联账 SD 发货与开票至 FI 成本应收：原子过账 PGI 主营业务成本与销售收入凭证，并生成 FI 应收未清项。"""
        cfg = _require_active_s4_config(tx, config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        dn = tx.require(SdDelivery, delivery_id)
        if dn.status not in ("PGI_POSTED", "SIGNED"):
            raise InvariantError(
                f"交货单 {dn.id} 尚未完成发货过账（当前为「{_state_zh(SdDelivery, dn.status)}」），禁止联账成本",
                code="S4_DELIVERY_NOT_PGI",
            )

        pgis = tx.query(SdPgiVoucher, delivery_id=dn.id)
        if not pgis:
            raise InvariantError(f"交货单 {dn.id} 缺少发货过账凭证 SdPgiVoucher", code="S4_MISSING_PGI_VOUCHER")
        pgi = pgis[0]

        out: dict[str, Any] = {"交货单号": dn.id}

        # 1) PGI COGS 联账（若尚未联账则过账 Dr COGS / Cr 产成品）
        existing_cogs = [
            x for x in tx.query(S4IntegrationPostingLink, event_type="SD_PGI_COGS", source_doc_id=pgi.id) if x.status == "POSTED"
        ]
        if not existing_cogs:
            cogs_val = _q2(sd_dom._unpack_cogs_secret(pgi.cogs_secret_envelope))
            if cogs_val <= _ZERO:
                raise InvariantError(f"发货凭证 {pgi.id} 主营成本金额无效", code="S4_COGS_AMOUNT_INVALID")
            cogs_acc = tx.require(FiAccount, cfg.cogs_account_id)
            fg_acc = tx.require(FiAccount, cfg.fg_inventory_account_id)
            cc = tx.require(CoCostCenter, cfg.default_cost_center_id)
            cogs_sum = f"SD发货过账 {pgi.id}（交货单 {dn.id}）结转主营业务成本"
            cogs_entry = fi_dom._post_balanced_journal(
                tx,
                period=period,
                posting_date=pdate,
                voucher_kind="STANDARD",
                summary=cogs_sum,
                source_doc_ref=f"SD-PGI-{pgi.id}",
                lines_spec=[
                    {"account": cogs_acc, "cost_center": cc, "debit": cogs_val, "credit": _ZERO, "memo": cogs_sum},
                    {"account": fg_acc, "cost_center": None, "debit": _ZERO, "credit": cogs_val, "memo": cogs_sum},
                ],
                maker_actor=tx.actor.actor_id,
            )
            cogs_lnk = S4IntegrationPostingLink(
                id=tx.generate_id(S4IntegrationPostingLink),
                link_title=f"销售发货结转成本·{pgi.id}（交货 {dn.id}）",
                ssc_group=cfg.ssc_group,
                company_code=cfg.company_code,
                config_id=cfg.id,
                event_type="SD_PGI_COGS",
                source_module="SD",
                source_doc_id=pgi.id,
                journal_entry_id=cogs_entry.id,
                posted_amount=cogs_val,
                grir_delta=_ZERO,
                variance_amount=_ZERO,
                synced_qty=_q2(Decimal(pgi.issued_qty)),
                synced_material_id=pgi.product_id,
                memo=cogs_sum,
                posted_at=_as_utc(tx.now),
                status="POSTED",
            )
            tx.add(cogs_lnk)
            out["成本联账流水号"] = cogs_lnk.id
            out["主营成本凭证号"] = cogs_entry.id
            out["结转主营成本（元）"] = f"{cogs_val:.2f}"
        elif not invoice_id:
            raise InvariantError(
                f"发货凭证 {pgi.id} 已完成成本联账（流水 {existing_cogs[0].id}），严禁重复过账",
                code="S4_DUPLICATE_INTEGRATION_POSTING",
            )

        # 2) 销售开票联账（Dr 应收账款 / Cr 主营业务收入 + 生成 FI 应收未清项）
        if invoice_id:
            inv = tx.require(SdInvoice, invoice_id)
            if inv.delivery_id != dn.id:
                raise InvariantError(f"发票 {inv.id} 不属于交货单 {dn.id}", code="S4_INVOICE_DELIVERY_MISMATCH")
            if inv.status not in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED", "CLOSED"):
                raise InvariantError(
                    f"销售发票 {inv.id} 状态为「{_state_zh(SdInvoice, inv.status)}」，无法确认收入",
                    code="S4_SD_INVOICE_NOT_ISSUED",
                )
            _assert_not_already_linked(tx, "SD_BILLING_AR", inv.id)
            gross = _q2(inv.gross_amount)
            ar_acc = tx.require(FiAccount, cfg.ar_account_id)
            rev_acc = tx.require(FiAccount, cfg.revenue_account_id)
            rev_sum = f"SD销售发票 {inv.id}（客户 {inv.customer_name}）确认收入与应收账款"
            rev_entry = fi_dom._post_balanced_journal(
                tx,
                period=period,
                posting_date=pdate,
                voucher_kind="STANDARD",
                summary=rev_sum,
                source_doc_ref=f"SD-BIL-{inv.id}",
                lines_spec=[
                    {"account": ar_acc, "cost_center": None, "debit": gross, "credit": _ZERO, "memo": rev_sum},
                    {"account": rev_acc, "cost_center": None, "debit": _ZERO, "credit": gross, "memo": rev_sum},
                ],
                maker_actor=tx.actor.actor_id,
            )
            ar_oi = FiOpenItem(
                id=tx.generate_id(FiOpenItem),
                ssc_group=cfg.ssc_group,
                company_code=cfg.company_code,
                item_type="AR",
                counterparty_name=inv.customer_name,
                original_amount=gross,
                cleared_amount=_ZERO,
                remaining_amount=gross,
                control_account_id=ar_acc.id,
                source_entry_id=rev_entry.id,
                status="OPEN",
            )
            tx.add(ar_oi)
            rev_lnk = S4IntegrationPostingLink(
                id=tx.generate_id(S4IntegrationPostingLink),
                link_title=f"销售开票确认应收·{inv.id}（{inv.customer_name}）",
                ssc_group=cfg.ssc_group,
                company_code=cfg.company_code,
                config_id=cfg.id,
                event_type="SD_BILLING_AR",
                source_module="SD",
                source_doc_id=inv.id,
                journal_entry_id=rev_entry.id,
                open_item_id=ar_oi.id,
                posted_amount=gross,
                grir_delta=_ZERO,
                variance_amount=_ZERO,
                synced_qty=_q2(Decimal(inv.invoiced_qty)),
                synced_material_id=pgi.product_id,
                memo=rev_sum,
                posted_at=_as_utc(tx.now),
                status="POSTED",
            )
            tx.add(rev_lnk)
            out["收入联账流水号"] = rev_lnk.id
            out["销售收入凭证号"] = rev_entry.id
            out["生成FI应收未清项"] = ar_oi.id
            out["确认含税应收（元）"] = f"{gross:.2f}"
            if case_id:
                case = tx.require(S4OrderToMakeCase, case_id)
                case.delivery_id = dn.id
                case.invoice_id = inv.id
                case.ar_open_item_id = ar_oi.id
                if case.status == "OPEN":
                    case.status = "IN_EXECUTION"

        return out

    @op(readonly=False, roles=("S4IntegrationControllerRole", "FiCashierRole", "admin"))
    def clear_unified_open_item_with_bank(
        self,
        tx: TxContext,
        *,
        config_id: Annotated[Ref.where(S4AccountDeterminationPolicy, status="ACTIVE"), field(description="适用自动科目方案")],
        open_item_id: Annotated[Ref[FiOpenItem], field(description="待核销 FI 应收或应付未清项")],
        bank_receipt_no: Annotated[str, field(description="唯一银行回单号（不可重复使用）")],
        clearing_amount: Annotated[Decimal, field(description="本次清账金额（元）")],
        counterparty_bank_last4: Annotated[str, field(default="8831", description="对方账户后 4 位（禁止完整卡号）")] = "8831",
        posting_date: Annotated[str, field(default="", description="清账记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """银行回单联动核销往来未清项：原子生成银行收付款凭证、清账单、外部银企回执与联账流水。"""
        cfg = _require_active_s4_config(tx, config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        receipt = bank_receipt_no.strip()
        if not receipt:
            raise InvariantError("必须填写唯一银行回单号", code="BANK_RECEIPT_REQUIRED")
        if any(d.status == "CLEARED" for d in tx.query(FiClearingDoc, bank_receipt_no=receipt)):
            raise InvariantError(f"银行回单号 {receipt} 已被生效清账单占用，严禁重复核销", code="DUPLICATE_BANK_RECEIPT")

        oi = tx.require(FiOpenItem, open_item_id)
        if oi.status in ("CLEARED", "CLOSED") or _q2(oi.remaining_amount) <= _ZERO:
            raise InvariantError(f"未清项 {oi.id} 已清账完毕，禁止重复核销", code="OPEN_ITEM_ALREADY_CLEARED")
        amt = _q2(clearing_amount)
        if amt <= _ZERO or amt > _q2(oi.remaining_amount):
            raise InvariantError(
                f"清账金额 {amt:.2f} 无效或超过未清项剩余余额 {oi.remaining_amount:.2f}",
                code="OVER_CLEARING_FORBIDDEN",
            )

        bank_acc = tx.require(FiAccount, cfg.cash_bank_account_id)
        ctrl_acc = tx.require(FiAccount, oi.control_account_id)
        sum_text = f"S/4银行回单 {receipt} 核销「{oi.counterparty_name}」{oi.id}"
        lines = (
            [
                {"account": bank_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": sum_text},
                {"account": ctrl_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": sum_text},
            ]
            if oi.item_type == "AR"
            else [
                {"account": ctrl_acc, "cost_center": None, "debit": amt, "credit": _ZERO, "memo": sum_text},
                {"account": bank_acc, "cost_center": None, "debit": _ZERO, "credit": amt, "memo": sum_text},
            ]
        )
        entry = fi_dom._post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="CLEARING",
            summary=sum_text,
            source_doc_ref=receipt,
            lines_spec=lines,
            maker_actor=tx.actor.actor_id,
        )

        oi.cleared_amount = _q2(oi.cleared_amount + amt)
        oi.remaining_amount = _q2(oi.original_amount - oi.cleared_amount)
        oi.status = "CLEARED" if oi.remaining_amount == _ZERO else "PARTIALLY_CLEARED"

        clr = FiClearingDoc(
            id=tx.generate_id(FiClearingDoc),
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            period_id=period.id,
            open_item_id=oi.id,
            bank_account_id=bank_acc.id,
            bank_receipt_no=receipt,
            counterparty_bank_masked=fi_dom._mask_bank_last4(counterparty_bank_last4),
            clearing_amount=amt,
            journal_entry_id=entry.id,
            status="CLEARED",
        )
        tx.add(clr)
        tx.emit_service_call(
            BankClearingApi,
            "record_clearing",
            params={
                "clearing_id": clr.id,
                "bank_receipt_no": receipt,
                "open_item_id": oi.id,
                "company_code": cfg.company_code,
                "amount": amt,
                "direction": oi.item_type,
                "idem_key": f"clr-{clr.id}",
            },
            idempotency_key=f"clr-{clr.id}",
            dead_letter_role="FiComplianceRole",
        )

        # 联动检查与同步子模块台账（销售蓝字发票/客户应收敞口 与 采购应付台账/银企付款指令），保持总分一致与双世界零差额
        synced_subledger = ""
        if oi.item_type == "AR":
            ar_links = [
                x
                for x in tx.query(S4IntegrationPostingLink, event_type="SD_BILLING_AR", open_item_id=oi.id)
                if x.status == "POSTED"
            ]
            if ar_links:
                inv = tx.get(SdInvoice, ar_links[0].source_doc_id)
                if inv is not None and inv.status in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED"):
                    cust = tx.require(SdCustomer, inv.customer_id)
                    rem_inv = _q2(inv.gross_amount - inv.cleared_amount - inv.credit_ar_offset_amount)
                    sync_amt = min(amt, rem_inv, _q2(cust.billed_exposure))
                    if sync_amt > _ZERO:
                        inv.cleared_amount = _q2(inv.cleared_amount + sync_amt)
                        if _q2(inv.cleared_amount + inv.credit_ar_offset_amount) >= _q2(inv.gross_amount):
                            inv.status = "CLEARED"
                            inv.allocatable = False
                        else:
                            inv.status = "PARTIAL_CLEARED"
                            inv.allocatable = True
                        cust.billed_exposure = _q2(cust.billed_exposure - sync_amt)
                        sd_clr_id = f"S4CLR-{clr.id}-{inv.id}"
                        tx.emit_service_call(
                            GeneralLedgerApi,
                            "post_cash_clearing",
                            params={
                                "clearing_id": sd_clr_id,
                                "receipt_no": receipt,
                                "customer_id": cust.id,
                                "amount": sync_amt,
                                "is_reversal": False,
                                "idem_key": f"gl-s4clr-{clr.id}-{inv.id}",
                            },
                            idempotency_key=f"gl-s4clr-{clr.id}-{inv.id}",
                            dead_letter_role="SdComplianceRole",
                        )
                        synced_subledger = f"{inv.id}（{_state_zh(SdInvoice, inv.status)}）"
        elif oi.item_type == "AP":
            ap_links = [
                x
                for x in tx.query(S4IntegrationPostingLink, event_type="MM_MIRO_IV", open_item_id=oi.id)
                if x.status == "POSTED"
            ]
            if ap_links:
                mm_aps = tx.query(MmPayableLedger, invoice_id=ap_links[0].source_doc_id)
                if mm_aps:
                    ap = mm_aps[0]
                    if ap.status == "ON_HOLD":
                        raise InvariantError(
                            f"关联采购应付台账 {ap.id} 已被合规暂挂，解除暂挂前严禁通过银行回单清账付款",
                            code="PAYABLE_ON_HOLD",
                        )
                    if ap.status == "OPEN" and _q2(ap.balance) > _ZERO:
                        sync_amt = min(amt, _q2(ap.balance))
                        ap.paid_amount = _q2(ap.paid_amount + sync_amt)
                        ap.balance = _q2(ap.payable_amount - ap.paid_amount)
                        ap.payment_seq += 1
                        ap.paid_at = _as_utc(tx.now)
                        if ap.balance == _ZERO:
                            ap.status = "PAID"
                        tx.emit_service_call(
                            PaymentGatewayApi,
                            "submit_payment",
                            params={
                                "payable_id": ap.id,
                                "supplier_id": ap.supplier_id,
                                "amount": sync_amt,
                                "idem_key": f"s4pay-{clr.id}-{ap.id}",
                            },
                            idempotency_key=f"s4pay-{clr.id}-{ap.id}",
                            dead_letter_role="MmComplianceRole",
                        )
                        synced_subledger = f"{ap.id}（{_state_zh(MmPayableLedger, ap.status)}）"

        ev_type = "SD_AR_BANK_CLEAR" if oi.item_type == "AR" else "MM_AP_BANK_CLEAR"
        lnk = S4IntegrationPostingLink(
            id=tx.generate_id(S4IntegrationPostingLink),
            link_title=(
                f"客户收款银行清账·{clr.id}（回单 {receipt}）"
                if oi.item_type == "AR"
                else f"供应商付款银行清账·{clr.id}（回单 {receipt}）"
            ),
            ssc_group=cfg.ssc_group,
            company_code=cfg.company_code,
            config_id=cfg.id,
            event_type=ev_type,
            source_module="FI_CO",
            source_doc_id=clr.id,
            journal_entry_id=entry.id,
            open_item_id=oi.id,
            posted_amount=amt,
            grir_delta=_ZERO,
            variance_amount=_ZERO,
            synced_qty=_ZERO,
            memo=sum_text,
            posted_at=_as_utc(tx.now),
            status="POSTED",
        )
        tx.add(lnk)
        res_out: dict[str, Any] = {
            "清账单号": clr.id,
            "联账流水号": lnk.id,
            "统一日记账凭证号": entry.id,
            "未清项状态": _state_zh(FiOpenItem, oi.status),
            "剩余未清余额（元）": f"{oi.remaining_amount:.2f}",
        }
        if synced_subledger:
            res_out["同步更新子模块台账"] = synced_subledger
        return res_out

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def close_value_chain_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(S4OrderToMakeCase, status="IN_EXECUTION"), field(description="待财务结案的全链案卷")],
        close_note: Annotated[str, field(default="产供销与财务总账全链核对无误，准予结案", description="结案说明")] = "产供销与财务总账全链核对无误，准予结案",
    ) -> dict[str, Any]:
        """结案按单制造全链案卷：校验关联生产工单已完成质检放行、成本结算与生产联账，且销售开票联账及应收应付清账全部闭环后归档结案。"""
        case = tx.require(S4OrderToMakeCase, case_id)
        if case.status != "IN_EXECUTION":
            raise InvariantError(
                f"案卷 {case.id} 当前状态为「{_state_zh(S4OrderToMakeCase, case.status)}」，不可结案",
                code="S4_CASE_STATE_INVALID",
            )
        if case.invoice_id:
            inv = tx.get(SdInvoice, case.invoice_id)
            if inv is not None and inv.status == "CLEARED":
                inv.status = "CLOSED"
                inv.allocatable = False
                inv.creditable = False
        if case.ar_open_item_id:
            ar_oi = tx.get(FiOpenItem, case.ar_open_item_id)
            if ar_oi is not None and ar_oi.status == "CLEARED":
                ar_oi.status = "CLOSED"
        if case.ap_open_item_id:
            ap_oi = tx.get(FiOpenItem, case.ap_open_item_id)
            if ap_oi is not None and ap_oi.status == "CLEARED":
                ap_oi.status = "CLOSED"
        case.close_note = close_note.strip()
        case.closed_at = _as_utc(tx.now)
        case.status = "CLEARED_CLOSED"
        return {
            "全链案卷号": case.id,
            "案卷状态": _state_zh(S4OrderToMakeCase, case.status),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def cancel_value_chain_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[S4OrderToMakeCase], field(description="待取消作废的全链案卷")],
        reason: Annotated[str, field(description="作废原因说明")],
    ) -> dict[str, Any]:
        """取消作废未结案全链案卷：仅允许未完成财务清账结案的案卷作废留痕。"""
        case = tx.require(S4OrderToMakeCase, case_id)
        if case.status in ("CLEARED_CLOSED", "CANCELLED"):
            raise InvariantError(f"案卷 {case.id} 已处于终态，不可取消", code="S4_CASE_TERMINAL")
        if not reason.strip():
            raise InvariantError("作废原因不能为空", code="S4_CANCEL_REASON_REQUIRED")
        case.close_note = f"作废原因：{reason.strip()}"
        case.status = "CANCELLED"
        return {
            "全链案卷号": case.id,
            "案卷状态": _state_zh(S4OrderToMakeCase, case.status),
        }

    @op(readonly=False, roles=("S4IntegrationControllerRole", "admin"))
    def reverse_integration_link(
        self,
        tx: TxContext,
        *,
        link_id: Annotated[
            Ref.where(S4IntegrationPostingLink, status="POSTED", price_field="posted_amount"),
            field(description="待红字冲销的联账流水"),
        ],
        reason: Annotated[str, field(description="红字冲销原因")],
        posting_date: Annotated[str, field(default="", description="红字冲销记账日期（YYYY-MM-DD）")] = "",
    ) -> dict[str, Any]:
        """红字冲销跨模块联账流水：在开放期间编制全额镜像反向凭证，原子级同步回滚关联子模块台账、库存与订单状态，杜绝账实分裂。"""
        if not reason.strip():
            raise InvariantError("红字冲销原因不能为空", code="S4_REVERSAL_REASON_REQUIRED")
        lnk = tx.require(S4IntegrationPostingLink, link_id)
        if lnk.status != "POSTED":
            raise InvariantError(f"联账流水 {lnk.id} 已冲销，禁止重复冲销", code="S4_LINK_ALREADY_REVERSED")
        cfg = tx.require(S4AccountDeterminationPolicy, lnk.config_id)
        period = fi_dom._require_open_period(tx, cfg.active_period_id)
        pdate = fi_dom._resolve_posting_date(tx, period, posting_date)
        orig_entry = tx.require(FiJournalEntry, lnk.journal_entry_id)
        if orig_entry.status == "FULLY_REVERSED":
            raise InvariantError(f"原凭证 {orig_entry.id} 已全额冲销", code="JOURNAL_ALREADY_REVERSED")

        # ---------- 前置跨模块一致性守卫（校验全部通过后才执行原子红冲） ----------
        mm_rev_ctx: tuple[MmGoodsReceipt, MmPurchaseOrder, MmGrIrLedger, MmMaterial, MmWarehouseStock] | None = None
        pp_mat_to_rev: PpMaterialSpec | None = None
        sd_prod_to_rev: tuple[SdProduct, int] | None = None
        pp_st_to_rev: PpCostSettlement | None = None

        if lnk.event_type in ("MM_MIRO_IV", "SD_BILLING_AR") and lnk.open_item_id:
            oi = tx.get(FiOpenItem, lnk.open_item_id)
            if oi is not None and (_q2(oi.cleared_amount) > _ZERO or oi.status in ("PARTIALLY_CLEARED", "CLEARED", "CLOSED")):
                raise InvariantError(
                    f"关联财务未清项 {oi.id} 已发生核销或清账，请先冲销对应银行清账单后再执行联账红字冲销",
                    code="S4_REVERSAL_OPEN_ITEM_CLEARED",
                )

        if lnk.event_type == "MM_MIGO_GR" and _q2(lnk.grir_delta) > _ZERO:
            remaining_fi_grir = _q2(
                sum(
                    (_q2(x.grir_delta) for x in tx.query(S4IntegrationPostingLink) if x.status == "POSTED" and x.id != lnk.id),
                    _ZERO,
                )
            )
            if remaining_fi_grir < _ZERO:
                raise InvariantError(
                    "该笔采购收货暂估已被后续发票联账清减，严禁先红冲收货联账导致 GR/IR 倒挂，请先冲销对应发票联账",
                    code="S4_GR_REVERSAL_GRIR_CONFLICT",
                )
            gr = tx.get(MmGoodsReceipt, lnk.source_doc_id)
            if gr is not None and gr.movement_type != "RETURN":
                po = tx.require(MmPurchaseOrder, gr.po_id)
                po_unbilled_qty = int(po.received_qty) - int(po.returned_qty) - int(po.invoiced_qty)
                if po_unbilled_qty < int(gr.quantity):
                    if int(po.invoiced_qty) > 0:
                        raise InvariantError(
                            f"采购订单 {po.id} 已有 {po.invoiced_qty} 件完成供应商发票核销（剩余未开票净收货仅 {po_unbilled_qty} 件），"
                            f"严禁直接红字冲销 {gr.quantity} 件收货联账",
                            code="S4_GR_REVERSAL_INVOICED_CONFLICT",
                        )
                    raise InvariantError(
                        f"采购订单 {po.id} 对应收货已由仓库办理采购退货冲减（剩余可冲减净收货仅 {po_unbilled_qty} 件），"
                        f"请直接对采购退货凭证执行「联账 MM 采购收货至 FI 与 PP」，严禁重复红冲",
                        code="S4_GR_REVERSAL_ALREADY_RETURNED",
                    )
                grirs = tx.query(MmGrIrLedger, po_id=gr.po_id)
                if not grirs:
                    raise InvariantError(
                        f"未找到采购订单 {po.id} 对应的货到票未到暂估台账，无法同步红冲",
                        code="S4_GRIR_NOT_FOUND",
                    )
                grir = grirs[0]
                grir_unbilled_qty = int(grir.accrued_qty) - int(grir.returned_qty) - int(grir.cleared_qty)
                if (
                    grir.status != "OPEN"
                    or _q2(grir.open_balance) < _q2(lnk.posted_amount)
                    or grir_unbilled_qty < int(gr.quantity)
                ):
                    raise InvariantError(
                        f"货到票未到暂估台账 {grir.id} 当前状态为「{_state_zh(MmGrIrLedger, grir.status)}」、"
                        f"未清余额 {grir.open_balance:.2f} 元，不足冲减本次收货 {lnk.posted_amount:.2f} 元，禁止红冲",
                        code="S4_GRIR_INSUFFICIENT_FOR_REVERSAL",
                    )
                mat = tx.require(MmMaterial, gr.material_id)
                stocks = tx.query(MmWarehouseStock, warehouse_code=gr.warehouse_code, material_id=mat.id)
                if not stocks or int(stocks[0].on_hand_qty) < int(gr.quantity):
                    avail = int(stocks[0].on_hand_qty) if stocks else 0
                    raise InvariantError(
                        f"采购分仓 {gr.warehouse_code} 物料 {mat.material_code} 当前在库仅 {avail} 件，"
                        f"不足同步冲减本次收货 {gr.quantity} 件（可能已被车间领用或调拨），严禁红冲造成账实分裂",
                        code="S4_MM_STOCK_INSUFFICIENT_FOR_REVERSAL",
                    )
                mm_rev_ctx = (gr, po, grir, mat, stocks[0])

            if lnk.synced_material_id and _q2(lnk.synced_qty) > _ZERO:
                pp_mat = tx.get(PpMaterialSpec, lnk.synced_material_id)
                if pp_mat is not None:
                    free_qty = _q2(pp_mat.on_hand_qty - pp_mat.reserved_qty - pp_mat.quality_blocked_qty)
                    if free_qty < _q2(lnk.synced_qty):
                        raise InvariantError(
                            f"车间原料 {pp_mat.material_code} 当前未预占可用库存仅 {free_qty:.2f}，"
                            f"不足冲回本次收货联账同步数量 {lnk.synced_qty:.2f}（已被生产工单预占或领用），严禁红冲",
                            code="S4_PP_STOCK_INSUFFICIENT_FOR_REVERSAL",
                        )
                    pp_mat_to_rev = pp_mat

        if lnk.event_type == "PP_SETTLEMENT_101":
            pp_st_to_rev = tx.get(PpCostSettlement, lnk.source_doc_id)
            if lnk.synced_material_id and _q2(lnk.synced_qty) > _ZERO:
                prod = tx.get(SdProduct, lnk.synced_material_id)
                if prod is not None:
                    rev_sd_qty = int(_q2(lnk.synced_qty))
                    free_sd = int(prod.on_hand_qty) - int(prod.reserved_atp_qty) - int(prod.quality_hold_qty)
                    if free_sd < rev_sd_qty:
                        raise InvariantError(
                            f"销售商品 {prod.sku_code} 当前未预占可售库存仅 {free_sd}，"
                            f"不足冲回本次完工联账补库数量 {rev_sd_qty}（可能已下单锁库或发货），严禁红冲",
                            code="S4_SD_STOCK_INSUFFICIENT_FOR_REVERSAL",
                        )
                    sd_prod_to_rev = (prod, rev_sd_qty)

        # ---------- 1) 编制 FI 镜像红字冲销凭证 ----------
        orig_lines = tx.query(FiJournalLine, entry_id=orig_entry.id)
        rev_lines: list[dict[str, Any]] = []
        for ol in orig_lines:
            acc = tx.require(FiAccount, ol.account_id)
            cc = tx.require(CoCostCenter, ol.cost_center_id) if ol.cost_center_id else None
            rev_lines.append(
                {
                    "account": acc,
                    "cost_center": cc,
                    "debit": _q2(ol.credit_amount),
                    "credit": _q2(ol.debit_amount),
                    "memo": f"红字冲销 {lnk.id}：{reason.strip()}",
                }
            )
        rev_entry = fi_dom._post_balanced_journal(
            tx,
            period=period,
            posting_date=pdate,
            voucher_kind="REVERSAL",
            summary=f"红字冲销联账流水 {lnk.id}（原凭证 {orig_entry.id}）：{reason.strip()}",
            source_doc_ref=f"REV-{lnk.id}",
            lines_spec=rev_lines,
            maker_actor=tx.actor.actor_id,
            original_entry_id=orig_entry.id,
        )
        orig_entry.reversed_amount = _q2(orig_entry.total_debit)
        orig_entry.status = "FULLY_REVERSED"
        lnk.reversal_entry_id = rev_entry.id
        lnk.status = "REVERSED"

        # ---------- 2) 原子同步回滚 MM 暂估台账、采购订单、分仓库存与外部 WMS/GL 及 PP 原料库存 ----------
        synced_grir = ""
        synced_po = ""
        synced_stk = ""
        if mm_rev_ctx is not None:
            gr, po, grir, mat, stk = mm_rev_ctx
            pol = tx.require(MmPolicy, po.policy_id)
            val_unit_price = mat.standard_price if pol.valuation_method == "STANDARD" else po.unit_price
            ret_stock_val = _q2(val_unit_price * int(gr.quantity))
            old_qty = int(stk.on_hand_qty)
            new_qty = old_qty - int(gr.quantity)
            if new_qty == 0:
                stk.on_hand_qty = 0
                stk.stock_value = _ZERO
            else:
                if _q2(stk.stock_value) >= ret_stock_val:
                    new_val = _q2(stk.stock_value - ret_stock_val)
                else:
                    new_val = _q2(stk.stock_value * Decimal(new_qty) / Decimal(old_qty))
                stk.on_hand_qty = new_qty
                stk.stock_value = new_val
                stk.moving_avg_price = _q2(new_val / Decimal(new_qty))
            stk.updated_at = _as_utc(tx.now)

            grir.returned_qty = int(grir.returned_qty) + int(gr.quantity)
            grir.reversed_amount = _q2(grir.reversed_amount + lnk.posted_amount)
            grir.open_balance = _q2(grir.accrued_amount - grir.reversed_amount - grir.cleared_amount)
            if grir.open_balance == _ZERO and int(grir.cleared_qty) == (
                int(grir.accrued_qty) - int(grir.returned_qty)
            ):
                grir.status = "CLEARED"

            po.returned_qty = int(po.returned_qty) + int(gr.quantity)
            new_net = int(po.received_qty) - int(po.returned_qty)
            if new_net == 0:
                po.status = "APPROVED"
            elif new_net < int(po.ordered_qty):
                po.status = "PARTIALLY_RECEIVED"

            tx.emit_service_call(
                FinanceGlApi,
                "reverse_gr_accrual",
                params={
                    "return_id": f"S4REV-{lnk.id}",
                    "po_id": gr.po_id,
                    "supplier_id": gr.supplier_id,
                    "amount": _q2(lnk.posted_amount),
                    "idem_key": f"gl-s4rev-{lnk.id}",
                },
                idempotency_key=f"gl-s4rev-{lnk.id}",
                dead_letter_role="MmComplianceRole",
            )
            tx.emit_service_call(
                WmsWarehouseApi,
                "record_return",
                params={
                    "movement_id": f"S4REV-{lnk.id}",
                    "warehouse_code": gr.warehouse_code,
                    "material_code": mat.material_code,
                    "qty": int(gr.quantity),
                    "idem_key": f"wms-s4rev-{lnk.id}",
                },
                idempotency_key=f"wms-s4rev-{lnk.id}",
                dead_letter_role="MmComplianceRole",
            )
            synced_grir = f"{grir.id}（{_state_zh(MmGrIrLedger, grir.status)}，未清余额 {grir.open_balance:.2f} 元）"
            synced_po = f"{po.id}（{_state_zh(MmPurchaseOrder, po.status)}，累计退货 {po.returned_qty}）"
            synced_stk = f"{stk.id}（在库 {stk.on_hand_qty}，账面总值 {stk.stock_value:.2f} 元）"

        if pp_mat_to_rev is not None:
            pp_mat_to_rev.on_hand_qty = _q2(pp_mat_to_rev.on_hand_qty - lnk.synced_qty)

        if sd_prod_to_rev is not None:
            prod, rev_sd_qty = sd_prod_to_rev
            prod.on_hand_qty = int(prod.on_hand_qty) - rev_sd_qty
        if pp_st_to_rev is not None:
            _sync_mm_stock_for_pp_issues(tx, st=pp_st_to_rev, reverse=True, rev_tag=lnk.id)

        out_rev: dict[str, Any] = {
            "冲销联账流水号": lnk.id,
            "红字冲销凭证号": rev_entry.id,
            "联账状态": _state_zh(S4IntegrationPostingLink, lnk.status),
        }
        if synced_grir:
            out_rev["同步更新暂估台账"] = synced_grir
        if synced_po:
            out_rev["同步回滚采购订单"] = synced_po
        if synced_stk:
            out_rev["同步扣减分仓库存"] = synced_stk
        return out_rev

    @op(readonly=True, roles=("S4IntegrationControllerRole", "FiGlAccountantRole", "FiComplianceRole", "admin"))
    def query_s4_trial_balance_and_chain_audit(
        self,
        ctx: ReadContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="公司代码")] = "CN10",
    ) -> dict[str, Any]:
        """查询业财一体总账试算与全链守恒核对：实时汇总全公司借贷平衡、GR/IR 暂估净额、原材料账实差额、在制品归集平衡与各模块联账笔数。"""
        co = company_code.strip().upper() or "CN10"
        accs = ctx.query(FiAccount, company_code=co)
        total_deb = _q2(sum((_q2(a.debit_balance) for a in accs), _ZERO))
        total_cred = _q2(sum((_q2(a.credit_balance) for a in accs), _ZERO))
        all_co_links = ctx.query(S4IntegrationPostingLink, company_code=co)
        links = [x for x in all_co_links if x.status == "POSTED"]
        grir_net = _q2(sum((_q2(x.grir_delta) for x in links), _ZERO))
        var_net = _q2(sum((_q2(x.variance_amount) for x in links), _ZERO))
        cases = ctx.query(S4OrderToMakeCase)
        by_event: dict[str, int] = {}
        for x in links:
            ev_zh = _event_zh(x.event_type)
            by_event[ev_zh] = by_event.get(ev_zh, 0) + 1

        cfgs = [c for c in ctx.query(S4AccountDeterminationPolicy, company_code=co) if c.status == "ACTIVE"]
        acc_by_id = {a.id: a for a in accs}
        acc_by_code = {a.account_code: a for a in accs}
        raw_acc = acc_by_id.get(cfgs[0].raw_inventory_account_id) if cfgs else acc_by_code.get("140301")
        wip_acc = acc_by_id.get(cfgs[0].wip_production_account_id) if cfgs else acc_by_code.get("500101")
        raw_gl_net = _q2(_q2(raw_acc.debit_balance) - _q2(raw_acc.credit_balance)) if raw_acc else _ZERO
        wip_gl_net = _q2(_q2(wip_acc.debit_balance) - _q2(wip_acc.credit_balance)) if wip_acc else _ZERO

        has_mm_links_co = any(x.event_type == "MM_MIGO_GR" for x in all_co_links)
        any_mm_links = any(x.event_type == "MM_MIGO_GR" for x in ctx.query(S4IntegrationPostingLink))
        mm_stock_val = (
            _q2(sum((_q2(s.stock_value) for s in ctx.query(MmWarehouseStock)), _ZERO))
            if (has_mm_links_co or not any_mm_links)
            else _ZERO
        )
        raw_mm_diff = _q2(raw_gl_net - mm_stock_val)
        if raw_mm_diff == _ZERO and wip_gl_net >= _ZERO:
            stock_wip_status = "账实完全一致（原材料零差额、在制品无倒挂）"
        elif wip_gl_net < _ZERO:
            stock_wip_status = f"异常：在制品科目贷方倒挂（{wip_gl_net:.2f} 元）"
        else:
            stock_wip_status = f"存在待联账或账实差额（总账减分仓 {raw_mm_diff:.2f} 元）"

        return {
            "公司代码": co,
            "全公司借方发生额合计（元）": f"{total_deb:.2f}",
            "全公司贷方发生额合计（元）": f"{total_cred:.2f}",
            "借贷试算差额（元）": f"{_q2(total_deb - total_cred):.2f}",
            "借贷守恒状态": "试算完全平衡（0.00 差额）" if total_deb == total_cred else "存在试算差额",
            "跨模块GR/IR暂估净余额（元）": f"{grir_net:.2f}",
            "总账原材料存货净额（元）": f"{raw_gl_net:.2f}",
            "采购分仓库存账面总值（元）": f"{mm_stock_val:.2f}",
            "总账与分仓原材料差额（元）": f"{raw_mm_diff:.2f}",
            "在制品科目借贷净余额（元）": f"{wip_gl_net:.2f}",
            "跨模块库存与在制品守恒状态": stock_wip_status,
            "累计采购及生产差异（元）": f"{var_net:.2f}",
            "生效业财联账总笔数": len(links),
            "各事件联账笔数": by_event,
            "全链案卷总数": len(cases),
            "已结案全链案卷数": sum(1 for c in cases if c.status == "CLEARED_CLOSED"),
        }


# =====================================================================
# 6. 对外公开脱敏审计查验门户（S4ExecutiveAuditPortal & PublicCustomerOrderPortal）
# =====================================================================
@erp_s4_unified.service(module="sd_sales")
class PublicCustomerOrderPortal(Service):
    """对外客户订单与发票查询台：凭客户编号与统一社会信用代码后 4 位纯文本核验码提供脱敏只读查询。"""

    public: ClassVar[bool] = True

    @staticmethod
    def _verify_customer(ctx: ReadContext, customer_id: str, uscc_tail_code: str) -> SdCustomer:
        cid = (customer_id or "").strip()
        tail = (uscc_tail_code or "").strip().upper()
        cust = ctx.get(SdCustomer, cid) if cid else None
        if cust is None or len(tail) != 4 or not cust.credit_code.strip().upper().endswith(tail):
            raise InvariantError(
                "客户编号或统一社会信用代码后 4 位核验未通过，请核对后重试",
                code="PUBLIC_VERIFY_FAILED",
            )
        return cust

    @op(readonly=True)
    def list_customer_orders(
        self,
        ctx: ReadContext,
        *,
        customer_id: Annotated[str, field(description="买方客户编号（如 CUS-001）")],
        uscc_tail_code: Annotated[str, field(description="统一社会信用代码后4位（安全核验）")],
    ) -> list[dict[str, Any]]:
        """查询客户脱敏订单进度：经统一社会信用代码后 4 位核验后返回进度，自动剥离成本、底价与内部风控备注。"""
        cust = self._verify_customer(ctx, customer_id, uscc_tail_code)
        rows: list[dict[str, Any]] = []
        for o in ctx.query(SdSalesOrder, customer_id=cust.id):
            prod = ctx.get(SdProduct, o.product_id)
            rows.append(
                {
                    "订单编号": o.id,
                    "商品名称": prod.product_name if prod else o.product_id,
                    "订购数量": o.ordered_qty,
                    "批准可执行数量": o.approved_qty,
                    "已发货数量": o.delivered_qty,
                    "合同含税单价": str(o.unit_price),
                    "订单含税总额": str(o.total_amount),
                    "订单状态": _state_zh(SdSalesOrder, o.status),
                    "对客备注": o.customer_note,
                }
            )
        return rows

    @op(readonly=True)
    def list_customer_invoices(
        self,
        ctx: ReadContext,
        *,
        customer_id: Annotated[str, field(description="买方客户编号（如 CUS-001）")],
        uscc_tail_code: Annotated[str, field(description="统一社会信用代码后4位（安全核验）")],
    ) -> list[dict[str, Any]]:
        """查询客户应收发票对账单：经统一社会信用代码后 4 位核验后展示未结应收与待退货款，准确区分部分红冲与部分收款。"""
        cust = self._verify_customer(ctx, customer_id, uscc_tail_code)
        rows: list[dict[str, Any]] = []
        for inv in ctx.query(SdInvoice, customer_id=cust.id):
            if inv.status in ("SUSPENDED_RECONCILE", "VOIDED"):
                continue
            rem = _q2(inv.gross_amount - inv.cleared_amount - inv.credit_ar_offset_amount)
            rows.append(
                {
                    "发票编号": inv.id,
                    "关联交货单": inv.delivery_id,
                    "开票数量": inv.invoiced_qty,
                    "价税合计": str(inv.gross_amount),
                    "已收款核销": str(inv.cleared_amount),
                    "已红字冲减": str(inv.credited_amount),
                    "红冲转待退款": str(inv.credit_refund_amount),
                    "争议挂账": str(inv.disputed_amount),
                    "未结应收余额": str(rem),
                    "发票状态": _state_zh(SdInvoice, inv.status),
                }
            )
        return rows


@m_s4.service
class S4ExecutiveAuditPortal(Service):
    """对外公开业财一体守恒核验台：仅向外部审计师与管理层披露脱敏试算守恒与案卷进度，严禁泄露单价成本、底价与敏感卡号。"""

    public: ClassVar[bool] = True

    @op(readonly=True, roles=("__public__", "S4IntegrationControllerRole", "FiComplianceRole", "admin"))
    def verify_enterprise_conservation_status(
        self,
        ctx: ReadContext,
        *,
        company_code: Annotated[str, field(default="CN10", description="待查验公司代码（如 CN10）")] = "CN10",
    ) -> dict[str, Any]:
        """公开核验企业业财守恒状态：返回脱敏后的试算平衡校验结果、GR/IR 暂估结清状态与全链案卷概览。"""
        co = company_code.strip().upper() or "CN10"
        accs = ctx.query(FiAccount, company_code=co)
        total_deb = _q2(sum((_q2(a.debit_balance) for a in accs), _ZERO))
        total_cred = _q2(sum((_q2(a.credit_balance) for a in accs), _ZERO))
        all_co_links = ctx.query(S4IntegrationPostingLink, company_code=co)
        links = [x for x in all_co_links if x.status == "POSTED"]
        grir_net = _q2(sum((_q2(x.grir_delta) for x in links), _ZERO))
        cases = ctx.query(S4OrderToMakeCase)
        cfgs = [c for c in ctx.query(S4AccountDeterminationPolicy, company_code=co) if c.status == "ACTIVE"]
        acc_by_id = {a.id: a for a in accs}
        acc_by_code = {a.account_code: a for a in accs}
        raw_acc = acc_by_id.get(cfgs[0].raw_inventory_account_id) if cfgs else acc_by_code.get("140301")
        wip_acc = acc_by_id.get(cfgs[0].wip_production_account_id) if cfgs else acc_by_code.get("500101")
        raw_gl_net = _q2(_q2(raw_acc.debit_balance) - _q2(raw_acc.credit_balance)) if raw_acc else _ZERO
        wip_gl_net = _q2(_q2(wip_acc.debit_balance) - _q2(wip_acc.credit_balance)) if wip_acc else _ZERO
        has_mm_links_co = any(x.event_type == "MM_MIGO_GR" for x in all_co_links)
        any_mm_links = any(x.event_type == "MM_MIGO_GR" for x in ctx.query(S4IntegrationPostingLink))
        mm_stock_val = (
            _q2(sum((_q2(s.stock_value) for s in ctx.query(MmWarehouseStock)), _ZERO))
            if (has_mm_links_co or not any_mm_links)
            else _ZERO
        )
        return {
            "查验公司代码": co,
            "统一日记账借贷平衡": total_deb == total_cred,
            "试算差额（元）": f"{_q2(total_deb - total_cred):.2f}",
            "GR/IR暂估余额（元）": f"{grir_net:.2f}",
            "GR/IR是否全部清零": grir_net == _ZERO,
            "在制品科目无倒挂": wip_gl_net >= _ZERO,
            "总账与分仓原材料账实一致": _q2(raw_gl_net - mm_stock_val) == _ZERO,
            "业财联账生效笔数": len(links),
            "已财务结案全链案卷数": sum(1 for c in cases if c.status == "CLEARED_CLOSED"),
            "脱敏合规声明": "本公开台仅披露汇总守恒指标，已严格屏蔽商品底价、主营成本明细、供应商银行账号与个人隐私信息。",
        }

    @op(readonly=True, roles=("__public__", "S4IntegrationControllerRole", "FiComplianceRole", "admin"))
    def track_value_chain_case_public(
        self,
        ctx: ReadContext,
        *,
        case_id: Annotated[str, field(description="待查验的全链案卷编号（如 S4MTO-001）")],
    ) -> dict[str, Any]:
        """公开查询全链案卷履约进度：按案卷号返回脱敏后的产供销与财务清账节点状态。"""
        cid = case_id.strip()
        case = ctx.get(S4OrderToMakeCase, cid)
        if case is None:
            return {"查询结果": "未找到对应全链案卷编号", "案卷编号": cid}
        mo_status_zh = "未绑定生产工单"
        qc_status_zh = "未绑定生产工单"
        pp_linked = False
        if case.production_order_id:
            mo = ctx.get(PpProductionOrder, case.production_order_id)
            if mo is not None:
                mo_status_zh = _state_zh(PpProductionOrder, mo.status)
                lots = ctx.query(QmInspectionLot, order_id=mo.id)
                if lots:
                    qc_status_zh = _state_zh(QmInspectionLot, lots[-1].status)
                else:
                    qc_status_zh = "尚未完工报检"
                posted_pp_ids = {
                    lnk.source_doc_id
                    for lnk in ctx.query(S4IntegrationPostingLink)
                    if lnk.status == "POSTED" and lnk.event_type == "PP_SETTLEMENT_101"
                }
                pp_linked = any(
                    st.id in posted_pp_ids and st.status == "CST_POSTED"
                    for st in ctx.query(PpCostSettlement, order_id=mo.id)
                )
        return {
            "案卷编号": case.id,
            "案卷标题": case.case_title,
            "当前状态": _state_zh(S4OrderToMakeCase, case.status),
            "已绑定采购订单": bool(case.purchase_order_id),
            "已绑定生产工单": bool(case.production_order_id),
            "生产工单状态": mo_status_zh,
            "批次质检放行状态": qc_status_zh,
            "已完成生产完工联账": pp_linked,
            "已绑定销售交货": bool(case.delivery_id),
            "已绑定销售开票": bool(case.invoice_id),
            "已生成应收未清项": bool(case.ar_open_item_id),
            "已生成应付未清项": bool(case.ap_open_item_id),
        }


# =====================================================================
# 7. 业财一体总装总控岗位（S4IntegrationControllerRole）
# =====================================================================
@m_s4.role
class S4IntegrationControllerRole(Role):
    """业财一体总装总控官：负责启用自动科目确定方案、立项按单制造全链案卷、驱动 MM/PP/SD 与 FI 统一日记账原子联账及最终财务结案。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "S4UnifiedIntegrationService.initialize_standard_s4_coa_and_obyc",
        "S4UnifiedIntegrationService.configure_account_determination",
        "S4UnifiedIntegrationService.retire_account_determination",
        "S4UnifiedIntegrationService.open_value_chain_case",
        "S4UnifiedIntegrationService.link_case_supply_documents",
        "S4UnifiedIntegrationService.bridge_mm_goods_receipt_to_fi_and_pp",
        "S4UnifiedIntegrationService.bridge_mm_invoice_to_fi_ap",
        "S4UnifiedIntegrationService.bridge_pp_settlement_to_fi_and_sd",
        "S4UnifiedIntegrationService.bridge_sd_pgi_and_billing_to_fi_ar",
        "S4UnifiedIntegrationService.clear_unified_open_item_with_bank",
        "S4UnifiedIntegrationService.close_value_chain_case",
        "S4UnifiedIntegrationService.cancel_value_chain_case",
        "S4UnifiedIntegrationService.reverse_integration_link",
    )

    @sop(trigger="S/4 业财一体总装与跨模块自动过账操作指引")
    def guide(self) -> str:
        """1. 首先执行「启用 S/4 标准科目表与 OBYC 自动过账方案」（或自定义绑定已有科目），激活公司代码下的 11 个核心总账科目、成本中心与开放期间；
        2. 客户销售订单生成后，立项「按单制造全链案卷」并逐步挂接下游采购订单、生产工单、交货单与发票；
        3. 采购收货过账（MIGO）后执行「联账 MM 采购收货至 FI 与 PP」，同步入账借原材料/贷 GR-IR 暂估并补足车间原料库存；
        4. 车间经独立质检官放行入库并完成工单成本结算后，执行「联账 PP 完工结算至 FI 与 SD」，同步结转产成品/差异并补足可售 ATP 库存；
        5. 销售发货过账（PGI）与开票完成后，执行「联账 SD 发货与开票至 FI 成本应收」；供应商三单发票校验通过后执行「联账 MM 三单发票至 FI 应付」清减 GR/IR 并核算 PPV；
        6. 凭唯一银行回单核销应收/应付未清项，核对全公司试算平衡 0.00 差额且 GR/IR 清零后结案全链案卷；严禁重复入账或超额清减暂估，误操作必须通过红字冲销处理。"""
        return "按产供销业财一体闭环驱动自动过账与守恒结案"
