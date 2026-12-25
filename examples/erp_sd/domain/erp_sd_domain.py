"""企业销售分销、信用控制与发货开票（ERP SD）纯业务领域模型（Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
覆盖单一中国境内法人 B2B/G2B 订单到收款（O2C）全生命周期：
1. 销售内控政策与法定红线锁定（SoD 职责分离、严禁超发货开票、折扣分级与账期冻结参数）；
2. 客户主数据准入与信用额度受控核定、商品定价底线与库存可用量池；
3. 销售订单实时信用检查与可用量预占、超限/破价强制冻结并派发外部审批终端待办；
4. 交货单生成、仓库实拣确认（短拣单向收敛与差异释放）、原子发货过账结转脱敏成本；
5. 严守开票数量不超实发量、税控超时悬挂对账防重、跨年发出商品核算与退货质检分流红字贷项（含已收款退货转应付退款打款闭环）；
6. 银企直连回单唯一键、T+N 清算终局确认、关联方代付授权校验、争议挂账与退汇红字冲销；
7. 面向外部客户的二次核验脱敏公开订单与发票查询台（零成本/底价/内部意见泄露）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    ReadContext,
    Ref,
    Role,
    Service,
    ServiceInterface,
    TxContext,
    Value,
    WorkItem,
    field,
    op,
    skill,
    sop,
)

DEFAULT_SALES_ORG = "华东制造销售本部"
_ZERO = Decimal("0.00")
_HUNDRED = Decimal("100.00")
_TWO_DP = Decimal("0.01")
_SENSITIVE_LEAK_TOKENS: tuple[str, ...] = ("底价", "最低售价", "单位成本", "成本价", "毛利率", "内部成本")

_APPROVER_CHOICE_LABELS: dict[str, str] = {
    "organ:credit_li": "李涛（信控审批）",
    "organ:director_wang": "王建国（销售总监）",
}
_AUDITOR_CHOICE_LABELS: dict[str, str] = {
    "organ:auditor_sun": "孙明远（内控稽核）",
    "organ:auditor_qiu": "邱敏（内控稽核）",
}
_ACTOR_DISPLAY_MAP: dict[str, str] = {
    "human:steward_lin": "林晓梅",
    "human:sales_zhang": "张敏",
    "human:fulfill_zhao": "赵鑫",
    "human:billing_he": "何慧",
    "human:cash_chen": "陈立",
    "human:compliance_zhou": "周岚",
    **_APPROVER_CHOICE_LABELS,
    **_AUDITOR_CHOICE_LABELS,
}
_DECISION_ZH: dict[str, str] = {
    "PENDING": "待审批裁定",
    "APPROVED": "全额批准放行",
    "PARTIAL_APPROVED": "部分批准放行",
    "REJECTED": "已驳回退回",
}


def _q2(val: Decimal | str | int | float) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _contains_sensitive_leak(text: str) -> bool:
    s = (text or "").strip()
    return any(tok in s for tok in _SENSITIVE_LEAK_TOKENS)


def _actor_zh(actor_id: str) -> str:
    aid = (actor_id or "").strip()
    if not aid:
        return ""
    return _ACTOR_DISPLAY_MAP.get(aid, aid)


def _state_zh(entity_cls: type[Entity], status: str) -> str:
    return str(getattr(entity_cls, "__state_labels__", {}).get(status, status))


def _pack_pricing_secret(sku_code: str, floor_price: Decimal, unit_cost: Decimal) -> str:
    return f"PRICE_SECRET::{sku_code}::FLOOR={_q2(floor_price):.2f}::COST={_q2(unit_cost):.2f}"


def _unpack_pricing_secret(envelope: str | None) -> tuple[Decimal, Decimal]:
    if not envelope or not envelope.startswith("PRICE_SECRET::"):
        raise InvariantError("商品底价与成本密封参数缺失或损坏", code="PRICING_SECRET_CORRUPT")
    parts = envelope.split("::")
    if len(parts) != 4 or not parts[2].startswith("FLOOR=") or not parts[3].startswith("COST="):
        raise InvariantError("商品底价与成本密封参数格式无效", code="PRICING_SECRET_CORRUPT")
    return _q2(Decimal(parts[2].removeprefix("FLOOR="))), _q2(Decimal(parts[3].removeprefix("COST=")))


def _pack_cogs_secret(scope_key: str, cogs_amount: Decimal) -> str:
    return f"COGS_SECRET::{scope_key}::AMT={_q2(cogs_amount):.2f}"


def _unpack_cogs_secret(envelope: str | None) -> Decimal:
    if not envelope:
        return _ZERO
    if not envelope.startswith("COGS_SECRET::"):
        raise InvariantError("主营业务成本密封参数缺失或损坏", code="COGS_SECRET_CORRUPT")
    parts = envelope.split("::")
    if len(parts) != 3 or not parts[2].startswith("AMT="):
        raise InvariantError("主营业务成本密封参数格式无效", code="COGS_SECRET_CORRUPT")
    return _q2(Decimal(parts[2].removeprefix("AMT=")))


def _parse_alloc_breakdown(raw: str) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for seg in (raw or "").split(";"):
        part = seg.strip()
        if not part or "=" not in part:
            continue
        inv_id, amt_str = part.split("=", 1)
        inv_key = inv_id.strip()
        if inv_key:
            result[inv_key] = _q2(Decimal(amt_str.strip()))
    return result


def _dump_alloc_breakdown(data: dict[str, Decimal]) -> str:
    return ";".join(f"{k}={_q2(v):.2f}" for k, v in sorted(data.items()) if _q2(v) > _ZERO)


def _format_order_title(product_name: str, qty: int, unit_name: str, status: str) -> str:
    prefix_map = {
        "FROZEN": "[待审]",
        "RELEASED": "[待发]",
        "PARTIAL_DELIVERED": "[部分发]",
        "DELIVERED": "[已发完]",
        "CANCELLED": "[已撤销]",
    }
    pfx = prefix_map.get(status, "")
    short_prod = (product_name or "").strip()[:10]
    return f"{pfx}{short_prod}×{qty}{unit_name}"


erp_sd = Ontology(
    "erp_sd",
    description="企业销售分销、信用控制与发货开票（ERP SD）",
)


# =====================================================================
# 1. 外部确定性系统接口（由系统接线层绑定，领域层保持纯声明）
# =====================================================================
class WmsFulfillmentApi(ServiceInterface):
    """WMS 仓储执行服务接口：接收拣配指令、过账实发出库扣库与退货回库隔离。"""

    @op(readonly=False, description="下发仓库拣配指令")
    def dispatch_pick(
        self,
        delivery_id: Annotated[str, field(description="交货单编号")],
        order_id: Annotated[str, field(description="销售订单编号")],
        sku_code: Annotated[str, field(description="商品编码")],
        planned_qty: Annotated[int, field(description="计划拣配数量")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账发货出库扣减库存")
    def post_goods_issue(
        self,
        pgi_id: Annotated[str, field(description="发货过账凭证号")],
        delivery_id: Annotated[str, field(description="交货单编号")],
        sku_code: Annotated[str, field(description="商品编码")],
        issued_qty: Annotated[int, field(description="实发过账数量")],
        cogs_amount: Annotated[Decimal, field(description="主营业务成本（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记退货合格品回库与不合格品隔离")
    def restock_return(
        self,
        return_id: Annotated[str, field(description="退货授权单编号")],
        delivery_id: Annotated[str, field(description="原交货单编号")],
        sku_code: Annotated[str, field(description="商品编码")],
        qualified_qty: Annotated[int, field(description="合格回库数量")],
        scrap_qty: Annotated[int, field(description="不合格隔离数量")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...


class TaxInvoiceApi(ServiceInterface):
    """税务电子发票平台接口：开具蓝字增值税电子发票与红字信息表贷项发票。"""

    @op(readonly=False, description="开具蓝字增值税电子发票")
    def issue_blue_invoice(
        self,
        invoice_id: Annotated[str, field(description="发票内部单号")],
        delivery_id: Annotated[str, field(description="关联交货单编号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        qty: Annotated[int, field(description="开票数量")],
        net_amount: Annotated[Decimal, field(description="不含税金额（元）")],
        tax_amount: Annotated[Decimal, field(description="销项税额（元）")],
        gross_amount: Annotated[Decimal, field(description="价税合计（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="开具红字信息表与红字贷项发票")
    def issue_red_credit_memo(
        self,
        credit_memo_id: Annotated[str, field(description="红字贷项凭证号")],
        invoice_id: Annotated[str, field(description="原蓝字发票号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        qty: Annotated[int, field(description="红冲数量")],
        amount: Annotated[Decimal, field(description="红冲价税合计（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...


class GeneralLedgerApi(ServiceInterface):
    """总账与成本过账服务接口：按发货、开票、收款核销、红冲与退货退款制度时点登记复式凭证。"""

    @op(readonly=False, description="过账发货成本与发出商品")
    def post_cogs_unbilled(
        self,
        pgi_id: Annotated[str, field(description="发货过账凭证号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        cogs_amount: Annotated[Decimal, field(description="结转主营业务成本（元）")],
        unbilled_revenue: Annotated[Decimal, field(description="发出商品未开票含税额（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账开票收入、销项税及应收账款")
    def post_revenue_receivable(
        self,
        invoice_id: Annotated[str, field(description="蓝字发票编号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        net_revenue: Annotated[Decimal, field(description="主营业务收入（元）")],
        output_tax: Annotated[Decimal, field(description="应交销项税额（元）")],
        gross_amount: Annotated[Decimal, field(description="应收账款金额（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账银行收款核销或退汇红字冲销")
    def post_cash_clearing(
        self,
        clearing_id: Annotated[str, field(description="核销或冲销流水号")],
        receipt_no: Annotated[str, field(description="银行唯一回单号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        amount: Annotated[Decimal, field(description="核销或冲销金额（元）")],
        is_reversal: Annotated[bool, field(description="是否为退汇红字冲销")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账红字贷项冲减应收、应付退款与成本")
    def post_credit_memo(
        self,
        credit_memo_id: Annotated[str, field(description="红字贷项凭证号")],
        invoice_id: Annotated[str, field(description="原蓝字发票编号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        amount: Annotated[Decimal, field(description="红字贷项总额（元）")],
        ar_offset_amount: Annotated[Decimal, field(description="冲减未结应收金额（元）")],
        refund_payable_amount: Annotated[Decimal, field(description="转入应付客户退款金额（元）")],
        cogs_reversal: Annotated[Decimal, field(description="回冲主营业务成本（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账已收款退货退款打款结清")
    def post_customer_refund(
        self,
        credit_memo_id: Annotated[str, field(description="红字贷项凭证号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        refund_voucher_no: Annotated[str, field(description="银行退款回单号")],
        refund_amount: Annotated[Decimal, field(description="退款打款金额（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="过账未开票退货冲减发出商品与成本")
    def post_pre_invoice_return(
        self,
        return_id: Annotated[str, field(description="退货单编号")],
        pgi_id: Annotated[str, field(description="原发货过账凭证号")],
        customer_id: Annotated[str, field(description="买方客户编号")],
        unbilled_reversal: Annotated[Decimal, field(description="冲减发出商品含税额（元）")],
        cogs_reversal: Annotated[Decimal, field(description="回冲主营业务成本（元）")],
        idem_key: Annotated[str, field(description="防重流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=True, description="查询客户主营业务成本结转与回冲汇总")
    def query_customer_cogs_summary(
        self,
        customer_id: Annotated[str, field(description="买方客户编号")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（收件箱与零信任对手方）
# =====================================================================
class CreditApprovalTerminal(AgentInterface):
    """信控与销售总监审批终端：接收超限或破价冻结订单待办并签署全额批准、部分批准或驳回。"""

    @skill()
    def review_frozen_order(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """审批冻结销售订单并提交不可篡改的签署回执。"""
        ...


class AuditTerminal(AgentInterface):
    """内控稽核与审计监督终端：接收职责分离拦截、退汇冻结、大额红冲与争议挂账预警工单。"""

    @skill()
    def review_control_alert(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """阅知并登记销售分销重大内控合规预警事项。"""
        ...


class CustomerNoticeTerminal(AgentInterface):
    """外部客户采购与财务通知终端：零信任对手方，仅接收脱敏订单确认、发货与开票通知。"""

    @skill()
    def notify_customer_event(self, customer_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部客户联系人发送脱敏业务通知。"""
        ...


erp_sd.use(WmsFulfillmentApi)
erp_sd.use(TaxInvoiceApi)
erp_sd.use(GeneralLedgerApi)
erp_sd.use(CreditApprovalTerminal, trust="organ")
erp_sd.use(AuditTerminal, trust="organ")
erp_sd.use(CustomerNoticeTerminal, trust="counterparty")


# =====================================================================
# 3. 结构化回执值对象（用于收件箱协作表单）
# =====================================================================
class OrderApprovalReceipt(Value):
    """冻结订单外部审批签署回执。"""

    decision: str = field(
        default="APPROVED",
        choices=("APPROVED", "PARTIAL_APPROVED", "REJECTED"),
        choice_labels={
            "APPROVED": "全额批准放行",
            "PARTIAL_APPROVED": "部分批准放行",
            "REJECTED": "驳回退回重录",
        },
        description="审批裁定结论",
    )
    approved_amount: Decimal = field(
        default=_ZERO,
        description="部分批准金额（元，部分批准时填写且须大于零）",
    )
    comment: str = field(
        default="经核查客户信用与成交条件可控，同意按批复金额放行",
        description="审批签署意见（严禁夹带成本或底价）",
    )


class ControlAlertReceipt(Value):
    """内控稽核预警阅知回执。"""

    acknowledged: bool = field(default=True, description="已阅知并记入内控稽核台账")
    remediation_note: str = field(
        default="已完成内控抽检留痕，按整改闭环跟进",
        description="内控核查与整改意见",
    )


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 台账 / 协作待办）
# =====================================================================
@erp_sd.entity(kind="master")
class SdControlPolicy(Entity):
    """销售内控政策参数：锁定职责分离、严禁超发开票、折扣分级与回单清算窗口。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="政策编号")
    policy_name: str = field(default="制造业标准销售内控政策", description="政策名称")
    credit_warning_pct: Decimal = field(default=Decimal("90.00"), description="信用敞口预警比例（%）")
    overdue_freeze_days: int = field(default=31, description="逾期自动冻结天数")
    max_self_discount_pct: Decimal = field(default=Decimal("5.00"), description="免审批最大折扣率（%）")
    dual_sign_discount_pct: Decimal = field(default=Decimal("15.00"), description="总监级破价折扣阈值（%）")
    high_value_credit_memo_threshold: Decimal = field(
        default=Decimal("500000.00"),
        description="大额红冲内控复核阈值（元）",
    )
    clearing_window_days: int = field(default=3, description="回单清算终局天数（T+N）")
    objection_period_days: int = field(default=7, description="签收异议退货期限（天）")
    enforce_sod_no_self_approve: bool = field(default=True, description="制单审批职责分离（法定锁定）")
    allow_over_pgi_billing: bool = field(default=False, description="允许超发货开票（法定严禁）")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="废止时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "RETIRED"),
        choice_labels={"ACTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {"ACTIVE": "生效中", "RETIRED": "已废止"}


@erp_sd.entity(kind="master")
class SdCustomer(Entity):
    """客户主档与实时信用台账：信用敞口由已开票未收款、已发货未开票与在途放行承诺共同守恒。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CUS-", description="客户编号")
    customer_name: str = field(description="客户全称")
    credit_code: str = field(description="统一社会信用代码")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    contact_phone: str = field(default="", masked=True, description="客户脱敏联系电话")
    bank_account_name: str = field(description="标准银行付款户名")
    third_party_payer_auth: str = field(default="", description="书面关联方代付授权户名")
    customer_scale: str = field(
        default="STANDARD",
        choices=("KEY_AUDIT", "STANDARD", "SMALL"),
        choice_labels={"KEY_AUDIT": "重点审计大客户", "STANDARD": "标准企业客户", "SMALL": "小微客户"},
        description="客户规模分层",
    )
    requested_credit_limit: Decimal = field(default=_ZERO, description="拟申请信用额度（元）")
    credit_limit: Decimal = field(default=_ZERO, description="已核定生效信用额度（元）")
    unbilled_exposure: Decimal = field(default=_ZERO, description="已发货未开票敞口（元）")
    billed_exposure: Decimal = field(default=_ZERO, description="已开票未收款敞口（元）")
    committed_order_exposure: Decimal = field(default=_ZERO, description="已放行在途订单敞口（元）")
    refund_payable_balance: Decimal = field(default=_ZERO, description="已收款退货待退货款（元）")
    overdue_days: int = field(default=0, description="最长应收逾期天数")
    external_credit_score: int = field(default=750, description="外部征信参考评分")
    freeze_reason: str = field(default="", description="冻结或管控说明")
    status: str = field(
        default="PENDING_APPROVAL",
        choices=("PENDING_APPROVAL", "ACTIVE", "CREDIT_FROZEN", "INACTIVE"),
        choice_labels={
            "PENDING_APPROVAL": "待核定额度",
            "ACTIVE": "正常授信中",
            "CREDIT_FROZEN": "信用冻结禁入",
            "INACTIVE": "已停用",
        },
        description="客户授信状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_APPROVAL": ("ACTIVE", "INACTIVE"),
        "ACTIVE": ("CREDIT_FROZEN", "INACTIVE"),
        "CREDIT_FROZEN": ("ACTIVE", "INACTIVE"),
        "INACTIVE": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_APPROVAL": "待核定额度",
        "ACTIVE": "正常授信中",
        "CREDIT_FROZEN": "信用冻结禁入",
        "INACTIVE": "已停用",
    }


@erp_sd.entity(kind="master")
class SdProduct(Entity):
    """商品主档与库存可用量：严格守恒在库量、预占量与质量隔离量，底价与成本强制脱敏。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="SKU-", description="商品编号")
    product_name: str = field(description="商品名称")
    sku_code: str = field(description="商品物料编码")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    unit_name: str = field(default="台", description="计量单位")
    list_price: Decimal = field(default=_ZERO, description="标准目录含税单价（元）")
    tax_rate: Decimal = field(default=Decimal("0.13"), description="增值税税率")
    pricing_secret_envelope: str = field(
        default="",
        masked=True,
        description="内部底价与单位成本密封参数（脱敏保护）",
    )
    on_hand_qty: int = field(default=0, description="当前在库实物数量")
    reserved_atp_qty: int = field(default=0, description="已预占锁定可用量")
    quality_hold_qty: int = field(default=0, description="质量冻结隔离数量")


@erp_sd.entity(kind="document")
class SdSalesOrder(Entity):
    """销售订单主单：下单原子检查信用敞口、定价底线与库存可用量，违规强制冻结待外审。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="SO-", description="销售订单号")
    customer_name: str = field(default="", description="客户名称")
    order_title: str = field(default="", description="订单商品摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    policy_id: Ref[SdControlPolicy] = field(index=True, description="适用内控政策")
    customer_id: Ref[SdCustomer] = field(index=True, description="买方客户")
    product_id: Ref[SdProduct] = field(index=True, description="订购商品")
    created_by_actor: str = field(description="制单销售员")
    ordered_qty: int = field(default=0, description="订购数量")
    approved_qty: int = field(default=0, description="批准可执行数量")
    delivered_qty: int = field(default=0, description="累计已发货数量")
    unit_price: Decimal = field(default=_ZERO, description="合同含税单价（元）")
    discount_pct: Decimal = field(default=_ZERO, description="实际折扣幅度（%）")
    total_amount: Decimal = field(default=_ZERO, description="订单含税总额（元）")
    approved_amount: Decimal = field(default=_ZERO, description="批准可执行金额（元）")
    atp_locked_qty: int = field(default=0, description="本单锁定可用量")
    deliverable: bool = field(default=False, description="可继续安排发货")
    credit_frozen: bool = field(default=False, description="信用超限冻结")
    price_frozen: bool = field(default=False, description="破价折扣冻结")
    requires_dual_sign: bool = field(default=False, description="需总监级审批")
    freeze_reason: str = field(default="", description="冻结或放行说明")
    customer_note: str = field(default="", description="对客订单备注")
    internal_audit_note: str = field(default="", masked=True, description="内部底价风控留痕（脱敏保护）")
    parent_order_id: str | None = field(default=None, nullable=True, description="部分批准拆分母单号")
    created_at: datetime | None = field(default=None, nullable=True, description="下单时间")
    status: str = field(
        default="RELEASED",
        choices=("FROZEN", "RELEASED", "PARTIAL_DELIVERED", "DELIVERED", "CANCELLED"),
        choice_labels={
            "FROZEN": "冻结待审批",
            "RELEASED": "已放行待发货",
            "PARTIAL_DELIVERED": "部分发货中",
            "DELIVERED": "已全部发货",
            "CANCELLED": "已撤销取消",
        },
        description="订单状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "FROZEN": ("RELEASED", "CANCELLED"),
        "RELEASED": ("PARTIAL_DELIVERED", "DELIVERED", "CANCELLED"),
        "PARTIAL_DELIVERED": ("DELIVERED",),
        "DELIVERED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "FROZEN": "冻结待审批",
        "RELEASED": "已放行待发货",
        "PARTIAL_DELIVERED": "部分发货中",
        "DELIVERED": "已全部发货",
        "CANCELLED": "已撤销取消",
    }


@erp_sd.entity(kind="document")
class SdDelivery(Entity):
    """交货与仓库拣配单：实拣数量只允许向下收敛，严禁手工补数。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="DN-", description="交货单号")
    customer_name: str = field(default="", description="收货客户名称")
    delivery_title: str = field(default="", description="交货商品摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    order_id: Ref[SdSalesOrder] = field(index=True, description="来源销售订单")
    customer_id: Ref[SdCustomer] = field(index=True, description="收货客户")
    product_id: Ref[SdProduct] = field(index=True, description="发货商品")
    planned_qty: int = field(default=0, description="计划交货数量")
    picked_qty: int = field(default=0, description="仓库实拣数量")
    shortage_qty: int = field(default=0, description="短拣差异数量")
    shortage_reason: str = field(default="", description="短拣差异说明")
    waybill_no: str = field(default="", description="承运运单号")
    receipt_no: str = field(default="", description="客户签收单号")
    signed_qty: int = field(default=0, description="客户实签数量")
    signed_at: datetime | None = field(default=None, nullable=True, description="客户签收时间")
    status: str = field(
        default="PLANNED",
        choices=("PLANNED", "PICKED", "PGI_POSTED", "SIGNED", "CANCELLED"),
        choice_labels={
            "PLANNED": "已下发待拣配",
            "PICKED": "已实拣待过账",
            "PGI_POSTED": "已发货过账",
            "SIGNED": "客户已签收",
            "CANCELLED": "已取消",
        },
        description="交货状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PLANNED": ("PICKED", "CANCELLED"),
        "PICKED": ("PGI_POSTED",),
        "PGI_POSTED": ("SIGNED",),
        "SIGNED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PLANNED": "已下发待拣配",
        "PICKED": "已实拣待过账",
        "PGI_POSTED": "已发货过账",
        "SIGNED": "客户已签收",
        "CANCELLED": "已取消",
    }


@erp_sd.entity(kind="ledger")
class SdPgiVoucher(Entity):
    """发货过账不可变凭证：过账后严禁篡改实发数量，结转主营业务成本强制脱敏保护。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PGI-", description="发货过账凭证号")
    customer_name: str = field(default="", description="买方客户名称")
    voucher_title: str = field(default="", description="发货商品摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    delivery_id: Ref[SdDelivery] = field(index=True, description="关联交货单")
    order_id: Ref[SdSalesOrder] = field(index=True, description="关联销售订单")
    customer_id: Ref[SdCustomer] = field(index=True, description="买方客户")
    product_id: Ref[SdProduct] = field(index=True, description="出库商品")
    issued_qty: int = field(default=0, description="过账实发数量")
    billed_qty: int = field(default=0, description="累计已开蓝票数量")
    returned_qty: int = field(default=0, description="累计已授权退货数量")
    pre_invoice_returned_qty: int = field(default=0, description="未开票退货冲减数量")
    unit_price: Decimal = field(default=_ZERO, description="过账含税单价（元）")
    unbilled_amount: Decimal = field(default=_ZERO, description="发出商品含税总额（元）")
    cogs_secret_envelope: str = field(
        default="",
        masked=True,
        description="结转主营业务成本（脱敏保护）",
    )
    posted_at: datetime | None = field(default=None, nullable=True, description="过账时间")
    fiscal_year: int = field(default=2026, description="过账会计年度")


@erp_sd.entity(kind="ledger")
class SdInvoice(Entity):
    """销售蓝字发票与应收台账：严格绑定已过账发货凭证，实现发出商品至应收账款等额迁移。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="INV-", description="蓝字发票号")
    customer_name: str = field(default="", description="买方客户名称")
    invoice_title: str = field(default="", description="发票商品摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    pgi_id: Ref[SdPgiVoucher] = field(index=True, description="关联发货过账凭证")
    delivery_id: Ref[SdDelivery] = field(index=True, description="关联交货单")
    customer_id: Ref[SdCustomer] = field(index=True, description="买方客户")
    invoiced_qty: int = field(default=0, description="开票数量")
    unit_price: Decimal = field(default=_ZERO, description="发票含税单价（元）")
    net_amount: Decimal = field(default=_ZERO, description="不含税收入（元）")
    tax_amount: Decimal = field(default=_ZERO, description="销项税额（元）")
    gross_amount: Decimal = field(default=_ZERO, description="价税合计总额（元）")
    cleared_amount: Decimal = field(default=_ZERO, description="累计已核销收款（元）")
    credited_amount: Decimal = field(default=_ZERO, description="累计已红冲总额（元）")
    credit_ar_offset_amount: Decimal = field(default=_ZERO, description="红冲抵减未结应收（元）")
    credit_refund_amount: Decimal = field(default=_ZERO, description="红冲转应付退款（元）")
    credited_qty: int = field(default=0, description="累计已红冲数量")
    disputed_amount: Decimal = field(default=_ZERO, description="客户争议挂账（元）")
    allocatable: bool = field(default=False, description="可核销收款")
    creditable: bool = field(default=False, description="可开具红字贷项")
    issued_at: datetime | None = field(default=None, nullable=True, description="开票时间")
    fiscal_year: int = field(default=2026, description="开票会计年度")
    status: str = field(
        default="ISSUED",
        choices=("SUSPENDED_RECONCILE", "ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED", "CLOSED", "VOIDED"),
        choice_labels={
            "SUSPENDED_RECONCILE": "待税控对账悬挂",
            "ISSUED": "已开票待收款",
            "PARTIAL_CREDITED": "部分红冲待收款",
            "PARTIAL_CLEARED": "部分收款核销",
            "CLEARED": "已全额结清",
            "CLOSED": "已结清归档",
            "VOIDED": "对账作废",
        },
        description="发票状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SUSPENDED_RECONCILE": ("ISSUED", "VOIDED"),
        "ISSUED": ("PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED"),
        "PARTIAL_CREDITED": ("PARTIAL_CLEARED", "CLEARED"),
        "PARTIAL_CLEARED": ("CLEARED", "PARTIAL_CREDITED", "ISSUED"),
        "CLEARED": ("PARTIAL_CLEARED", "PARTIAL_CREDITED", "ISSUED", "CLOSED"),
        "CLOSED": (),
        "VOIDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SUSPENDED_RECONCILE": "待税控对账悬挂",
        "ISSUED": "已开票待收款",
        "PARTIAL_CREDITED": "部分红冲待收款",
        "PARTIAL_CLEARED": "部分收款核销",
        "CLEARED": "已全额结清",
        "CLOSED": "已结清归档",
        "VOIDED": "对账作废",
    }


@erp_sd.entity(kind="document")
class SdReturnOrder(Entity):
    """退货授权与质检分流单：红字冲减前必须完成合格品与不合格品分流判定。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="RET-", description="退货授权单号")
    customer_name: str = field(default="", description="退货客户名称")
    return_title: str = field(default="", description="退货商品摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    pgi_id: Ref[SdPgiVoucher] = field(index=True, description="原发货过账凭证")
    delivery_id: Ref[SdDelivery] = field(index=True, description="原交货单")
    customer_id: Ref[SdCustomer] = field(index=True, description="退货客户")
    return_qty: int = field(default=0, description="授权退货数量")
    qualified_qty: int = field(default=0, description="合格品回库数量")
    scrap_qty: int = field(default=0, description="不合格品隔离数量")
    reason: str = field(default="", description="退货原因说明")
    compliance_cleared: bool = field(default=False, description="大额跨年内控复核通过")
    compliance_reviewer: str = field(default="", description="内控复核人")
    pre_invoice_unbilled_reversal: Decimal = field(default=_ZERO, description="未开票冲减发出商品（元）")
    pre_invoice_cogs_secret_envelope: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="未开票退货回冲成本（脱敏保护）",
    )
    status: str = field(
        default="AUTHORIZED",
        choices=("AUTHORIZED", "INSPECTED", "CREDITED"),
        choice_labels={
            "AUTHORIZED": "已授权待质检分流",
            "INSPECTED": "已质检分流待红冲",
            "CREDITED": "已完成红字冲减",
        },
        description="退货状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "AUTHORIZED": ("INSPECTED",),
        "INSPECTED": ("CREDITED",),
        "CREDITED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "AUTHORIZED": "已授权待质检分流",
        "INSPECTED": "已质检分流待红冲",
        "CREDITED": "已完成红字冲减",
    }


@erp_sd.entity(kind="ledger")
class SdCreditMemo(Entity):
    """红字贷项凭证：严格受原蓝票量额与退货单双重上限约束，已收款部分自动转应付客户退款。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CM-", description="红字贷项凭证号")
    customer_name: str = field(default="", description="买方客户名称")
    memo_title: str = field(default="", description="红字贷项摘要")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    return_order_id: Ref[SdReturnOrder] = field(index=True, description="来源质检退货单")
    invoice_id: Ref[SdInvoice] = field(index=True, description="关联原蓝字发票")
    customer_id: Ref[SdCustomer] = field(index=True, description="买方客户")
    credit_qty: int = field(default=0, description="红冲数量")
    credit_unit_price: Decimal = field(default=_ZERO, description="红冲含税单价（元）")
    credit_amount: Decimal = field(default=_ZERO, description="红字贷项总额（元）")
    ar_offset_amount: Decimal = field(default=_ZERO, description="冲减未结应收（元）")
    refund_payable_amount: Decimal = field(default=_ZERO, description="应付客户退款（元）")
    refunded_amount: Decimal = field(default=_ZERO, description="已打款退还客户（元）")
    refund_voucher_no: str = field(default="", description="银行退款回单号")
    cogs_reversal_secret_envelope: str = field(
        default="",
        masked=True,
        description="回冲主营业务成本（脱敏保护）",
    )
    compliance_reviewed_by: str = field(default="", description="内控复核留痕")
    issued_at: datetime | None = field(default=None, nullable=True, description="红冲开具时间")
    status: str = field(
        default="OFFSET_CLEARED",
        choices=("OFFSET_CLEARED", "PENDING_REFUND", "REFUNDED"),
        choice_labels={
            "OFFSET_CLEARED": "已冲减应收结清",
            "PENDING_REFUND": "待退客户货款",
            "REFUNDED": "已退款结清",
        },
        description="红字贷项结算状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OFFSET_CLEARED": (),
        "PENDING_REFUND": ("REFUNDED",),
        "REFUNDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OFFSET_CLEARED": "已冲减应收结清",
        "PENDING_REFUND": "待退客户货款",
        "REFUNDED": "已退款结清",
    }


@erp_sd.entity(kind="ledger")
class SdBankReceipt(Entity):
    """银行收款回单台账：以银行唯一回单号为制度事实键，须清算终局后方可释放敞口。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="BR-", description="收款回单编号")
    bank_receipt_no: str = field(index=True, description="银行唯一回单号")
    payer_name: str = field(description="实际付款户名")
    sales_org: str = field(default=DEFAULT_SALES_ORG, rls_tag=True, description="归属销售组织")
    customer_id: Ref[SdCustomer] = field(index=True, description="归属买方客户")
    receipt_amount: Decimal = field(default=_ZERO, description="回单到账总额（元）")
    allocated_amount: Decimal = field(default=_ZERO, description="累计已核销金额（元）")
    reversed_amount: Decimal = field(default=_ZERO, description="退汇红字冲销额（元）")
    allocatable: bool = field(default=False, description="当前可核销")
    allocation_breakdown: str = field(default="", description="核销发票明细留痕")
    received_at: datetime | None = field(default=None, nullable=True, description="银行入账时间")
    bounce_reason: str = field(default="", description="退汇原因与冲销说明")
    status: str = field(
        default="PENDING_CLEARING",
        choices=("PENDING_CLEARING", "CLEARED_FINAL", "ALLOCATED", "BOUNCED"),
        choice_labels={
            "PENDING_CLEARING": "已入账待清算终局",
            "CLEARED_FINAL": "已清算终局可核销",
            "ALLOCATED": "已核销",
            "BOUNCED": "已退汇红字冲销",
        },
        description="回单清算状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_CLEARING": ("CLEARED_FINAL", "BOUNCED"),
        "CLEARED_FINAL": ("ALLOCATED", "BOUNCED"),
        "ALLOCATED": ("BOUNCED",),
        "BOUNCED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_CLEARING": "已入账待清算终局",
        "CLEARED_FINAL": "已清算终局可核销",
        "ALLOCATED": "已核销",
        "BOUNCED": "已退汇红字冲销",
    }


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@erp_sd.entity
class SdOrderApprovalWorkItem(WorkItem):
    """冻结订单外部审批待办：投递至信控或销售总监审批终端，严禁制单销售员自批。"""

    __result_model__ = OrderApprovalReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="APR-", description="审批工单号")
    customer_name: str = field(default="", description="买方客户")
    approval_title: str = field(default="", description="审批单据摘要")
    order_id: Ref[SdSalesOrder] = field(index=True, description="关联冻结订单")
    customer_id: Ref[SdCustomer] = field(index=True, description="关联买方客户")
    order_creator_actor: str = field(description="制单销售员")
    freeze_type: str = field(
        default="CREDIT_LIMIT",
        choices=("CREDIT_LIMIT", "PRICE_FLOOR", "CREDIT_AND_PRICE"),
        choice_labels={
            "CREDIT_LIMIT": "信用超限冻结",
            "PRICE_FLOOR": "破价折扣冻结",
            "CREDIT_AND_PRICE": "信用超限兼破价",
        },
        description="冻结类型",
    )
    requested_amount: Decimal = field(default=_ZERO, description="申请金额（元）")
    over_limit_amount: Decimal = field(default=_ZERO, description="超限金额（元）")
    discount_pct: Decimal = field(default=_ZERO, description="折扣（%）")
    escalation_level: int = field(default=0, description="改派次数")
    decision: str = field(
        default="PENDING",
        choices=("PENDING", "APPROVED", "PARTIAL_APPROVED", "REJECTED"),
        choice_labels={
            "PENDING": "待审批裁定",
            "APPROVED": "全额批准放行",
            "PARTIAL_APPROVED": "部分批准放行",
            "REJECTED": "已驳回退回",
        },
        description="审批结论",
    )
    approved_amount: Decimal = field(default=_ZERO, description="批复金额（元）")
    decision_comment: str = field(default="", description="审批意见")


@erp_sd.entity
class SdControlAlertWorkItem(WorkItem):
    """内控合规预警待办：在客户信用冻结、回单退汇、大额红冲或争议挂账时定向抄送稽核终端。"""

    __result_model__ = ControlAlertReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="ALT-", description="预警工单号")
    customer_name: str = field(default="", description="买方客户")
    alert_title: str = field(default="", description="预警单据摘要")
    ref_doc_id: str = field(description="关联业务单号")
    customer_id: Ref[SdCustomer] = field(index=True, description="关联买方客户")
    alert_type: str = field(
        default="CUSTOMER_FREEZE",
        choices=(
            "SOD_VIOLATION",
            "RECEIPT_BOUNCED",
            "HIGH_VALUE_CREDIT_MEMO",
            "CUSTOMER_FREEZE",
            "DISPUTE_REGISTERED",
        ),
        choice_labels={
            "SOD_VIOLATION": "职责分离违规告警",
            "RECEIPT_BOUNCED": "回单退汇冲销预警",
            "HIGH_VALUE_CREDIT_MEMO": "大额跨年红冲留痕",
            "CUSTOMER_FREEZE": "客户信用冻结预警",
            "DISPUTE_REGISTERED": "客户争议挂账预警",
        },
        description="预警类别",
    )
    detail_note: str = field(default="", description="预警详情")
    audit_closed: bool = field(default=False, description="回执已核销归档")
    audit_note: str = field(default="", description="稽核核销结论")


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@erp_sd.invariant
def inv_sd_policy_floor(ctx: ReadContext) -> None:
    """内控政策法定底线：禁止关闭职责分离、禁止开启超发货开票，折扣与账期参数必须在合理区间。"""
    for pol in ctx.query(SdControlPolicy):
        if not pol.enforce_sod_no_self_approve:
            raise InvariantError("法定内控红线禁止关闭制单与审批职责分离开关", code="POLICY_SOD_LOCKED")
        if pol.allow_over_pgi_billing:
            raise InvariantError("会计准则红线严禁开启超发货过账数量开票开关", code="POLICY_OVER_PGI_LOCKED")
        if pol.max_self_discount_pct < _ZERO or pol.max_self_discount_pct > Decimal("10.00"):
            raise InvariantError("销售员免审批最大折扣率必须在 0% 至 10% 区间内", code="POLICY_DISCOUNT_BOUNDS")
        if pol.dual_sign_discount_pct <= pol.max_self_discount_pct or pol.dual_sign_discount_pct > Decimal("50.00"):
            raise InvariantError("高危破价双签阈值必须高于免审批折扣率且不超过 50%", code="POLICY_DISCOUNT_BOUNDS")
        if pol.credit_warning_pct <= _ZERO or pol.credit_warning_pct > _HUNDRED:
            raise InvariantError("信用敞口预警比例必须在 0% 至 100% 之间", code="POLICY_WARNING_PCT_INVALID")
        if pol.overdue_freeze_days < 1 or pol.clearing_window_days < 1 or pol.objection_period_days < 1:
            raise InvariantError("逾期冻结天数、清算窗口天数与异议期天数均须不少于 1 天", code="POLICY_DAYS_INVALID")
        if pol.high_value_credit_memo_threshold <= _ZERO:
            raise InvariantError("大额红冲复核阈值必须大于零", code="POLICY_THRESHOLD_INVALID")


@erp_sd.invariant
def inv_sd_customer_exposure_non_negative(ctx: ReadContext) -> None:
    """客户信用额度守恒：待核定客户不得生效额度，三栏信用敞口与待退货款余额严禁为负。"""
    for c in ctx.query(SdCustomer):
        if c.requested_credit_limit < _ZERO or c.credit_limit < _ZERO:
            raise InvariantError("客户信用额度不得为负数", code="CREDIT_LIMIT_INVALID")
        if c.status == "PENDING_APPROVAL":
            if c.requested_credit_limit <= _ZERO:
                raise InvariantError("待核定客户拟申请信用额度必须大于零", code="CREDIT_LIMIT_INVALID")
            if c.credit_limit != _ZERO:
                raise InvariantError("待核定额度客户在二道防线核准前不得生效信用额度", code="PENDING_CUSTOMER_ACTIVE_LIMIT")
        elif c.status in ("ACTIVE", "CREDIT_FROZEN") and c.credit_limit <= _ZERO:
            raise InvariantError("已生效客户核定信用额度必须大于零", code="CREDIT_LIMIT_INVALID")
        if (
            c.unbilled_exposure < _ZERO
            or c.billed_exposure < _ZERO
            or c.committed_order_exposure < _ZERO
            or c.refund_payable_balance < _ZERO
        ):
            raise InvariantError("客户信用敞口及应付退款台账不得出现负数余额", code="NEGATIVE_EXPOSURE")
        if c.overdue_days < 0:
            raise InvariantError("客户逾期天数不得为负数", code="OVERDUE_DAYS_INVALID")


@erp_sd.invariant
def inv_sd_inventory_atp_conservation(ctx: ReadContext) -> None:
    """商品库存与可用量守恒：在库、预占与质量隔离量非负，且预占加隔离不得超过在库实物量。"""
    for p in ctx.query(SdProduct):
        floor_price, unit_cost = _unpack_pricing_secret(p.pricing_secret_envelope)
        if p.list_price <= _ZERO or floor_price <= _ZERO or unit_cost <= _ZERO:
            raise InvariantError("商品目录价、最低售价与单位成本均须大于零", code="PRODUCT_PRICE_INVALID")
        if floor_price > p.list_price:
            raise InvariantError("商品最低售价保护线不得高于标准目录价", code="FLOOR_EXCEEDS_LIST")
        if p.on_hand_qty < 0 or p.reserved_atp_qty < 0 or p.quality_hold_qty < 0:
            raise InvariantError("商品库存、预占量或质量隔离量不得为负数", code="NEGATIVE_INVENTORY")
        if p.reserved_atp_qty + p.quality_hold_qty > p.on_hand_qty:
            raise InvariantError("可用量预占与质量隔离之和超出在库实物量，严禁超卖", code="ATP_OVERALLOCATED")


@erp_sd.invariant
def inv_sd_order_conservation(ctx: ReadContext) -> None:
    """销售订单守恒：批准量不超订购量、发货量不超批准量，冻结态订单严禁锁定可用量或发货。"""
    for o in ctx.query(SdSalesOrder):
        if o.ordered_qty <= 0 or o.total_amount <= _ZERO or o.unit_price <= _ZERO:
            raise InvariantError("销售订单数量、单价与总额必须大于零", code="ORDER_AMOUNT_INVALID")
        if o.approved_qty < 0 or o.approved_qty > o.ordered_qty:
            raise InvariantError("订单批准可执行数量不得为负或超过订购数量", code="ORDER_APPROVED_QTY_INVALID")
        if o.approved_amount < _ZERO or o.approved_amount > o.total_amount:
            raise InvariantError("订单批准可执行金额不得为负或超过订单总额", code="ORDER_APPROVED_AMT_INVALID")
        if o.delivered_qty < 0 or (o.approved_qty > 0 and o.delivered_qty > o.approved_qty):
            raise InvariantError("订单累计发货数量不得超过批准可执行数量", code="ORDER_DELIVERED_OVERFLOW")
        if o.atp_locked_qty < 0:
            raise InvariantError("订单可用量锁定数量不得为负数", code="ORDER_ATP_NEGATIVE")
        if o.status == "FROZEN" and (o.atp_locked_qty != 0 or o.delivered_qty != 0):
            raise InvariantError("冻结待审批订单严禁锁定库存可用量或执行发货", code="FROZEN_ORDER_LOCKED_ATP")
        if o.deliverable != (o.status in ("RELEASED", "PARTIAL_DELIVERED")):
            raise InvariantError("订单可发货标记与订单状态不一致", code="ORDER_DELIVERABLE_MISMATCH")


@erp_sd.invariant
def inv_sd_pgi_billing_return_bounds(ctx: ReadContext) -> None:
    """发货过账守恒：开票量、退货量与未开票退货冲减量均严格不得超过实发量，脱敏成本须为正。"""
    for pgi in ctx.query(SdPgiVoucher):
        cogs_val = _unpack_cogs_secret(pgi.cogs_secret_envelope)
        if pgi.issued_qty <= 0 or cogs_val <= _ZERO:
            raise InvariantError("发货过账数量与结转主营业务成本必须大于零", code="PGI_INVALID")
        if pgi.billed_qty < 0 or pgi.returned_qty < 0 or pgi.pre_invoice_returned_qty < 0:
            raise InvariantError("发货过账关联的开票或退货数量不得为负数", code="PGI_NEGATIVE_QTY")
        if pgi.billed_qty + pgi.pre_invoice_returned_qty > pgi.issued_qty:
            raise InvariantError("累计开票数量超出可开票实发上限，严禁超发开票", code="BILL_QTY_EXCEEDS_PGI")
        if pgi.returned_qty > pgi.issued_qty:
            raise InvariantError("累计退货数量不得超过原发货过账数量", code="RETURN_QTY_EXCEEDS_PGI")


@erp_sd.invariant
def inv_sd_invoice_conservation(ctx: ReadContext) -> None:
    """销售发票应收守恒：核销额加冲减应收额不超原票（严禁负应收），累计红冲不超原票量额。"""
    for inv in ctx.query(SdInvoice):
        if inv.invoiced_qty <= 0 or inv.gross_amount <= _ZERO:
            raise InvariantError("发票数量与价税合计必须大于零", code="INVOICE_INVALID")
        if (
            inv.cleared_amount < _ZERO
            or inv.credited_amount < _ZERO
            or inv.credit_ar_offset_amount < _ZERO
            or inv.credit_refund_amount < _ZERO
            or inv.disputed_amount < _ZERO
        ):
            raise InvariantError("发票核销额、红冲额与争议挂账额均不得为负数", code="INVOICE_NEGATIVE_BALANCE")
        if _q2(inv.credit_ar_offset_amount + inv.credit_refund_amount) != _q2(inv.credited_amount):
            raise InvariantError("发票红冲冲减应收与转应付退款之和必须等于累计红冲总额", code="INVOICE_CREDIT_SPLIT_MISMATCH")
        if inv.cleared_amount + inv.credit_ar_offset_amount > inv.gross_amount:
            raise InvariantError("发票累计核销与冲减应收总额超过原票金额，严禁负应收", code="INVOICE_OVER_CLEARED")
        if inv.credited_amount > inv.gross_amount:
            raise InvariantError("发票累计红冲总额不得超过原蓝字发票价税合计", code="INVOICE_OVER_CREDITED")
        if inv.credited_qty < 0 or inv.credited_qty > inv.invoiced_qty:
            raise InvariantError("红字冲减数量不得超过原蓝字发票开票数量", code="CREDIT_QTY_EXCEEDS_INVOICE")


@erp_sd.invariant
def inv_sd_credit_memo_conservation(ctx: ReadContext) -> None:
    """红字贷项台账守恒：数量、单价、总额与回冲成本为正，应收冲减与应付退款拆分守恒。"""
    for cm in ctx.query(SdCreditMemo):
        cogs_rev = _unpack_cogs_secret(cm.cogs_reversal_secret_envelope)
        if cm.credit_qty <= 0 or cm.credit_unit_price <= _ZERO or cm.credit_amount <= _ZERO or cogs_rev <= _ZERO:
            raise InvariantError("红字贷项数量、单价、金额与回冲成本必须大于零", code="CREDIT_MEMO_AMOUNT_INVALID")
        if _q2(cm.credit_unit_price * cm.credit_qty) != _q2(cm.credit_amount):
            raise InvariantError("红字贷项金额与数量乘单价不一致", code="CREDIT_MEMO_ARITHMETIC_MISMATCH")
        if cm.ar_offset_amount < _ZERO or cm.refund_payable_amount < _ZERO or cm.refunded_amount < _ZERO:
            raise InvariantError("红字贷项冲减应收、应付退款与已退款金额不得为负数", code="CREDIT_MEMO_SPLIT_NEGATIVE")
        if _q2(cm.ar_offset_amount + cm.refund_payable_amount) != _q2(cm.credit_amount):
            raise InvariantError("红字贷项冲减应收与转应付退款之和必须等于贷项总额", code="CREDIT_MEMO_SPLIT_MISMATCH")
        if cm.refunded_amount > cm.refund_payable_amount:
            raise InvariantError("已退客户款金额不得超过应付客户退款金额", code="CREDIT_MEMO_OVER_REFUNDED")


@erp_sd.invariant
def inv_sd_bank_receipt_conservation(ctx: ReadContext) -> None:
    """银行收款回单守恒：单张回单累计核销总额与退汇冲销额均不得超过回单到账总额。"""
    for br in ctx.query(SdBankReceipt):
        if br.receipt_amount <= _ZERO:
            raise InvariantError("银行收款回单金额必须大于零", code="RECEIPT_AMOUNT_INVALID")
        if br.allocated_amount < _ZERO or br.reversed_amount < _ZERO:
            raise InvariantError("回单核销金额与退汇冲销金额不得为负数", code="RECEIPT_NEGATIVE_ALLOC")
        if br.allocated_amount > br.receipt_amount or br.reversed_amount > br.receipt_amount:
            raise InvariantError("单张银行回单累计核销或冲销总额不得超过回单原金额", code="RECEIPT_OVER_ALLOCATED")


# =====================================================================
# 7. 内部业务岗位（六岗职责分离 + 中文岗位操作指引）
# =====================================================================
@erp_sd.role
class SdStewardRole(Role):
    """客户与商品主数据专员：负责维护内控政策、登记客户档案、提报额度、发布代付授权与管理商品库存。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.create_policy",
        "SdSalesService.update_policy",
        "SdSalesService.retire_policy",
        "SdSalesService.create_customer",
        "SdSalesService.authorize_third_party_payer",
        "SdSalesService.update_overdue_days",
        "SdSalesService.create_product",
        "SdSalesService.replenish_stock",
        "SdSalesService.release_quality_hold",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdComplianceRole",)

    @sop(trigger="客户与商品主数据专员操作指引")
    def guide(self) -> str:
        """1）先创建生效中的销售内控政策；2）录入客户主档与拟申请信用额度（未核准前生效额度为零），交内控合规复核专员独立核准激活；3）录入商品目录价、最低售价保护线、单位成本与期初在库数量；4）关联方代付前须受控发布书面代付授权户名。本岗位严禁自核信用额度、自解客户冻结或录单审批。"""
        return "规范维护政策、客户、商品与库存主档，严守主数据建档与授信核准分离。"


@erp_sd.role
class SdSalesRepRole(Role):
    """销售接单专员：负责按生效政策录入销售订单、撤销未发货订单及拆分部分批准子单。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.create_sales_order",
        "SdSalesService.cancel_sales_order",
        "SdSalesService.split_partial_approved_order",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdComplianceRole", "SdFulfillmentRole")

    @sop(trigger="销售接单专员操作指引")
    def guide(self) -> str:
        """1）仅面向正常授信中客户录单，对客备注严禁夹带成本、底价或毛利率；2）订单在信用额度与折扣免审范围内且可用库存充足时自动放行并锁定库存；3）若超信用额度或触发破价，订单自动冻结并派发至信控/总监审批终端，销售员严禁自批；4）获部分批准后可按剩余未批数量拆分子单重新走审。"""
        return "合规录单与拆单跟进，严禁自批冻结订单或泄露底价成本。"


@erp_sd.role
class SdFulfillmentRole(Role):
    """交货拣配与发货过账专员：负责创建交货单、登记仓库实拣差异、执行原子发货过账与登记客户签收。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.create_delivery",
        "SdSalesService.confirm_wms_pick",
        "SdSalesService.cancel_delivery",
        "SdSalesService.post_goods_issue",
        "SdSalesService.record_customer_signoff",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdBillingClerkRole", "SdComplianceRole")

    @sop(trigger="交货拣配与发货过账专员操作指引")
    def guide(self) -> str:
        """1）仅对已放行订单生成交货单并自动下发仓库拣配指令；2）按仓库实拣量确认交货，短拣差异须如实释放回可用量或转入质量隔离（严禁手工补数）；3）按实拣量执行原子发货过账，同步扣库存、结转脱敏成本并登记发出商品敞口，已过账凭证不可篡改；4）回填承运运单号与客户签收单号作为控制权终局事实。"""
        return "严守实拣上限与发货过账不可变红线，准确完成出库过账与签收留痕。"


@erp_sd.role
class SdBillingClerkRole(Role):
    """销售开票与退货贷项专员：负责按发货实发量开具蓝票、处置税控悬挂对账、受理退货质检分流与开具红字贷项。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.create_invoice",
        "SdSalesService.register_tax_timeout_suspension",
        "SdSalesService.reconcile_suspended_invoice",
        "SdSalesService.close_cleared_invoice",
        "SdSalesService.create_return_order",
        "SdSalesService.inspect_return_disposition",
        "SdSalesService.settle_pre_invoice_return",
        "SdSalesService.issue_credit_memo",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdComplianceRole", "SdCashApplierRole", "GeneralLedgerApi")

    @sop(trigger="销售开票与退货贷项专员操作指引")
    def guide(self) -> str:
        """1）仅以已过账发货凭证为来源开具蓝字发票，累计开票量严禁超过实发量；2）若遇税控平台超时悬挂，严禁重复提交，须待对账确认或作废；3）客户异议期内受理退货，必须先完成合格品/不合格品分流裁定方可冲减；4）开具红字贷项时自动优先冲减未结应收，若原蓝票已收款结清则自动转入应付客户退货款，由资金岗办理退款打款结清；5）中大型客户大额或跨年红冲须先由内控合规复核专员复核放行。"""
        return "严守开票不超发货、先分流后红冲与已收款退货转退款闭环红线。"


@erp_sd.role
class SdCashApplierRole(Role):
    """资金收款与核销专员：负责登记银企回单、核验清算终局、按单核销、办理退货退款打款、登记争议挂账与退汇红字冲销。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.register_bank_receipt",
        "SdSalesService.confirm_receipt_finality",
        "SdSalesService.allocate_bank_receipt",
        "SdSalesService.settle_customer_refund",
        "SdSalesService.record_invoice_dispute",
        "SdSalesService.bounce_bank_receipt",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdComplianceRole",)

    @sop(trigger="资金收款与核销专员操作指引")
    def guide(self) -> str:
        """1）以银行唯一回单号登记到账流水，未过清算终局窗口严禁核销释放敞口；2）关联方代付须核验主数据专员受控发布的书面代付授权户名；3）单张回单累计核销不得超回单金额，客户质量争议扣款只能挂争议金额不得作负核销释放额度；4）对已收款退货产生的待退款红字贷项凭证，凭银行退款回单号办理打款结清；5）遇退汇严禁删账，须执行红字冲销核销凭证并自动触发客户冻结与定向审计预警。"""
        return "严守回单唯一键、清算终局确认、退货退款打款与退汇红字冲销底线。"


@erp_sd.role
class SdComplianceRole(Role):
    """内控合规复核专员：独立履行二道防线职责，核定客户额度、管控冻结解冻、核销外审与稽核回执、改派超时审批与复核大额红冲。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SdSalesService.approve_customer_credit",
        "SdSalesService.adjust_customer_credit_limit",
        "SdSalesService.freeze_customer_credit",
        "SdSalesService.unfreeze_customer_credit",
        "SdSalesService.deactivate_customer",
        "SdSalesService.escalate_approval_work_item",
        "SdSalesService.apply_approval_receipt",
        "SdSalesService.acknowledge_control_alert_receipt",
        "SdSalesService.clear_return_for_credit",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("SdStewardRole", "SdBillingClerkRole", "GeneralLedgerApi")

    @sop(trigger="内控合规复核专员操作指引")
    def guide(self) -> str:
        """作为独立二道防线，严禁兼办销售录单、发货过账、蓝票开具或收款核销：1）独立核准新客户准入与信用额度；2）对逾期超限或退汇客户执行信用冻结，核实回款风险消除后方可解冻；3）跟进冻结订单审批待办，超时按派遣链升级改派（上限 2 级）并核销外部审批回执；4）独立复核大额或跨年红字退货单并核销内控稽核终端回执。"""
        return "独立履行二道防线授信复核、冻结管控与审批稽核回执核销权责。"


# =====================================================================
# 8. 核心业务服务（中文表单描述 + Ref 下拉金额与摘要 + 纯中文结果）
# =====================================================================
@erp_sd.service
class SdSalesService(Service):
    """企业销售分销、信用控制与发货开票受控业务服务。"""

    # -----------------------------------------------------------------
    # 8.1 政策与主数据治理
    # -----------------------------------------------------------------
    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        policy_name: Annotated[str, field(default="制造业标准销售内控政策", description="政策名称")] = "制造业标准销售内控政策",
        credit_warning_pct: Annotated[Decimal, field(default=Decimal("90.00"), description="信用预警比例（%）")] = Decimal("90.00"),
        overdue_freeze_days: Annotated[int, field(default=31, description="逾期冻结天数")] = 31,
        max_self_discount_pct: Annotated[Decimal, field(default=Decimal("5.00"), description="免审最大折扣率（%）")] = Decimal("5.00"),
        dual_sign_discount_pct: Annotated[Decimal, field(default=Decimal("15.00"), description="总监破价阈值（%）")] = Decimal("15.00"),
        high_value_credit_memo_threshold: Annotated[Decimal, field(default=Decimal("500000.00"), description="大额红冲复核阈值（元）")] = Decimal("500000.00"),
        clearing_window_days: Annotated[int, field(default=3, description="回单清算天数（T+N）")] = 3,
        objection_period_days: Annotated[int, field(default=7, description="签收异议退货期限（天）")] = 7,
    ) -> dict[str, Any]:
        """创建销售内控政策：默认锁定职责分离与严禁超发货开票法定底线。"""
        pol = SdControlPolicy(
            policy_name=policy_name.strip() or "制造业标准销售内控政策",
            credit_warning_pct=_q2(credit_warning_pct),
            overdue_freeze_days=overdue_freeze_days,
            max_self_discount_pct=_q2(max_self_discount_pct),
            dual_sign_discount_pct=_q2(dual_sign_discount_pct),
            high_value_credit_memo_threshold=_q2(high_value_credit_memo_threshold),
            clearing_window_days=clearing_window_days,
            objection_period_days=objection_period_days,
            enforce_sod_no_self_approve=True,
            allow_over_pgi_billing=False,
            effective_from=_as_utc(tx.now),
        )
        tx.add(pol)
        return {
            "政策编号": pol.id,
            "政策名称": pol.policy_name,
            "政策状态": _state_zh(SdControlPolicy, pol.status),
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def update_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="生效中内控政策")],
        max_self_discount_pct: Annotated[Decimal, field(default=Decimal("5.00"), description="调整免审折扣率（%）")] = Decimal("5.00"),
        dual_sign_discount_pct: Annotated[Decimal, field(default=Decimal("15.00"), description="调整破价阈值（%）")] = Decimal("15.00"),
        enforce_sod_no_self_approve: Annotated[bool, field(default=True, description="保持职责分离（法定不可关）")] = True,
        allow_over_pgi_billing: Annotated[bool, field(default=False, description="允许超发货开票（法定严禁）")] = False,
    ) -> dict[str, Any]:
        """调整销售内控政策：严守法定红线，违规放松自动阻断。"""
        pol = tx.require(SdControlPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("已废止的政策不可修改", code="POLICY_RETIRED")
        pol.max_self_discount_pct = _q2(max_self_discount_pct)
        pol.dual_sign_discount_pct = _q2(dual_sign_discount_pct)
        pol.enforce_sod_no_self_approve = enforce_sod_no_self_approve
        pol.allow_over_pgi_billing = allow_over_pgi_billing
        return {
            "政策编号": pol.id,
            "免审最大折扣率（%）": str(pol.max_self_discount_pct),
            "总监破价阈值（%）": str(pol.dual_sign_discount_pct),
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="待废止内控政策")],
    ) -> dict[str, Any]:
        """废止历史内控政策：废止后禁止新订单引用。"""
        pol = tx.require(SdControlPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("该政策已处于废止状态", code="POLICY_ALREADY_RETIRED")
        pol.status = "RETIRED"
        pol.effective_to = _as_utc(tx.now)
        return {
            "政策编号": pol.id,
            "政策状态": _state_zh(SdControlPolicy, pol.status),
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def create_customer(
        self,
        tx: TxContext,
        *,
        customer_name: Annotated[str, field(description="客户企业全称")],
        credit_code: Annotated[str, field(description="统一社会信用代码")],
        bank_account_name: Annotated[str, field(description="标准付款账户户名")],
        requested_credit_limit: Annotated[Decimal, field(description="拟申请信用额度（元）")],
        contact_phone: Annotated[str, field(default="13800138000", description="客户联系电话（自动脱敏）")] = "13800138000",
        customer_scale: Annotated[
            str,
            field(
                default="STANDARD",
                choices=("KEY_AUDIT", "STANDARD", "SMALL"),
                choice_labels={"KEY_AUDIT": "重点审计大客户", "STANDARD": "标准企业客户", "SMALL": "小微客户"},
                description="客户规模分层",
            ),
        ] = "STANDARD",
        external_credit_score: Annotated[int, field(default=750, description="外部征信参考评分")] = 750,
    ) -> dict[str, Any]:
        """登记客户准入档案：新建客户生效额度为零，须由内控合规复核专员独立核准激活。"""
        name = customer_name.strip()
        code = credit_code.strip()
        bank_acct = bank_account_name.strip()
        if not name or not code or not bank_acct:
            raise InvariantError("客户名称、信用代码与付款户名均为必填项", code="CUSTOMER_INPUT_REQUIRED")
        if any(c.credit_code == code for c in tx.query(SdCustomer)):
            raise InvariantError(f"统一社会信用代码「{code}」已存在客户档案，禁止重复建档", code="DUPLICATE_CREDIT_CODE")
        limit = _q2(requested_credit_limit)
        if limit <= _ZERO:
            raise InvariantError("拟申请信用额度必须大于零", code="CREDIT_LIMIT_INVALID")
        org = str(tx.actor.rls_tags.get("sales_org") or DEFAULT_SALES_ORG)
        cust = SdCustomer(
            sales_org=org,
            customer_name=name,
            credit_code=code,
            contact_phone=contact_phone.strip(),
            bank_account_name=bank_acct,
            customer_scale=customer_scale,
            requested_credit_limit=limit,
            credit_limit=_ZERO,
            external_credit_score=external_credit_score,
            status="PENDING_APPROVAL",
        )
        tx.add(cust)
        return {
            "客户编号": cust.id,
            "客户名称": cust.customer_name,
            "拟申请信用额度（元）": str(cust.requested_credit_limit),
            "授信状态": _state_zh(SdCustomer, cust.status),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def approve_customer_credit(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.where(SdCustomer, status="PENDING_APPROVAL", price_field="requested_credit_limit"), field(description="待核定额度客户")],
        approved_credit_limit: Annotated[Decimal, field(description="核定生效额度（元）")],
    ) -> dict[str, Any]:
        """核准新客户准入额度：二道防线独立审批激活，严禁主数据录入员自核。"""
        cust = tx.require(SdCustomer, customer_id)
        if cust.status != "PENDING_APPROVAL":
            raise InvariantError("仅待核定额度状态的客户可执行准入核准", code="CUSTOMER_NOT_PENDING")
        limit = _q2(approved_credit_limit)
        if limit <= _ZERO:
            raise InvariantError("核定信用额度必须大于零", code="CREDIT_LIMIT_INVALID")
        cust.credit_limit = limit
        cust.status = "ACTIVE"
        return {
            "客户编号": cust.id,
            "客户名称": cust.customer_name,
            "已核定生效信用额度（元）": str(cust.credit_limit),
            "授信状态": _state_zh(SdCustomer, cust.status),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def adjust_customer_credit_limit(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, "credit_limit"), field(description="买方客户")],
        new_credit_limit: Annotated[Decimal, field(description="调整后信用额度（元）")],
    ) -> dict[str, Any]:
        """独立核定调整客户额度：二道防线受控更新额度，绝不自动解冻已冻结订单或客户。"""
        cust = tx.require(SdCustomer, customer_id)
        if cust.status == "INACTIVE":
            raise InvariantError("已停用客户不可调整信用额度", code="CUSTOMER_INACTIVE")
        if cust.status == "PENDING_APPROVAL":
            raise InvariantError("新客户尚未完成准入核准，请先执行核准激活", code="CUSTOMER_NOT_APPROVED")
        limit = _q2(new_credit_limit)
        if limit <= _ZERO:
            raise InvariantError("信用额度必须大于零", code="CREDIT_LIMIT_INVALID")
        cust.credit_limit = limit
        return {
            "客户编号": cust.id,
            "已核定生效信用额度（元）": str(cust.credit_limit),
            "授信状态": _state_zh(SdCustomer, cust.status),
            "管控说明": "主数据额度调整已留痕，既有冻结订单与冻结客户须经独立审批解冻",
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def authorize_third_party_payer(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, ""), field(description="买方客户")],
        authorized_payer_name: Annotated[str, field(description="书面授权代付户名")],
    ) -> dict[str, Any]:
        """发布关联方代付授权：受控登记书面代付授权户名，供收款核销岗校验。"""
        cust = tx.require(SdCustomer, customer_id)
        payer = authorized_payer_name.strip()
        if not payer:
            raise InvariantError("代付授权户名不能为空", code="PAYER_NAME_REQUIRED")
        cust.third_party_payer_auth = payer
        return {
            "客户编号": cust.id,
            "书面关联方代付授权户名": cust.third_party_payer_auth,
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def update_overdue_days(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, ""), field(description="买方客户")],
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="适用内控政策")],
        overdue_days: Annotated[int, field(description="最长应收逾期天数")],
        auditor_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="触发冻结抄送稽核人",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """更新客户应收逾期天数：超政策红线自动触发信用冻结并定向预警稽核终端。"""
        cust = tx.require(SdCustomer, customer_id)
        pol = tx.require(SdControlPolicy, policy_id)
        if overdue_days < 0:
            raise InvariantError("逾期天数不得为负数", code="OVERDUE_DAYS_INVALID")
        cust.overdue_days = overdue_days
        auto_frozen = False
        alert_id = ""
        if cust.status == "ACTIVE" and overdue_days > pol.overdue_freeze_days:
            cust.status = "CREDIT_FROZEN"
            cust.freeze_reason = f"应收逾期 {overdue_days} 天，超过政策红线 {pol.overdue_freeze_days} 天自动信用冻结"
            auto_frozen = True
            target_auditor = auditor_actor_id.strip() or "organ:auditor_sun"
            alert = SdControlAlertWorkItem(
                item_id=tx.generate_id(SdControlAlertWorkItem),
                customer_name=cust.customer_name,
                alert_title=f"{cust.id}·逾期自动冻结预警",
                ref_doc_id=cust.id,
                customer_id=cust.id,
                alert_type="CUSTOMER_FREEZE",
                detail_note=cust.freeze_reason,
                from_role=tx.actor.role,
                reply_role="SdComplianceRole",
                to_target="AuditTerminal",
                assignee_actor_id=target_auditor,
                operation="内控合规预警阅知",
                summary=f"【客户逾期自动冻结】{cust.customer_name}（逾期 {overdue_days} 天）",
                payload={"客户编号": cust.id, "客户名称": cust.customer_name, "逾期天数": overdue_days, "冻结原因": cust.freeze_reason},
            )
            tx.add(alert)
            alert_id = alert.item_id
        out: dict[str, Any] = {
            "客户编号": cust.id,
            "最长应收逾期天数": cust.overdue_days,
            "授信状态": _state_zh(SdCustomer, cust.status),
            "是否自动触发冻结": "是" if auto_frozen else "否",
        }
        if alert_id:
            out["稽核预警单号"] = alert_id
        return out

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def freeze_customer_credit(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.where(SdCustomer, status="ACTIVE", price_field="credit_limit"), field(description="正常授信中客户")],
        reason: Annotated[str, field(description="信用冻结原因")],
        auditor_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="定向抄送稽核人",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """执行客户信用冻结禁入：阻断新单录入并定向抄送内控稽核终端。"""
        cust = tx.require(SdCustomer, customer_id)
        if cust.status != "ACTIVE":
            raise InvariantError("仅正常授信中的客户可执行冻结", code="CUSTOMER_NOT_ACTIVE")
        r = reason.strip()
        if not r:
            raise InvariantError("信用冻结必须填写具体理由", code="FREEZE_REASON_REQUIRED")
        cust.status = "CREDIT_FROZEN"
        cust.freeze_reason = r
        target_auditor = auditor_actor_id.strip() or "organ:auditor_sun"
        alert = SdControlAlertWorkItem(
            item_id=tx.generate_id(SdControlAlertWorkItem),
            customer_name=cust.customer_name,
            alert_title=f"{cust.id}·客户信用冻结预警",
            ref_doc_id=cust.id,
            customer_id=cust.id,
            alert_type="CUSTOMER_FREEZE",
            detail_note=f"内控冻结客户「{cust.customer_name}」：{r}",
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="AuditTerminal",
            assignee_actor_id=target_auditor,
            operation="内控合规预警阅知",
            summary=f"【客户信用冻结】{cust.customer_name} · {r[:30]}",
            payload={"客户编号": cust.id, "客户名称": cust.customer_name, "冻结理由": r},
        )
        tx.add(alert)
        return {
            "客户编号": cust.id,
            "授信状态": _state_zh(SdCustomer, cust.status),
            "稽核预警单号": alert.item_id,
            "指定稽核人": _actor_zh(target_auditor),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def unfreeze_customer_credit(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.where(SdCustomer, status="CREDIT_FROZEN", price_field="credit_limit"), field(description="信用冻结中客户")],
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="适用内控政策")],
        reason: Annotated[str, field(description="核查解冻依据说明")],
    ) -> dict[str, Any]:
        """核准客户信用解冻：须确认逾期已消除且填写依据，主数据专员无权自解。"""
        cust = tx.require(SdCustomer, customer_id)
        pol = tx.require(SdControlPolicy, policy_id)
        if cust.status != "CREDIT_FROZEN":
            raise InvariantError("仅信用冻结状态的客户可办理解冻", code="CUSTOMER_NOT_FROZEN")
        if cust.overdue_days > pol.overdue_freeze_days:
            raise InvariantError(
                f"客户当前仍有 {cust.overdue_days} 天超期应收未清（红线 {pol.overdue_freeze_days} 天），禁止解冻",
                code="UNFREEZE_OVERDUE_BLOCKED",
            )
        r = reason.strip()
        if not r:
            raise InvariantError("解冻客户必须填写核查依据", code="UNFREEZE_REASON_REQUIRED")
        cust.status = "ACTIVE"
        cust.freeze_reason = f"已核准解冻：{r}"
        return {
            "客户编号": cust.id,
            "授信状态": _state_zh(SdCustomer, cust.status),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def deactivate_customer(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, ""), field(description="待停用客户档案")],
        reason: Annotated[str, field(default="客户停止合作且往来账款已清零", description="停用原因")] = "客户停止合作且往来账款已清零",
    ) -> dict[str, Any]:
        """停用客户主档：强制校验三栏信用敞口与待退货款全部清零后方可停用。"""
        cust = tx.require(SdCustomer, customer_id)
        if cust.status == "INACTIVE":
            raise InvariantError("该客户已处于停用状态", code="CUSTOMER_ALREADY_INACTIVE")
        total_exp = _q2(cust.unbilled_exposure + cust.billed_exposure + cust.committed_order_exposure)
        if total_exp > _ZERO or cust.refund_payable_balance > _ZERO:
            raise InvariantError(
                f"客户仍存在未清信用敞口 {total_exp:.2f} 元或待退货款 {cust.refund_payable_balance:.2f} 元，严禁停用客户档案",
                code="DEACTIVATE_WITH_OPEN_EXPOSURE",
            )
        cust.status = "INACTIVE"
        cust.freeze_reason = f"已停用：{reason.strip()}"
        return {
            "客户编号": cust.id,
            "授信状态": _state_zh(SdCustomer, cust.status),
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def create_product(
        self,
        tx: TxContext,
        *,
        sku_code: Annotated[str, field(description="商品物料编码（如 HP-200）")],
        product_name: Annotated[str, field(description="商品名称")],
        list_price: Annotated[Decimal, field(description="目录含税单价（元）")],
        floor_price: Annotated[Decimal, field(description="最低售价保护线（自动脱敏）")],
        unit_cost: Annotated[Decimal, field(description="单位标准成本（自动脱敏）")],
        initial_stock: Annotated[int, field(description="期初在库数量")],
        unit_name: Annotated[str, field(default="台", description="计量单位")] = "台",
        tax_rate: Annotated[Decimal, field(default=Decimal("0.13"), description="增值税税率")] = Decimal("0.13"),
    ) -> dict[str, Any]:
        """建立商品主档与库存：录入目录价、脱敏底价成本与期初在库数量。"""
        code = sku_code.strip()
        name = product_name.strip()
        if not code or not name:
            raise InvariantError("商品编码与商品名称不能为空", code="PRODUCT_INPUT_REQUIRED")
        if any(p.sku_code == code for p in tx.query(SdProduct)):
            raise InvariantError(f"商品编码「{code}」已存在，禁止重复建档", code="DUPLICATE_SKU_CODE")
        if initial_stock < 0:
            raise InvariantError("期初库存数量不得为负数", code="NEGATIVE_INVENTORY")
        org = str(tx.actor.rls_tags.get("sales_org") or DEFAULT_SALES_ORG)
        prod = SdProduct(
            sales_org=org,
            sku_code=code,
            product_name=name,
            unit_name=unit_name.strip() or "台",
            list_price=_q2(list_price),
            tax_rate=Decimal(str(tax_rate)),
            pricing_secret_envelope=_pack_pricing_secret(code, _q2(floor_price), _q2(unit_cost)),
            on_hand_qty=initial_stock,
            reserved_atp_qty=0,
            quality_hold_qty=0,
        )
        tx.add(prod)
        return {
            "商品编号": prod.id,
            "商品物料编码": prod.sku_code,
            "商品名称": prod.product_name,
            "当前在库数量": prod.on_hand_qty,
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def replenish_stock(
        self,
        tx: TxContext,
        *,
        product_id: Annotated[Ref.with_price(SdProduct, "list_price"), field(description="待补货商品")],
        qty: Annotated[int, field(description="补货入库数量")],
    ) -> dict[str, Any]:
        """登记商品补货入库：增加在库实物与可承诺可用量。"""
        prod = tx.require(SdProduct, product_id)
        if qty <= 0:
            raise InvariantError("补货入库数量必须大于零", code="REPLENISH_QTY_INVALID")
        prod.on_hand_qty += qty
        available = prod.on_hand_qty - prod.reserved_atp_qty - prod.quality_hold_qty
        return {
            "商品编号": prod.id,
            "当前在库数量": prod.on_hand_qty,
            "当前可用数量": available,
        }

    @op(readonly=False, roles=("SdStewardRole", "admin"))
    def release_quality_hold(
        self,
        tx: TxContext,
        *,
        product_id: Annotated[Ref.with_price(SdProduct, "list_price"), field(description="质量隔离商品")],
        release_qty: Annotated[int, field(description="复检合格释放数量")],
        scrap_qty: Annotated[int, field(default=0, description="复检报废核销数量")] = 0,
    ) -> dict[str, Any]:
        """处置质量隔离库存：合格部分释放回可用量，报废部分扣减在库实物。"""
        prod = tx.require(SdProduct, product_id)
        if release_qty < 0 or scrap_qty < 0 or (release_qty + scrap_qty) <= 0:
            raise InvariantError("释放与报废数量必须非负且合计大于零", code="QH_DISPOSE_INVALID")
        if release_qty + scrap_qty > prod.quality_hold_qty:
            raise InvariantError("处置数量超过当前质量隔离库存总量", code="QH_INSUFFICIENT")
        prod.quality_hold_qty -= release_qty + scrap_qty
        prod.on_hand_qty -= scrap_qty
        available = prod.on_hand_qty - prod.reserved_atp_qty - prod.quality_hold_qty
        return {
            "商品编号": prod.id,
            "剩余质量隔离数量": prod.quality_hold_qty,
            "当前在库数量": prod.on_hand_qty,
            "当前可用数量": available,
        }

    # -----------------------------------------------------------------
    # 8.2 销售订单、信用与破价冻结、外部审批待办
    # -----------------------------------------------------------------
    @op(readonly=False, roles=("SdSalesRepRole", "admin"))
    def create_sales_order(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="适用内控政策")],
        customer_id: Annotated[Ref.where(SdCustomer, status="ACTIVE", price_field="credit_limit"), field(description="正常授信客户")],
        product_id: Annotated[Ref.with_price(SdProduct, "list_price"), field(description="订购商品")],
        ordered_qty: Annotated[int, field(description="订购数量")],
        unit_price: Annotated[Decimal, field(description="合同含税单价（元）")],
        customer_note: Annotated[str, field(default="按标准商务条款交付", description="对客订单备注（严禁夹带成本底价）")] = "按标准商务条款交付",
        approver_actor_id: Annotated[
            str,
            field(
                default="organ:credit_li",
                choice_labels=_APPROVER_CHOICE_LABELS,
                description="触发冻结定向审批人",
            ),
        ] = "organ:credit_li",
    ) -> dict[str, Any]:
        """录入销售订单：单事务原子核验信用敞口、定价底线与可用量，违规强制冻结派审。"""
        pol = tx.require(SdControlPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("所选内控政策已废止，禁止用于录单", code="POLICY_NOT_ACTIVE")
        cust = tx.require(SdCustomer, customer_id)
        if cust.status != "ACTIVE":
            raise InvariantError(f"客户「{cust.customer_name}」当前状态为冻结或未激活，禁止录入新订单", code="CUSTOMER_CREDIT_FROZEN")
        if cust.overdue_days > pol.overdue_freeze_days:
            raise InvariantError(
                f"客户「{cust.customer_name}」已逾期 {cust.overdue_days} 天（超过政策红线 {pol.overdue_freeze_days} 天），禁止录入新订单",
                code="CUSTOMER_OVERDUE_BLOCKED",
            )
        if _contains_sensitive_leak(customer_note):
            raise InvariantError(
                "对客订单备注包含成本、底价或毛利率等商业机密敏感词，已被保密红线拦截",
                code="SENSITIVE_LEAK_BLOCKED",
            )
        prod = tx.require(SdProduct, product_id)
        if ordered_qty <= 0:
            raise InvariantError("订单数量必须大于零", code="ORDER_QTY_INVALID")
        price = _q2(unit_price)
        if price <= _ZERO:
            raise InvariantError("合同单价必须大于零", code="ORDER_PRICE_INVALID")

        total_amount = _q2(price * ordered_qty)
        if price < prod.list_price:
            discount_pct = _q2(((prod.list_price - price) / prod.list_price) * _HUNDRED)
        else:
            discount_pct = _ZERO

        current_exposure = _q2(cust.unbilled_exposure + cust.billed_exposure + cust.committed_order_exposure)
        projected_exposure = _q2(current_exposure + total_amount)
        over_limit = _q2(projected_exposure - cust.credit_limit) if projected_exposure > cust.credit_limit else _ZERO

        floor_price, unit_cost = _unpack_pricing_secret(prod.pricing_secret_envelope)
        credit_frozen = over_limit > _ZERO
        price_frozen = (price < floor_price) or (discount_pct > pol.max_self_discount_pct)
        requires_dual_sign = discount_pct > pol.dual_sign_discount_pct
        warning_band = (projected_exposure * _HUNDRED) >= (cust.credit_limit * pol.credit_warning_pct)

        org = str(tx.actor.rls_tags.get("sales_org") or cust.sales_org or DEFAULT_SALES_ORG)
        internal_note = (
            f"AUDIT_SECRET::{prod.sku_code}::LIST={prod.list_price}::DEAL={price}::"
            f"FLOOR={floor_price}::COST={unit_cost}::EXP={current_exposure}"
        )

        if not credit_frozen and not price_frozen:
            available_atp = prod.on_hand_qty - prod.reserved_atp_qty - prod.quality_hold_qty
            if available_atp < ordered_qty:
                raise InvariantError(
                    f"商品「{prod.product_name}」当前可售库存仅 {available_atp} {prod.unit_name}，不足以承诺 {ordered_qty}，严禁超卖",
                    code="INSUFFICIENT_ATP",
                )
            prod.reserved_atp_qty += ordered_qty
            cust.committed_order_exposure = _q2(cust.committed_order_exposure + total_amount)
            order = SdSalesOrder(
                customer_name=cust.customer_name,
                order_title=_format_order_title(prod.product_name, ordered_qty, prod.unit_name, "RELEASED"),
                sales_org=org,
                policy_id=pol.id,
                customer_id=cust.id,
                product_id=prod.id,
                created_by_actor=tx.actor.actor_id,
                ordered_qty=ordered_qty,
                approved_qty=ordered_qty,
                unit_price=price,
                discount_pct=discount_pct,
                total_amount=total_amount,
                approved_amount=total_amount,
                atp_locked_qty=ordered_qty,
                deliverable=True,
                credit_frozen=False,
                price_frozen=False,
                requires_dual_sign=False,
                freeze_reason="信用与定价校验通过，已自动锁定库存可用量放行" + ("（敞口已进入预警带）" if warning_band else ""),
                customer_note=customer_note.strip(),
                internal_audit_note=internal_note,
                created_at=_as_utc(tx.now),
                status="RELEASED",
            )
            tx.add(order)
            return {
                "销售订单号": order.id,
                "订单状态": _state_zh(SdSalesOrder, order.status),
                "订单含税总额（元）": str(order.total_amount),
                "锁定可用量": order.atp_locked_qty,
                "敞口预警提示": "已进入信用预警带" if warning_band else "正常",
            }

        reasons: list[str] = []
        if credit_frozen:
            reasons.append(f"超信用额度 {over_limit:.2f} 元")
        if price_frozen:
            reasons.append(f"破价折扣 {discount_pct:.2f}%（需审批放行）")
        if credit_frozen and price_frozen:
            freeze_type = "CREDIT_AND_PRICE"
            freeze_type_zh = "信用超限兼破价"
        elif credit_frozen:
            freeze_type = "CREDIT_LIMIT"
            freeze_type_zh = "信用超限冻结"
        else:
            freeze_type = "PRICE_FLOOR"
            freeze_type_zh = "破价折扣冻结"

        target_assignee = approver_actor_id.strip() or ("organ:director_wang" if requires_dual_sign else "organ:credit_li")
        if target_assignee == tx.actor.actor_id:
            raise InvariantError("严禁将冻结订单定向派发给制单销售员本人审批，违反职责分离红线", code="SOD_SELF_APPROVE")
        if requires_dual_sign and target_assignee == "organ:credit_li":
            target_assignee = "organ:director_wang"

        order = SdSalesOrder(
            customer_name=cust.customer_name,
            order_title=_format_order_title(prod.product_name, ordered_qty, prod.unit_name, "FROZEN"),
            sales_org=org,
            policy_id=pol.id,
            customer_id=cust.id,
            product_id=prod.id,
            created_by_actor=tx.actor.actor_id,
            ordered_qty=ordered_qty,
            approved_qty=0,
            unit_price=price,
            discount_pct=discount_pct,
            total_amount=total_amount,
            approved_amount=_ZERO,
            atp_locked_qty=0,
            deliverable=False,
            credit_frozen=credit_frozen,
            price_frozen=price_frozen,
            requires_dual_sign=requires_dual_sign,
            freeze_reason="；".join(reasons),
            customer_note=customer_note.strip(),
            internal_audit_note=internal_note,
            created_at=_as_utc(tx.now),
            status="FROZEN",
        )
        tx.add(order)

        wi = SdOrderApprovalWorkItem(
            item_id=tx.generate_id(SdOrderApprovalWorkItem),
            customer_name=cust.customer_name,
            approval_title=f"{order.id}·{freeze_type_zh}",
            order_id=order.id,
            customer_id=cust.id,
            order_creator_actor=tx.actor.actor_id,
            freeze_type=freeze_type,
            requested_amount=total_amount,
            over_limit_amount=over_limit,
            discount_pct=discount_pct,
            escalation_level=0,
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="CreditApprovalTerminal",
            assignee_actor_id=target_assignee,
            operation="审批冻结销售订单",
            summary=f"【冻结订单审批】{order.id} · {cust.customer_name} · {total_amount:,.2f} 元（{'；'.join(reasons)}）",
            payload={
                "订单编号": order.id,
                "客户名称": cust.customer_name,
                "商品名称": prod.product_name,
                "订购数量": ordered_qty,
                "申请总额（元）": str(total_amount),
                "当前客户总敞口（元）": str(current_exposure),
                "核定信用额度（元）": str(cust.credit_limit),
                "超限金额（元）": str(over_limit),
                "折扣幅度（%）": str(discount_pct),
                "冻结原因": "；".join(reasons),
            },
        )
        tx.add(wi)
        return {
            "销售订单号": order.id,
            "订单状态": _state_zh(SdSalesOrder, order.status),
            "冻结原因": order.freeze_reason,
            "审批待办号": wi.item_id,
            "指派审批人": _actor_zh(target_assignee),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def escalate_approval_work_item(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.where(SdOrderApprovalWorkItem, status="OPEN", price_field="requested_amount"), field(description="超时待审批工单")],
        new_assignee_actor_id: Annotated[
            str,
            field(
                default="organ:director_wang",
                choice_labels=_APPROVER_CHOICE_LABELS,
                description="改派目标审批人",
            ),
        ] = "organ:director_wang",
        reason: Annotated[str, field(default="原审批人超时未响应，按派遣链自动升级改派", description="改派说明")] = "原审批人超时未响应，按派遣链自动升级改派",
    ) -> dict[str, Any]:
        """审批超时升级改派：保留原待办留痕并生成新审批待办，改派级数不超过 2 级。"""
        old = tx.require(SdOrderApprovalWorkItem, item_id)
        if old.status not in ("OPEN", "IN_PROGRESS"):
            raise InvariantError("仅待处理或处理中的审批待办可升级改派", code="ESCALATE_NOT_OPEN")
        if old.escalation_level >= 2:
            raise InvariantError("该冻结订单已达 2 级最高改派上限，禁止继续自动改派", code="MAX_ESCALATION_REACHED")
        target = new_assignee_actor_id.strip()
        if not target or target == old.assignee_actor_id:
            raise InvariantError("改派目标审批人不能为空且不得与原审批人相同", code="ESCALATE_ASSIGNEE_INVALID")
        if target == old.order_creator_actor:
            raise InvariantError("严禁将冻结订单改派给原制单销售员本人审批", code="SOD_SELF_APPROVE")
        target_zh = _actor_zh(target)
        old.status = "CANCELLED"
        old.decision_comment = f"【超时改派至 {target_zh}】{reason.strip()}"
        new_wi = SdOrderApprovalWorkItem(
            item_id=tx.generate_id(SdOrderApprovalWorkItem),
            customer_name=old.customer_name,
            approval_title=f"{old.order_id}·第{old.escalation_level + 1}级改派",
            order_id=old.order_id,
            customer_id=old.customer_id,
            order_creator_actor=old.order_creator_actor,
            freeze_type=old.freeze_type,
            requested_amount=old.requested_amount,
            over_limit_amount=old.over_limit_amount,
            discount_pct=old.discount_pct,
            escalation_level=old.escalation_level + 1,
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="CreditApprovalTerminal",
            assignee_actor_id=target,
            operation="审批冻结销售订单",
            summary=f"【第{old.escalation_level + 1}级超时改派】{old.summary}",
            payload=dict(old.payload) if isinstance(old.payload, dict) else {"订单编号": old.order_id},
        )
        tx.add(new_wi)
        return {
            "原审批待办号": old.item_id,
            "新审批待办号": new_wi.item_id,
            "改派级别": new_wi.escalation_level,
            "新指派审批人": target_zh,
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def apply_approval_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.with_price(SdOrderApprovalWorkItem, "requested_amount"), field(description="已办结审批待办")],
    ) -> dict[str, Any]:
        """核销外部审批回执：校验职责分离与商业保密，按全额批准、部分批准或驳回处置订单。"""
        wi = tx.require(SdOrderApprovalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("审批待办尚未办结，无法核销回执", code="APPROVAL_NOT_COMPLETED")
        if wi.decision != "PENDING":
            return {
                "审批待办号": wi.item_id,
                "销售订单号": wi.order_id,
                "审批结论": _DECISION_ZH.get(wi.decision, wi.decision),
                "核销状态": "该回执已核销生效（幂等确认）",
            }
        signer = str(wi.claimed_by or wi.assignee_actor_id or "")
        if signer and signer == wi.order_creator_actor:
            raise InvariantError("审批签署人与制单销售员为同一账号，触发职责分离硬拒绝", code="SOD_SELF_APPROVE")

        order = tx.require(SdSalesOrder, wi.order_id)
        cust = tx.require(SdCustomer, order.customer_id)
        prod = tx.require(SdProduct, order.product_id)
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        comment = str(res.get("comment") or wi.resolution or "").strip()
        if _contains_sensitive_leak(comment):
            raise InvariantError("审批签署意见夹带成本或底价敏感信息，违反保密红线", code="SENSITIVE_LEAK_BLOCKED")

        raw_decision = "REJECTED" if wi.status == "REJECTED" else str(res.get("decision") or "APPROVED").upper()
        if raw_decision not in ("APPROVED", "PARTIAL_APPROVED", "REJECTED"):
            raw_decision = "APPROVED"
        decision_zh = _DECISION_ZH.get(raw_decision, raw_decision)

        if order.status != "FROZEN":
            wi.decision = raw_decision
            wi.decision_comment = comment or "订单已不在冻结态，留存审批结果"
            return {
                "审批待办号": wi.item_id,
                "销售订单号": order.id,
                "订单状态": _state_zh(SdSalesOrder, order.status),
                "审批结论": decision_zh,
            }

        if raw_decision == "REJECTED":
            wi.decision = "REJECTED"
            wi.approved_amount = _ZERO
            wi.decision_comment = comment or "外部审批驳回，订单自动撤销"
            order.status = "CANCELLED"
            order.deliverable = False
            order.order_title = _format_order_title(prod.product_name, order.ordered_qty, prod.unit_name, "CANCELLED")
            order.freeze_reason = f"审批驳回：{wi.decision_comment}"
            return {
                "审批待办号": wi.item_id,
                "销售订单号": order.id,
                "订单状态": _state_zh(SdSalesOrder, order.status),
                "审批结论": decision_zh,
            }

        if raw_decision == "PARTIAL_APPROVED":
            req_amt = _q2(res.get("approved_amount") or _ZERO)
            if req_amt <= _ZERO or req_amt >= order.total_amount:
                raise InvariantError("部分批准金额必须大于零且小于原订单总额", code="PARTIAL_APPROVAL_AMOUNT_INVALID")
            target_qty = int(req_amt // order.unit_price)
            if target_qty <= 0:
                raise InvariantError("部分批准金额不足以覆盖至少 1 件商品单价", code="PARTIAL_APPROVAL_QTY_ZERO")
            if target_qty >= order.ordered_qty:
                target_qty = order.ordered_qty - 1
        else:
            target_qty = order.ordered_qty

        available_atp = prod.on_hand_qty - prod.reserved_atp_qty - prod.quality_hold_qty
        if available_atp <= 0:
            wi.decision = raw_decision
            wi.approved_amount = _ZERO
            wi.decision_comment = f"{comment}（审批通过但当前可用库存为 0，维持冻结待补货）"
            order.freeze_reason = "外部审批通过，但挂起期间可用库存已耗尽，维持冻结待补货"
            return {
                "审批待办号": wi.item_id,
                "销售订单号": order.id,
                "订单状态": _state_zh(SdSalesOrder, order.status),
                "审批结论": decision_zh,
                "库存提示": "可用库存不足，维持冻结待补货",
            }

        exec_qty = min(target_qty, available_atp)
        exec_amount = _q2(order.unit_price * exec_qty)
        prod.reserved_atp_qty += exec_qty
        cust.committed_order_exposure = _q2(cust.committed_order_exposure + exec_amount)
        order.approved_qty = exec_qty
        order.approved_amount = exec_amount
        order.atp_locked_qty = exec_qty
        order.status = "RELEASED"
        order.deliverable = True
        order.order_title = _format_order_title(prod.product_name, exec_qty, prod.unit_name, "RELEASED")

        note_parts = [f"审批结论：{decision_zh}，批准执行 {exec_qty} {prod.unit_name}（{exec_amount:.2f} 元）"]
        if exec_qty < target_qty:
            note_parts.append(f"受当前可用库存限制仅锁定 {exec_qty}，缺口 {target_qty - exec_qty}")
        if exec_qty < order.ordered_qty:
            note_parts.append(f"未批余量 {order.ordered_qty - exec_qty} 可按规定拆分子单重走审")
        order.freeze_reason = "；".join(note_parts)

        wi.decision = raw_decision
        wi.approved_amount = exec_amount
        wi.decision_comment = comment or order.freeze_reason
        return {
            "审批待办号": wi.item_id,
            "销售订单号": order.id,
            "订单状态": _state_zh(SdSalesOrder, order.status),
            "审批结论": decision_zh,
            "批准可执行数量": order.approved_qty,
            "批准可执行金额（元）": str(order.approved_amount),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def acknowledge_control_alert_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.with_price(SdControlAlertWorkItem, ""), field(description="已办结内控预警工单")],
    ) -> dict[str, Any]:
        """核销内控稽核回执：记录审计监督终端阅知或退回结论并归档。"""
        wi = tx.require(SdControlAlertWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("该内控预警工单尚未由稽核终端办结，无法核销回执", code="ALERT_NOT_COMPLETED")
        if wi.audit_closed:
            return {
                "预警工单号": wi.item_id,
                "关联业务单号": wi.ref_doc_id,
                "核销状态": "该预警回执已核销归档（幂等确认）",
                "稽核核销结论": wi.audit_note,
            }
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        note = str(res.get("remediation_note") or wi.resolution or "").strip()
        if wi.status == "REJECTED":
            wi.audit_note = f"稽核终端退回补充核查：{note or '需补充材料'}"
        else:
            wi.audit_note = note or "稽核终端已阅知备案"
        wi.audit_closed = True
        return {
            "预警工单号": wi.item_id,
            "关联业务单号": wi.ref_doc_id,
            "工单状态": _state_zh(SdControlAlertWorkItem, wi.status),
            "稽核核销结论": wi.audit_note,
        }

    @op(readonly=False, roles=("SdSalesRepRole", "admin"))
    def split_partial_approved_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.with_price(SdSalesOrder, "total_amount"), field(description="部分批准原订单")],
        approver_actor_id: Annotated[
            str,
            field(
                default="organ:director_wang",
                choice_labels=_APPROVER_CHOICE_LABELS,
                description="子单定向审批人",
            ),
        ] = "organ:director_wang",
    ) -> dict[str, Any]:
        """拆分部分批准余量子单：新子单独立冻结走审，原单严格保留已批准边界。"""
        orig = tx.require(SdSalesOrder, order_id)
        if orig.status not in ("RELEASED", "PARTIAL_DELIVERED", "DELIVERED"):
            raise InvariantError("仅已放行的部分批准订单可拆分余量生成子单", code="SPLIT_STAGE_INVALID")
        remainder = orig.ordered_qty - orig.approved_qty
        if remainder <= 0:
            raise InvariantError("该订单无未获批准余量，无需拆分子单", code="NO_UNAPPROVED_REMAINDER")
        if any(o.parent_order_id == orig.id and o.status != "CANCELLED" for o in tx.query(SdSalesOrder)):
            raise InvariantError("该部分批准订单已拆分过有效余量子单，禁止重复拆分", code="DUPLICATE_SPLIT_ORDER")
        cust = tx.require(SdCustomer, orig.customer_id)
        prod = tx.require(SdProduct, orig.product_id)
        sub_amount = _q2(orig.unit_price * remainder)
        sub = SdSalesOrder(
            customer_name=cust.customer_name,
            order_title=_format_order_title(prod.product_name, remainder, prod.unit_name, "FROZEN"),
            sales_org=orig.sales_org,
            policy_id=orig.policy_id,
            customer_id=orig.customer_id,
            product_id=orig.product_id,
            created_by_actor=tx.actor.actor_id,
            ordered_qty=remainder,
            approved_qty=0,
            unit_price=orig.unit_price,
            discount_pct=orig.discount_pct,
            total_amount=sub_amount,
            approved_amount=_ZERO,
            atp_locked_qty=0,
            deliverable=False,
            credit_frozen=orig.credit_frozen,
            price_frozen=orig.price_frozen,
            requires_dual_sign=orig.requires_dual_sign,
            freeze_reason=f"来源于部分批准母单 {orig.id} 的未放行余量 {remainder} {prod.unit_name}，待补齐款项或复审后放行",
            customer_note=orig.customer_note,
            internal_audit_note=orig.internal_audit_note,
            parent_order_id=orig.id,
            created_at=_as_utc(tx.now),
            status="FROZEN",
        )
        tx.add(sub)
        assignee = approver_actor_id.strip() or "organ:director_wang"
        wi = SdOrderApprovalWorkItem(
            item_id=tx.generate_id(SdOrderApprovalWorkItem),
            customer_name=cust.customer_name,
            approval_title=f"{sub.id}·余量子单复审",
            order_id=sub.id,
            customer_id=cust.id,
            order_creator_actor=tx.actor.actor_id,
            freeze_type="CREDIT_AND_PRICE" if (sub.credit_frozen and sub.price_frozen) else ("CREDIT_LIMIT" if sub.credit_frozen else "PRICE_FLOOR"),
            requested_amount=sub_amount,
            over_limit_amount=_ZERO,
            discount_pct=sub.discount_pct,
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="CreditApprovalTerminal",
            assignee_actor_id=assignee,
            operation="审批冻结销售订单",
            summary=f"【余量子单复审】{sub.id}（母单 {orig.id}）· {cust.customer_name} · {sub_amount:,.2f} 元",
            payload={"子单编号": sub.id, "母单编号": orig.id, "客户名称": cust.customer_name, "余量数量": remainder, "余量金额（元）": str(sub_amount)},
        )
        tx.add(wi)
        return {
            "拆分余量子单号": sub.id,
            "余量数量": remainder,
            "审批待办号": wi.item_id,
            "指派审批人": _actor_zh(assignee),
        }

    @op(readonly=False, roles=("SdSalesRepRole", "admin"))
    def cancel_sales_order(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.with_price(SdSalesOrder, "total_amount"), field(description="未发货销售订单")],
        reason: Annotated[str, field(default="客户取消采购计划", description="撤销原因")] = "客户取消采购计划",
    ) -> dict[str, Any]:
        """撤销未发货销售订单：自动释放锁定可用量与在途承诺敞口，并销项未办结审批待办。"""
        order = tx.require(SdSalesOrder, order_id)
        if order.status not in ("FROZEN", "RELEASED"):
            raise InvariantError("已发货或已撤销订单不可执行撤销", code="CANCEL_STAGE_INVALID")
        active_deliveries = [d for d in tx.query(SdDelivery, order_id=order.id) if d.status != "CANCELLED"]
        if active_deliveries:
            raise InvariantError("该订单已存在有效交货单，请先取消交货单后再撤销订单", code="CANCEL_HAS_DELIVERY")
        prod = tx.require(SdProduct, order.product_id)
        if order.status == "RELEASED":
            cust = tx.require(SdCustomer, order.customer_id)
            prod.reserved_atp_qty -= order.atp_locked_qty
            cust.committed_order_exposure = _q2(cust.committed_order_exposure - order.approved_amount)
            order.atp_locked_qty = 0
        for wi in tx.query(SdOrderApprovalWorkItem, order_id=order.id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.decision = "REJECTED"
                wi.decision_comment = f"销售订单已撤销：{reason.strip()}"
        order.status = "CANCELLED"
        order.deliverable = False
        order.order_title = _format_order_title(prod.product_name, order.ordered_qty, prod.unit_name, "CANCELLED")
        order.freeze_reason = f"已撤销：{reason.strip()}"
        return {
            "销售订单号": order.id,
            "订单状态": _state_zh(SdSalesOrder, order.status),
        }

    # -----------------------------------------------------------------
    # 8.3 交货单、仓库实拣收敛、原子发货过账与客户签收
    # -----------------------------------------------------------------
    @op(readonly=False, roles=("SdFulfillmentRole", "admin"))
    def create_delivery(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(SdSalesOrder, deliverable=True, price_field="total_amount"), field(description="已放行可发货订单")],
        planned_qty: Annotated[int, field(description="计划交货数量")],
    ) -> dict[str, Any]:
        """按已放行订单生成交货单：自动下发仓库拣配指令，严禁对冻结订单或超批准余量建单。"""
        order = tx.require(SdSalesOrder, order_id)
        if order.status not in ("RELEASED", "PARTIAL_DELIVERED"):
            raise InvariantError("仅已放行或部分发货中的销售订单可生成交货单，冻结订单禁止发货", code="ORDER_NOT_RELEASED")
        if planned_qty <= 0:
            raise InvariantError("计划交货数量必须大于零", code="DELIVERY_QTY_INVALID")
        existing = tx.query(SdDelivery, order_id=order.id)
        inflight_qty = sum(
            (d.planned_qty if d.status == "PLANNED" else d.picked_qty)
            for d in existing
            if d.status in ("PLANNED", "PICKED")
        )
        remaining_allowable = order.approved_qty - order.delivered_qty - inflight_qty
        if planned_qty > remaining_allowable:
            raise InvariantError(
                f"本次计划交货 {planned_qty} 超过订单剩余可发批准量 {remaining_allowable}",
                code="DELIVERY_EXCEEDS_APPROVED",
            )
        cust = tx.require(SdCustomer, order.customer_id)
        prod = tx.require(SdProduct, order.product_id)
        dn = SdDelivery(
            customer_name=cust.customer_name,
            delivery_title=f"{prod.product_name[:10]}×{planned_qty}{prod.unit_name}({order.id})",
            sales_org=order.sales_org,
            order_id=order.id,
            customer_id=order.customer_id,
            product_id=order.product_id,
            planned_qty=planned_qty,
            picked_qty=0,
            shortage_qty=0,
            status="PLANNED",
        )
        tx.add(dn)
        tx.emit_service_call(
            WmsFulfillmentApi,
            "dispatch_pick",
            params={
                "delivery_id": dn.id,
                "order_id": order.id,
                "sku_code": prod.sku_code,
                "planned_qty": planned_qty,
            },
            idempotency_key=f"pick-{dn.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "交货单号": dn.id,
            "来源销售订单": order.id,
            "计划交货数量": dn.planned_qty,
            "交货状态": _state_zh(SdDelivery, dn.status),
        }

    @op(readonly=False, roles=("SdFulfillmentRole", "admin"))
    def confirm_wms_pick(
        self,
        tx: TxContext,
        *,
        delivery_id: Annotated[Ref.where(SdDelivery, status="PLANNED", price_field=""), field(description="待拣配交货单")],
        picked_qty: Annotated[int, field(description="仓库实拣数量（不超计划量）")],
        shortage_reason: Annotated[str, field(default="", description="短拣差异原因（短拣必填）")] = "",
        shortage_is_quality_hold: Annotated[bool, field(default=False, description="短拣转质量隔离（不回补可用量）")] = False,
    ) -> dict[str, Any]:
        """登记仓库实拣结果：交货量只可向下收敛，短拣差异自动释放可用量或转入质量隔离。"""
        dn = tx.require(SdDelivery, delivery_id)
        if dn.status != "PLANNED":
            raise InvariantError("仅待拣配状态的交货单可确认仓库实拣", code="PICK_STAGE_INVALID")
        if picked_qty <= 0 or picked_qty > dn.planned_qty:
            raise InvariantError("仓库实拣数量必须大于零且不得超过交货单计划数量", code="PICK_QTY_INVALID")
        shortage = dn.planned_qty - picked_qty
        if shortage > 0 and not shortage_reason.strip():
            raise InvariantError("发生短拣差异时必须填写仓库差异原因留痕", code="SHORTAGE_REASON_REQUIRED")
        prod = tx.require(SdProduct, dn.product_id)
        dn.picked_qty = picked_qty
        dn.shortage_qty = shortage
        dn.shortage_reason = shortage_reason.strip()
        dn.delivery_title = f"{prod.product_name[:10]}×{picked_qty}{prod.unit_name}({dn.order_id})"
        dn.status = "PICKED"

        if shortage > 0:
            order = tx.require(SdSalesOrder, dn.order_id)
            cust = tx.require(SdCustomer, dn.customer_id)
            release_atp = min(shortage, order.atp_locked_qty)
            order.atp_locked_qty -= release_atp
            prod.reserved_atp_qty -= release_atp
            if shortage_is_quality_hold:
                prod.quality_hold_qty += release_atp
            short_amt = _q2(order.unit_price * release_atp)
            order.approved_qty -= release_atp
            order.approved_amount = _q2(order.approved_amount - short_amt)
            cust.committed_order_exposure = _q2(cust.committed_order_exposure - short_amt)

        return {
            "交货单号": dn.id,
            "仓库实拣数量": dn.picked_qty,
            "短拣差异数量": dn.shortage_qty,
            "交货状态": _state_zh(SdDelivery, dn.status),
        }

    @op(readonly=False, roles=("SdFulfillmentRole", "admin"))
    def cancel_delivery(
        self,
        tx: TxContext,
        *,
        delivery_id: Annotated[Ref.where(SdDelivery, status="PLANNED", price_field=""), field(description="待拣配交货单")],
    ) -> dict[str, Any]:
        """取消未拣配交货单：已过账交货单禁止撤销。"""
        dn = tx.require(SdDelivery, delivery_id)
        if dn.status != "PLANNED":
            raise InvariantError("仅待拣配状态的交货单允许取消，已过账交货单不可撤销", code="CANCEL_DELIVERY_INVALID")
        dn.status = "CANCELLED"
        return {
            "交货单号": dn.id,
            "交货状态": _state_zh(SdDelivery, dn.status),
        }

    @op(readonly=False, roles=("SdFulfillmentRole", "admin"))
    def post_goods_issue(
        self,
        tx: TxContext,
        *,
        delivery_id: Annotated[Ref.where(SdDelivery, status="PICKED", price_field=""), field(description="已实拣待过账交货单")],
    ) -> dict[str, Any]:
        """执行原子发货过账：按实拣量扣减在库与预占、结转脱敏成本、登记发出商品敞口并同步仓储与总账。"""
        dn = tx.require(SdDelivery, delivery_id)
        if dn.status != "PICKED":
            raise InvariantError("仅已完成仓库实拣确认的交货单可执行发货过账", code="PGI_NOT_PICKED")
        if tx.query(SdPgiVoucher, delivery_id=dn.id):
            raise InvariantError("该交货单已生成发货过账凭证，严禁重复过账", code="PGI_DUPLICATE")
        order = tx.require(SdSalesOrder, dn.order_id)
        prod = tx.require(SdProduct, dn.product_id)
        cust = tx.require(SdCustomer, dn.customer_id)

        qty = dn.picked_qty
        if qty <= 0:
            raise InvariantError("实拣数量为零，禁止执行发货过账", code="PGI_ZERO_QTY")
        if prod.on_hand_qty < qty or prod.reserved_atp_qty < qty or order.atp_locked_qty < qty:
            raise InvariantError("库存或订单可用量锁定余量不足，阻断发货过账", code="PGI_INVENTORY_MISMATCH")

        _, unit_cost = _unpack_pricing_secret(prod.pricing_secret_envelope)
        gross_val = _q2(order.unit_price * qty)
        cogs_val = _q2(unit_cost * qty)
        now_utc = _as_utc(tx.now)

        prod.on_hand_qty -= qty
        prod.reserved_atp_qty -= qty
        order.atp_locked_qty -= qty
        order.delivered_qty += qty
        if order.delivered_qty >= order.approved_qty:
            order.status = "DELIVERED"
            order.deliverable = False
        else:
            order.status = "PARTIAL_DELIVERED"
            order.deliverable = True
        order.order_title = _format_order_title(prod.product_name, order.approved_qty, prod.unit_name, order.status)

        cust.committed_order_exposure = _q2(cust.committed_order_exposure - gross_val)
        cust.unbilled_exposure = _q2(cust.unbilled_exposure + gross_val)

        dn.status = "PGI_POSTED"
        pgi_id = tx.generate_id(SdPgiVoucher)
        pgi = SdPgiVoucher(
            id=pgi_id,
            customer_name=cust.customer_name,
            voucher_title=f"实发{qty}{prod.unit_name}·{prod.product_name[:10]}",
            sales_org=dn.sales_org,
            delivery_id=dn.id,
            order_id=order.id,
            customer_id=cust.id,
            product_id=prod.id,
            issued_qty=qty,
            billed_qty=0,
            returned_qty=0,
            pre_invoice_returned_qty=0,
            unit_price=order.unit_price,
            unbilled_amount=gross_val,
            cogs_secret_envelope=_pack_cogs_secret(pgi_id, cogs_val),
            posted_at=now_utc,
            fiscal_year=now_utc.year,
        )
        tx.add(pgi)

        tx.emit_service_call(
            WmsFulfillmentApi,
            "post_goods_issue",
            params={
                "pgi_id": pgi.id,
                "delivery_id": dn.id,
                "sku_code": prod.sku_code,
                "issued_qty": qty,
                "cogs_amount": cogs_val,
                "idem_key": f"wms-pgi-{pgi.id}",
            },
            idempotency_key=f"wms-pgi-{pgi.id}",
            dead_letter_role="SdComplianceRole",
        )
        tx.emit_service_call(
            GeneralLedgerApi,
            "post_cogs_unbilled",
            params={
                "pgi_id": pgi.id,
                "customer_id": cust.id,
                "cogs_amount": cogs_val,
                "unbilled_revenue": gross_val,
                "idem_key": f"gl-pgi-{pgi.id}",
            },
            idempotency_key=f"gl-pgi-{pgi.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "发货过账凭证号": pgi.id,
            "交货单号": dn.id,
            "过账实发数量": pgi.issued_qty,
            "发出商品含税总额（元）": str(pgi.unbilled_amount),
            "销售订单状态": _state_zh(SdSalesOrder, order.status),
        }

    @op(readonly=False, roles=("SdFulfillmentRole", "admin"))
    def record_customer_signoff(
        self,
        tx: TxContext,
        *,
        delivery_id: Annotated[Ref.where(SdDelivery, status="PGI_POSTED", price_field=""), field(description="已发货过账交货单")],
        waybill_no: Annotated[str, field(description="承运运单号")],
        receipt_no: Annotated[str, field(description="客户签收单号")],
        signed_qty: Annotated[int, field(description="客户实签数量（不超实发量）")],
        signed_at: Annotated[datetime | None, field(default=None, description="客户签收时间（留空默认当前）")] = None,
    ) -> dict[str, Any]:
        """登记客户物流签收：回填运单号与签收单号，确认控制权转移终局事实并起算合同异议期。"""
        dn = tx.require(SdDelivery, delivery_id)
        if dn.status != "PGI_POSTED":
            raise InvariantError("仅已发货过账的交货单可登记客户签收", code="SIGNOFF_STAGE_INVALID")
        wb = waybill_no.strip()
        rc = receipt_no.strip()
        if not wb or not rc:
            raise InvariantError("运单号与客户签收单号均为必填终局凭证", code="SIGNOFF_VOUCHER_REQUIRED")
        if signed_qty <= 0 or signed_qty > dn.picked_qty:
            raise InvariantError("客户签收数量必须大于零且不得超过发货过账实发量", code="SIGNOFF_QTY_INVALID")
        dn.waybill_no = wb
        dn.receipt_no = rc
        dn.signed_qty = signed_qty
        dn.signed_at = _as_utc(signed_at) if signed_at is not None else _as_utc(tx.now)
        dn.status = "SIGNED"
        return {
            "交货单号": dn.id,
            "承运运单号": dn.waybill_no,
            "客户签收单号": dn.receipt_no,
            "客户实签数量": dn.signed_qty,
            "交货状态": _state_zh(SdDelivery, dn.status),
        }

    # -----------------------------------------------------------------
    # 8.4 销售蓝字开票、税控悬挂对账、退货质检分流与红字贷项
    # -----------------------------------------------------------------
    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def create_invoice(
        self,
        tx: TxContext,
        *,
        pgi_id: Annotated[Ref.with_price(SdPgiVoucher, "unbilled_amount"), field(description="已过账发货凭证")],
        invoice_qty: Annotated[int, field(description="本次开票数量（不超可开票量）")],
    ) -> dict[str, Any]:
        """按发货凭证开具蓝票：实现发出商品至应收账款等额迁移，严防超发与重复开票。"""
        pgi = tx.require(SdPgiVoucher, pgi_id)
        suspended = [
            inv
            for inv in tx.query(SdInvoice, delivery_id=pgi.delivery_id)
            if inv.status == "SUSPENDED_RECONCILE"
        ]
        if suspended:
            raise InvariantError(
                f"交货单 {pgi.delivery_id} 存在待税控对账悬挂发票 {suspended[0].id}，严禁重复提交开票",
                code="BILL_DUP_SUSPENDED",
            )
        if invoice_qty <= 0:
            raise InvariantError("开票数量必须大于零", code="BILL_QTY_INVALID")
        billable = pgi.issued_qty - pgi.billed_qty - pgi.pre_invoice_returned_qty
        if invoice_qty > billable:
            raise InvariantError(
                f"本次申请开票 {invoice_qty} 超过发货凭证剩余可开票数量 {billable}，严禁超发货开票",
                code="BILL_QTY_EXCEEDS_PGI",
            )
        prod = tx.require(SdProduct, pgi.product_id)
        cust = tx.require(SdCustomer, pgi.customer_id)
        gross_amount = _q2(pgi.unit_price * invoice_qty)
        net_amount = _q2(gross_amount / (Decimal("1.00") + prod.tax_rate))
        tax_amount = _q2(gross_amount - net_amount)
        now_utc = _as_utc(tx.now)

        pgi.billed_qty += invoice_qty
        cust.unbilled_exposure = _q2(cust.unbilled_exposure - gross_amount)
        cust.billed_exposure = _q2(cust.billed_exposure + gross_amount)

        inv = SdInvoice(
            customer_name=cust.customer_name,
            invoice_title=f"{prod.product_name[:10]}×{invoice_qty}{prod.unit_name}({pgi.id})",
            sales_org=pgi.sales_org,
            pgi_id=pgi.id,
            delivery_id=pgi.delivery_id,
            customer_id=cust.id,
            invoiced_qty=invoice_qty,
            unit_price=pgi.unit_price,
            net_amount=net_amount,
            tax_amount=tax_amount,
            gross_amount=gross_amount,
            allocatable=True,
            creditable=True,
            issued_at=now_utc,
            fiscal_year=now_utc.year,
            status="ISSUED",
        )
        tx.add(inv)

        tx.emit_service_call(
            TaxInvoiceApi,
            "issue_blue_invoice",
            params={
                "invoice_id": inv.id,
                "delivery_id": pgi.delivery_id,
                "customer_id": cust.id,
                "qty": invoice_qty,
                "net_amount": net_amount,
                "tax_amount": tax_amount,
                "gross_amount": gross_amount,
                "idem_key": f"tax-inv-{inv.id}",
            },
            idempotency_key=f"tax-inv-{inv.id}",
            dead_letter_role="SdComplianceRole",
        )
        tx.emit_service_call(
            GeneralLedgerApi,
            "post_revenue_receivable",
            params={
                "invoice_id": inv.id,
                "customer_id": cust.id,
                "net_revenue": net_amount,
                "output_tax": tax_amount,
                "gross_amount": gross_amount,
                "idem_key": f"gl-inv-{inv.id}",
            },
            idempotency_key=f"gl-inv-{inv.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "蓝字发票号": inv.id,
            "发票状态": _state_zh(SdInvoice, inv.status),
            "开票数量": inv.invoiced_qty,
            "价税合计总额（元）": str(inv.gross_amount),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"), ui_hidden=True)
    def register_tax_timeout_suspension(
        self,
        tx: TxContext,
        *,
        pgi_id: Annotated[Ref.with_price(SdPgiVoucher, "unbilled_amount"), field(description="已过账发货凭证")],
        invoice_qty: Annotated[int, field(description="悬挂开票数量")],
    ) -> dict[str, Any]:
        """登记税控通道超时悬挂单：仅由税控异常通道登记待对账悬挂态，防重复提交。"""
        pgi = tx.require(SdPgiVoucher, pgi_id)
        suspended = [
            inv
            for inv in tx.query(SdInvoice, delivery_id=pgi.delivery_id)
            if inv.status == "SUSPENDED_RECONCILE"
        ]
        if suspended:
            raise InvariantError(
                f"交货单 {pgi.delivery_id} 已存在待税控对账悬挂发票 {suspended[0].id}，严禁重复登记",
                code="BILL_DUP_SUSPENDED",
            )
        if invoice_qty <= 0:
            raise InvariantError("开票数量必须大于零", code="BILL_QTY_INVALID")
        billable = pgi.issued_qty - pgi.billed_qty - pgi.pre_invoice_returned_qty
        if invoice_qty > billable:
            raise InvariantError(
                f"本次申请开票 {invoice_qty} 超过发货凭证剩余可开票数量 {billable}，严禁超发货开票",
                code="BILL_QTY_EXCEEDS_PGI",
            )
        prod = tx.require(SdProduct, pgi.product_id)
        cust = tx.require(SdCustomer, pgi.customer_id)
        gross_amount = _q2(pgi.unit_price * invoice_qty)
        net_amount = _q2(gross_amount / (Decimal("1.00") + prod.tax_rate))
        tax_amount = _q2(gross_amount - net_amount)
        now_utc = _as_utc(tx.now)

        inv = SdInvoice(
            customer_name=cust.customer_name,
            invoice_title=f"[待对账]{prod.product_name[:8]}×{invoice_qty}{prod.unit_name}({pgi.id})",
            sales_org=pgi.sales_org,
            pgi_id=pgi.id,
            delivery_id=pgi.delivery_id,
            customer_id=cust.id,
            invoiced_qty=invoice_qty,
            unit_price=pgi.unit_price,
            net_amount=net_amount,
            tax_amount=tax_amount,
            gross_amount=gross_amount,
            allocatable=False,
            creditable=False,
            issued_at=now_utc,
            fiscal_year=now_utc.year,
            status="SUSPENDED_RECONCILE",
        )
        tx.add(inv)
        return {
            "蓝字发票号": inv.id,
            "发票状态": _state_zh(SdInvoice, inv.status),
            "价税合计总额（元）": str(inv.gross_amount),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def reconcile_suspended_invoice(
        self,
        tx: TxContext,
        *,
        invoice_id: Annotated[Ref.where(SdInvoice, status="SUSPENDED_RECONCILE", price_field="gross_amount"), field(description="待税控对账悬挂发票")],
        tax_confirmed: Annotated[bool, field(description="税控确认开票成功")] = True,
    ) -> dict[str, Any]:
        """终结税控对账悬挂发票：确认成功则正式转入应收并补记总账，未开具则对账作废释放开票资格。"""
        inv = tx.require(SdInvoice, invoice_id)
        if inv.status != "SUSPENDED_RECONCILE":
            raise InvariantError("仅待税控对账悬挂态发票可执行对账终结", code="RECONCILE_NOT_SUSPENDED")
        if not tax_confirmed:
            inv.status = "VOIDED"
            inv.allocatable = False
            inv.creditable = False
            return {
                "蓝字发票号": inv.id,
                "发票状态": _state_zh(SdInvoice, inv.status),
            }
        pgi = tx.require(SdPgiVoucher, inv.pgi_id)
        prod = tx.require(SdProduct, pgi.product_id)
        cust = tx.require(SdCustomer, inv.customer_id)
        billable = pgi.issued_qty - pgi.billed_qty - pgi.pre_invoice_returned_qty
        if inv.invoiced_qty > billable:
            raise InvariantError("对账确认数量超过发货凭证剩余可开票数量", code="BILL_QTY_EXCEEDS_PGI")
        pgi.billed_qty += inv.invoiced_qty
        cust.unbilled_exposure = _q2(cust.unbilled_exposure - inv.gross_amount)
        cust.billed_exposure = _q2(cust.billed_exposure + inv.gross_amount)
        inv.status = "ISSUED"
        inv.allocatable = True
        inv.creditable = True
        inv.invoice_title = f"{prod.product_name[:10]}×{inv.invoiced_qty}{prod.unit_name}({pgi.id})"
        tx.emit_service_call(
            TaxInvoiceApi,
            "issue_blue_invoice",
            params={
                "invoice_id": inv.id,
                "delivery_id": inv.delivery_id,
                "customer_id": cust.id,
                "qty": inv.invoiced_qty,
                "net_amount": inv.net_amount,
                "tax_amount": inv.tax_amount,
                "gross_amount": inv.gross_amount,
                "idem_key": f"tax-inv-{inv.id}",
            },
            idempotency_key=f"tax-inv-{inv.id}",
            dead_letter_role="SdComplianceRole",
        )
        tx.emit_service_call(
            GeneralLedgerApi,
            "post_revenue_receivable",
            params={
                "invoice_id": inv.id,
                "customer_id": cust.id,
                "net_revenue": inv.net_amount,
                "output_tax": inv.tax_amount,
                "gross_amount": inv.gross_amount,
                "idem_key": f"gl-inv-{inv.id}",
            },
            idempotency_key=f"gl-inv-{inv.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "蓝字发票号": inv.id,
            "发票状态": _state_zh(SdInvoice, inv.status),
            "价税合计总额（元）": str(inv.gross_amount),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def close_cleared_invoice(
        self,
        tx: TxContext,
        *,
        invoice_id: Annotated[Ref.where(SdInvoice, status="CLEARED", price_field="gross_amount"), field(description="已全额结清蓝字发票")],
    ) -> dict[str, Any]:
        """期末结清归档蓝字发票：确认全额收款或红冲结清后归档锁账。"""
        inv = tx.require(SdInvoice, invoice_id)
        if inv.status != "CLEARED":
            raise InvariantError("仅已全额结清状态的发票可办理归档", code="CLOSE_INVOICE_NOT_CLEARED")
        inv.status = "CLOSED"
        inv.allocatable = False
        inv.creditable = False
        return {
            "蓝字发票号": inv.id,
            "发票状态": _state_zh(SdInvoice, inv.status),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def create_return_order(
        self,
        tx: TxContext,
        *,
        pgi_id: Annotated[Ref.with_price(SdPgiVoucher, "unbilled_amount"), field(description="原发货过账凭证")],
        return_qty: Annotated[int, field(description="授权退货数量（不超可退余量）")],
        reason: Annotated[str, field(description="退货原因说明")],
    ) -> dict[str, Any]:
        """发起销售退货授权：校验合同异议期限、可退余量与财务可红冲出口，待质检分流后办理红冲或退款。"""
        pgi = tx.require(SdPgiVoucher, pgi_id)
        dn = tx.require(SdDelivery, pgi.delivery_id)
        order = tx.require(SdSalesOrder, pgi.order_id)
        pol = tx.require(SdControlPolicy, order.policy_id)
        if return_qty <= 0:
            raise InvariantError("退货数量必须大于零", code="RETURN_QTY_INVALID")
        remaining_returnable = pgi.issued_qty - pgi.returned_qty
        if return_qty > remaining_returnable:
            raise InvariantError(
                f"申请退货 {return_qty} 超过原发货凭证剩余可退量 {remaining_returnable}",
                code="RETURN_QTY_EXCEEDS_PGI",
            )
        if dn.status == "SIGNED" and dn.signed_at is not None:
            deadline = _as_utc(dn.signed_at) + timedelta(days=pol.objection_period_days)
            if _as_utc(tx.now) > deadline:
                raise InvariantError(
                    f"已超过签收后 {pol.objection_period_days} 天合同异议期，视为验收通过，禁止退货",
                    code="OBJECTION_PERIOD_EXPIRED",
                )
        # Ensure a valid financial settlement exit exists (either unbilled qty OR at least one non-archived open/cleared invoice)
        unbilled_rem = pgi.issued_qty - pgi.billed_qty - pgi.pre_invoice_returned_qty
        open_creditable_qty = sum(
            max(0, inv.invoiced_qty - inv.credited_qty)
            for inv in tx.query(SdInvoice, pgi_id=pgi.id)
            if inv.status in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED")
        )
        if return_qty > unbilled_rem + open_creditable_qty:
            raise InvariantError(
                "该发货凭证关联的蓝字发票已期末归档锁账或可红冲余量不足，严禁无财务红冲/退款出口时接收实物退库",
                code="INVOICE_ARCHIVED_RETURN_BLOCKED",
            )
        if not reason.strip():
            raise InvariantError("退货授权必须填写具体原因", code="RETURN_REASON_REQUIRED")
        cust = tx.require(SdCustomer, pgi.customer_id)
        prod = tx.require(SdProduct, pgi.product_id)
        pgi.returned_qty += return_qty
        ret = SdReturnOrder(
            customer_name=cust.customer_name,
            return_title=f"退货{return_qty}{prod.unit_name}·{prod.product_name[:10]}",
            sales_org=pgi.sales_org,
            pgi_id=pgi.id,
            delivery_id=pgi.delivery_id,
            customer_id=pgi.customer_id,
            return_qty=return_qty,
            reason=reason.strip(),
            status="AUTHORIZED",
        )
        tx.add(ret)
        return {
            "退货授权单号": ret.id,
            "授权退货数量": ret.return_qty,
            "退货状态": _state_zh(SdReturnOrder, ret.status),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def inspect_return_disposition(
        self,
        tx: TxContext,
        *,
        return_order_id: Annotated[Ref.where(SdReturnOrder, status="AUTHORIZED", price_field=""), field(description="待质检分流退货单")],
        qualified_qty: Annotated[int, field(description="合格品回库数量")],
        scrap_qty: Annotated[int, field(default=0, description="不合格品隔离数量")] = 0,
    ) -> dict[str, Any]:
        """出具退货质检分流结论：合格品回补可用库存，不合格品进入质量隔离且不回补可用量。"""
        ret = tx.require(SdReturnOrder, return_order_id)
        if ret.status != "AUTHORIZED":
            raise InvariantError("仅已授权待检验状态的退货单可录入分流结论", code="RETURN_NOT_AUTHORIZED")
        if qualified_qty < 0 or scrap_qty < 0 or (qualified_qty + scrap_qty) != ret.return_qty:
            raise InvariantError("合格回库数量与不合格隔离数量之和必须严格等于退货授权数量", code="RETURN_SPLIT_MISMATCH")
        pgi = tx.require(SdPgiVoucher, ret.pgi_id)
        prod = tx.require(SdProduct, pgi.product_id)

        ret.qualified_qty = qualified_qty
        ret.scrap_qty = scrap_qty
        ret.status = "INSPECTED"

        prod.on_hand_qty += qualified_qty + scrap_qty
        prod.quality_hold_qty += scrap_qty

        tx.emit_service_call(
            WmsFulfillmentApi,
            "restock_return",
            params={
                "return_id": ret.id,
                "delivery_id": ret.delivery_id,
                "sku_code": prod.sku_code,
                "qualified_qty": qualified_qty,
                "scrap_qty": scrap_qty,
                "idem_key": f"wms-ret-{ret.id}",
            },
            idempotency_key=f"wms-ret-{ret.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "退货授权单号": ret.id,
            "合格品回库数量": ret.qualified_qty,
            "不合格品隔离数量": ret.scrap_qty,
            "退货状态": _state_zh(SdReturnOrder, ret.status),
        }

    @op(readonly=False, roles=("SdComplianceRole", "admin"))
    def clear_return_for_credit(
        self,
        tx: TxContext,
        *,
        return_order_id: Annotated[Ref.where(SdReturnOrder, status="INSPECTED", price_field=""), field(description="已质检分流退货单")],
        review_note: Annotated[str, field(default="已核查原票、质检分流与跨期边界，准予开具红字贷项", description="内控复核结论")] = "已核查原票、质检分流与跨期边界，准予开具红字贷项",
        auditor_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="定向抄送稽核人",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """复核大额跨年红冲退货：二道防线出具放行标记并定向抄送稽核终端留痕。"""
        ret = tx.require(SdReturnOrder, return_order_id)
        if ret.status != "INSPECTED":
            raise InvariantError("仅已完成质检分流的退货单可办理红冲内控复核", code="RETURN_NOT_INSPECTED")
        cust = tx.require(SdCustomer, ret.customer_id)
        ret.compliance_cleared = True
        ret.compliance_reviewer = tx.actor.actor_id
        target_auditor = auditor_actor_id.strip() or "organ:auditor_sun"
        alert = SdControlAlertWorkItem(
            item_id=tx.generate_id(SdControlAlertWorkItem),
            customer_name=cust.customer_name,
            alert_title=f"{ret.id}·大额跨年红冲留痕",
            ref_doc_id=ret.id,
            customer_id=ret.customer_id,
            alert_type="HIGH_VALUE_CREDIT_MEMO",
            detail_note=f"退货单 {ret.id}（数量 {ret.return_qty}）经内控复核放行：{review_note.strip()}",
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="AuditTerminal",
            assignee_actor_id=target_auditor,
            operation="内控合规预警阅知",
            summary=f"【大额/跨年红冲复核】{ret.id} · {cust.customer_name} · 已准予红冲",
            payload={
                "退货单号": ret.id,
                "客户名称": cust.customer_name,
                "复核人员": _actor_zh(tx.actor.actor_id),
                "复核结论": review_note.strip(),
            },
        )
        tx.add(alert)
        return {
            "退货授权单号": ret.id,
            "内控复核通过": "是",
            "稽核预警单号": alert.item_id,
            "指定稽核人": _actor_zh(target_auditor),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def settle_pre_invoice_return(
        self,
        tx: TxContext,
        *,
        return_order_id: Annotated[Ref.where(SdReturnOrder, status="INSPECTED", price_field=""), field(description="已质检未开票退货单")],
    ) -> dict[str, Any]:
        """未开票退货冲减发出商品：原发货尚未开蓝票时直接冲减发出商品敞口与脱敏成本。"""
        ret = tx.require(SdReturnOrder, return_order_id)
        if ret.status != "INSPECTED":
            raise InvariantError("必须先完成质检分流方可办理未开票退货冲减", code="RETURN_NOT_INSPECTED")
        pgi = tx.require(SdPgiVoucher, ret.pgi_id)
        unbilled_qty = pgi.issued_qty - pgi.billed_qty - pgi.pre_invoice_returned_qty
        if ret.return_qty > unbilled_qty:
            raise InvariantError(
                f"该发货凭证未开票数量仅剩 {unbilled_qty}，不足以走未开票冲减，请关联蓝字发票开具红字贷项",
                code="PRE_INVOICE_QTY_EXCEEDED",
            )
        prod = tx.require(SdProduct, pgi.product_id)
        cust = tx.require(SdCustomer, pgi.customer_id)
        _, unit_cost = _unpack_pricing_secret(prod.pricing_secret_envelope)
        unbilled_rev = _q2(pgi.unit_price * ret.return_qty)
        cogs_rev = _q2(unit_cost * ret.return_qty)

        pgi.pre_invoice_returned_qty += ret.return_qty
        cust.unbilled_exposure = _q2(cust.unbilled_exposure - unbilled_rev)
        ret.pre_invoice_unbilled_reversal = unbilled_rev
        ret.pre_invoice_cogs_secret_envelope = _pack_cogs_secret(ret.id, cogs_rev)
        ret.status = "CREDITED"

        tx.emit_service_call(
            GeneralLedgerApi,
            "post_pre_invoice_return",
            params={
                "return_id": ret.id,
                "pgi_id": pgi.id,
                "customer_id": cust.id,
                "unbilled_reversal": unbilled_rev,
                "cogs_reversal": cogs_rev,
                "idem_key": f"gl-preret-{ret.id}",
            },
            idempotency_key=f"gl-preret-{ret.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "退货授权单号": ret.id,
            "冲减发出商品金额（元）": str(unbilled_rev),
            "退货状态": _state_zh(SdReturnOrder, ret.status),
        }

    @op(readonly=False, roles=("SdBillingClerkRole", "admin"))
    def issue_credit_memo(
        self,
        tx: TxContext,
        *,
        return_order_id: Annotated[Ref.where(SdReturnOrder, status="INSPECTED", price_field=""), field(description="已质检分流退货单")],
        invoice_id: Annotated[Ref.where(SdInvoice, creditable=True, price_field="gross_amount"), field(description="关联原蓝字发票")],
        credit_qty: Annotated[int, field(description="本次红冲数量（不超可冲上限）")],
        credit_unit_price: Annotated[Decimal, field(description="红冲含税单价（不超原票单价）")],
    ) -> dict[str, Any]:
        """开具红字贷项凭证：优先冲减原票未结应收，已收款部分自动转应付客户退货款，同步回冲脱敏成本。"""
        ret = tx.require(SdReturnOrder, return_order_id)
        if ret.status != "INSPECTED":
            raise InvariantError("退货单尚未完成合格品/不合格品分流判定，禁止开具红字贷项", code="RETURN_NOT_INSPECTED")
        inv = tx.require(SdInvoice, invoice_id)
        if inv.status not in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED"):
            raise InvariantError("原蓝字发票未生效、已归档或已作废，禁止开具红字贷项", code="INVOICE_NOT_ISSUED")
        if inv.pgi_id != ret.pgi_id:
            raise InvariantError("红字贷项关联的蓝字发票与退货单不属于同一发货过账凭证", code="CREDIT_INVOICE_MISMATCH")
        if credit_qty <= 0 or credit_qty > ret.return_qty:
            raise InvariantError("红冲数量必须大于零且不得超过退货授权数量", code="CREDIT_QTY_EXCEEDS_RETURN")
        rem_inv_qty = inv.invoiced_qty - inv.credited_qty
        if credit_qty > rem_inv_qty:
            raise InvariantError("红冲数量超过原蓝字发票剩余可冲数量", code="CREDIT_QTY_EXCEEDS_INVOICE")
        unit_p = _q2(credit_unit_price)
        if unit_p <= _ZERO or unit_p > inv.unit_price:
            raise InvariantError("红冲单价必须大于零且不得高于原蓝字发票单价", code="CREDIT_PRICE_EXCEEDS_INVOICE")
        credit_amount = _q2(unit_p * credit_qty)
        rem_creditable_amt = _q2(inv.gross_amount - inv.credited_amount)
        if credit_amount > rem_creditable_amt:
            raise InvariantError(
                f"红冲金额 {credit_amount:.2f} 超过原蓝字发票剩余可红冲总额 {rem_creditable_amt:.2f}",
                code="CREDIT_AMOUNT_EXCEEDS_INVOICE",
            )

        pgi = tx.require(SdPgiVoucher, ret.pgi_id)
        order = tx.require(SdSalesOrder, pgi.order_id)
        pol = tx.require(SdControlPolicy, order.policy_id)
        cust = tx.require(SdCustomer, inv.customer_id)
        prod = tx.require(SdProduct, pgi.product_id)
        now_utc = _as_utc(tx.now)

        needs_compliance = (
            cust.customer_scale != "SMALL"
            and (credit_amount > pol.high_value_credit_memo_threshold or now_utc.year > inv.fiscal_year)
        )
        if needs_compliance and not ret.compliance_cleared:
            raise InvariantError(
                "中大型客户大额或跨年度红字贷项须先由内控合规复核专员完成复核放行",
                code="COMPLIANCE_REVIEW_REQUIRED",
            )

        # Split credit_amount into: (1) direct offset against unpaid AR (never negative AR!),
        # and (2) customer refund payable for goods already paid in cash.
        rem_unpaid_ar = _q2(inv.gross_amount - inv.cleared_amount - inv.credit_ar_offset_amount)
        if rem_unpaid_ar < _ZERO:
            rem_unpaid_ar = _ZERO
        ar_offset = min(credit_amount, rem_unpaid_ar)
        refund_payable = _q2(credit_amount - ar_offset)

        _, unit_cost = _unpack_pricing_secret(prod.pricing_secret_envelope)
        cogs_rev = _q2(unit_cost * credit_qty)

        inv.credited_qty += credit_qty
        inv.credited_amount = _q2(inv.credited_amount + credit_amount)
        inv.credit_ar_offset_amount = _q2(inv.credit_ar_offset_amount + ar_offset)
        inv.credit_refund_amount = _q2(inv.credit_refund_amount + refund_payable)

        settled_ar = _q2(inv.cleared_amount + inv.credit_ar_offset_amount)
        if settled_ar >= inv.gross_amount:
            inv.status = "CLEARED"
            inv.allocatable = False
        elif inv.cleared_amount > _ZERO:
            inv.status = "PARTIAL_CLEARED"
            inv.allocatable = True
        elif inv.credit_ar_offset_amount > _ZERO:
            inv.status = "PARTIAL_CREDITED"
            inv.allocatable = True
        else:
            inv.status = "ISSUED"
            inv.allocatable = True
        inv.creditable = inv.credited_qty < inv.invoiced_qty

        if ar_offset > _ZERO:
            cust.billed_exposure = _q2(cust.billed_exposure - ar_offset)
        if refund_payable > _ZERO:
            cust.refund_payable_balance = _q2(cust.refund_payable_balance + refund_payable)

        ret.status = "CREDITED"
        cm_id = tx.generate_id(SdCreditMemo)
        cm_status = "PENDING_REFUND" if refund_payable > _ZERO else "OFFSET_CLEARED"
        cm = SdCreditMemo(
            id=cm_id,
            customer_name=cust.customer_name,
            memo_title=f"红冲{credit_qty}{prod.unit_name}({inv.id})",
            sales_org=inv.sales_org,
            return_order_id=ret.id,
            invoice_id=inv.id,
            customer_id=cust.id,
            credit_qty=credit_qty,
            credit_unit_price=unit_p,
            credit_amount=credit_amount,
            ar_offset_amount=ar_offset,
            refund_payable_amount=refund_payable,
            refunded_amount=_ZERO,
            cogs_reversal_secret_envelope=_pack_cogs_secret(cm_id, cogs_rev),
            compliance_reviewed_by=_actor_zh(ret.compliance_reviewer) or "免二道复核（小微或阈值内）",
            issued_at=now_utc,
            status=cm_status,
        )
        tx.add(cm)

        tx.emit_service_call(
            TaxInvoiceApi,
            "issue_red_credit_memo",
            params={
                "credit_memo_id": cm.id,
                "invoice_id": inv.id,
                "customer_id": cust.id,
                "qty": credit_qty,
                "amount": credit_amount,
                "idem_key": f"tax-cm-{cm.id}",
            },
            idempotency_key=f"tax-cm-{cm.id}",
            dead_letter_role="SdComplianceRole",
        )
        tx.emit_service_call(
            GeneralLedgerApi,
            "post_credit_memo",
            params={
                "credit_memo_id": cm.id,
                "invoice_id": inv.id,
                "customer_id": cust.id,
                "amount": credit_amount,
                "ar_offset_amount": ar_offset,
                "refund_payable_amount": refund_payable,
                "cogs_reversal": cogs_rev,
                "idem_key": f"gl-cm-{cm.id}",
            },
            idempotency_key=f"gl-cm-{cm.id}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "红字贷项凭证号": cm.id,
            "原蓝字发票号": inv.id,
            "红字贷项总额（元）": str(cm.credit_amount),
            "冲减未结应收（元）": str(cm.ar_offset_amount),
            "转应付客户退款（元）": str(cm.refund_payable_amount),
            "贷项结算状态": _state_zh(SdCreditMemo, cm.status),
            "原蓝字发票状态": _state_zh(SdInvoice, inv.status),
        }

    # -----------------------------------------------------------------
    # 8.5 银企回单登记、清算终局确认、收款核销、退货退款打款、争议挂账与退汇冲销
    # -----------------------------------------------------------------
    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def register_bank_receipt(
        self,
        tx: TxContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, "billed_exposure"), field(description="归属买方客户")],
        bank_receipt_no: Annotated[str, field(description="银行唯一回单号（如 BO-2026-0001）")],
        payer_name: Annotated[str, field(description="实际付款户名")],
        receipt_amount: Annotated[Decimal, field(description="回单到账总额（元）")],
        received_at: Annotated[datetime | None, field(default=None, description="银行入账时间（留空默认当前）")] = None,
    ) -> dict[str, Any]:
        """登记银行收款回单：全局唯一锁定回单号，初始进入已入账待清算终局态。"""
        cust = tx.require(SdCustomer, customer_id)
        rno = bank_receipt_no.strip()
        payer = payer_name.strip()
        if not rno or not payer:
            raise InvariantError("银行回单号与实际付款户名均为必填项", code="RECEIPT_INPUT_REQUIRED")
        if any(r.bank_receipt_no == rno for r in tx.query(SdBankReceipt)):
            raise InvariantError(f"银行回单号「{rno}」已存在登记记录，严禁重复引用", code="DUPLICATE_BANK_RECEIPT")
        amt = _q2(receipt_amount)
        if amt <= _ZERO:
            raise InvariantError("银行回单到账金额必须大于零", code="RECEIPT_AMOUNT_INVALID")
        br = SdBankReceipt(
            sales_org=cust.sales_org,
            bank_receipt_no=rno,
            customer_id=cust.id,
            payer_name=payer,
            receipt_amount=amt,
            allocatable=False,
            received_at=_as_utc(received_at) if received_at is not None else _as_utc(tx.now),
            status="PENDING_CLEARING",
        )
        tx.add(br)
        return {
            "收款回单编号": br.id,
            "银行唯一回单号": br.bank_receipt_no,
            "回单清算状态": _state_zh(SdBankReceipt, br.status),
        }

    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def confirm_receipt_finality(
        self,
        tx: TxContext,
        *,
        receipt_id: Annotated[Ref.where(SdBankReceipt, status="PENDING_CLEARING", price_field="receipt_amount"), field(description="待终局确认回单")],
        policy_id: Annotated[Ref.where(SdControlPolicy, status="ACTIVE"), field(description="适用内控政策")],
    ) -> dict[str, Any]:
        """确认银行回单清算终局：须满政策清算窗口天数后方可核销释放客户信用敞口。"""
        br = tx.require(SdBankReceipt, receipt_id)
        pol = tx.require(SdControlPolicy, policy_id)
        if br.status != "PENDING_CLEARING":
            raise InvariantError("仅待清算终局状态的回单可执行终局确认", code="RECEIPT_NOT_PENDING")
        if br.received_at is not None:
            min_final_at = _as_utc(br.received_at) + timedelta(days=pol.clearing_window_days)
            if _as_utc(tx.now) < min_final_at:
                raise InvariantError(
                    f"回单尚在 T+{pol.clearing_window_days} 清算观察窗口内，未达终局确认时点，禁止提前释放敞口",
                    code="CLEARING_WINDOW_NOT_ELAPSED",
                )
        br.status = "CLEARED_FINAL"
        br.allocatable = True
        return {
            "收款回单编号": br.id,
            "回单清算状态": _state_zh(SdBankReceipt, br.status),
        }

    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def allocate_bank_receipt(
        self,
        tx: TxContext,
        *,
        receipt_id: Annotated[Ref.where(SdBankReceipt, allocatable=True, price_field="receipt_amount"), field(description="已清算终局回单")],
        invoice_id: Annotated[Ref.where(SdInvoice, allocatable=True, price_field="gross_amount"), field(description="待核销蓝字发票")],
        allocate_amount: Annotated[Decimal, field(description="本次核销金额（元）")],
    ) -> dict[str, Any]:
        """按终局回单核销蓝字发票：核验付款户名授权与回单余额上限，实时释放应收敞口。"""
        br = tx.require(SdBankReceipt, receipt_id)
        if br.status == "PENDING_CLEARING":
            raise InvariantError("银行回单尚未完成清算终局确认，禁止核销释放信用敞口", code="RECEIPT_NOT_FINAL_CLEARED")
        if br.status == "BOUNCED":
            raise InvariantError("已退汇冲销的银行回单禁止再次核销", code="RECEIPT_BOUNCED")
        inv = tx.require(SdInvoice, invoice_id)
        if inv.status not in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED"):
            raise InvariantError("仅未结清的生效蓝字发票允许继续核销", code="INVOICE_NOT_ALLOCATABLE")
        if inv.customer_id != br.customer_id:
            raise InvariantError("银行回单与目标蓝字发票不属于同一客户，禁止跨客户串户核销", code="RECEIPT_CUSTOMER_MISMATCH")

        cust = tx.require(SdCustomer, br.customer_id)
        if br.payer_name != cust.bank_account_name:
            if not cust.third_party_payer_auth or br.payer_name != cust.third_party_payer_auth:
                raise InvariantError(
                    f"回单付款户名「{br.payer_name}」与客户标准付款户名不一致，且无受控发布的书面代付授权，禁止核销",
                    code="THIRD_PARTY_PAYER_UNAUTHORIZED",
                )

        amt = _q2(allocate_amount)
        if amt <= _ZERO:
            raise InvariantError("核销金额必须大于零，客户争议扣款严禁作为负核销直接冲减敞口", code="NEGATIVE_CLEARING_FORBIDDEN")
        rem_receipt = _q2(br.receipt_amount - br.allocated_amount)
        if amt > rem_receipt:
            raise InvariantError(
                f"本次核销 {amt:.2f} 超过银行回单剩余可用金额 {rem_receipt:.2f}",
                code="RECEIPT_OVER_ALLOCATED",
            )
        rem_inv = _q2(inv.gross_amount - inv.cleared_amount - inv.credit_ar_offset_amount)
        if amt > rem_inv:
            raise InvariantError(
                f"本次核销 {amt:.2f} 超过发票剩余未收金额 {rem_inv:.2f}",
                code="INVOICE_OVER_CLEARED",
            )

        br.allocated_amount = _q2(br.allocated_amount + amt)
        br.status = "ALLOCATED"
        br.allocatable = br.allocated_amount < br.receipt_amount
        breakdown = _parse_alloc_breakdown(br.allocation_breakdown)
        breakdown[inv.id] = _q2(breakdown.get(inv.id, _ZERO) + amt)
        br.allocation_breakdown = _dump_alloc_breakdown(breakdown)

        inv.cleared_amount = _q2(inv.cleared_amount + amt)
        if _q2(inv.cleared_amount + inv.credit_ar_offset_amount) >= inv.gross_amount:
            inv.status = "CLEARED"
            inv.allocatable = False
        else:
            inv.status = "PARTIAL_CLEARED"
            inv.allocatable = True
        cust.billed_exposure = _q2(cust.billed_exposure - amt)

        clearing_seq = f"CLR-{br.id}-{inv.id}-{len(breakdown)}-{br.allocated_amount:.2f}"
        tx.emit_service_call(
            GeneralLedgerApi,
            "post_cash_clearing",
            params={
                "clearing_id": clearing_seq,
                "receipt_no": br.bank_receipt_no,
                "customer_id": cust.id,
                "amount": amt,
                "is_reversal": False,
                "idem_key": f"gl-clr-{clearing_seq}",
            },
            idempotency_key=f"gl-clr-{clearing_seq}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "收款回单编号": br.id,
            "蓝字发票号": inv.id,
            "本次核销金额（元）": str(amt),
            "发票状态": _state_zh(SdInvoice, inv.status),
            "客户已开票未收款敞口（元）": str(cust.billed_exposure),
        }

    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def settle_customer_refund(
        self,
        tx: TxContext,
        *,
        credit_memo_id: Annotated[Ref.where(SdCreditMemo, status="PENDING_REFUND", price_field="refund_payable_amount"), field(description="待退款红字贷项")],
        refund_voucher_no: Annotated[str, field(description="银行退款回单号")],
        refund_amount: Annotated[Decimal, field(description="本次退款金额（元）")],
    ) -> dict[str, Any]:
        """办理已收款退货退款打款：凭银行退款回单结清应付客户退货款并同步总账。"""
        cm = tx.require(SdCreditMemo, credit_memo_id)
        if cm.status != "PENDING_REFUND":
            raise InvariantError("仅待退客户货款状态的红字贷项凭证可办理退款打款", code="REFUND_NOT_PENDING")
        vno = refund_voucher_no.strip()
        if not vno:
            raise InvariantError("银行退款回单号不能为空", code="REFUND_VOUCHER_REQUIRED")
        if any(other.refund_voucher_no == vno and other.id != cm.id for other in tx.query(SdCreditMemo)):
            raise InvariantError(f"银行退款回单号「{vno}」已使用，严禁重复引用", code="DUPLICATE_REFUND_VOUCHER")
        amt = _q2(refund_amount)
        rem_refund = _q2(cm.refund_payable_amount - cm.refunded_amount)
        if amt <= _ZERO or amt > rem_refund:
            raise InvariantError(
                f"本次退款金额 {amt:.2f} 必须大于零且不得超过待退余额 {rem_refund:.2f}",
                code="REFUND_AMOUNT_INVALID",
            )
        cust = tx.require(SdCustomer, cm.customer_id)
        cm.refunded_amount = _q2(cm.refunded_amount + amt)
        cm.refund_voucher_no = vno
        cust.refund_payable_balance = _q2(cust.refund_payable_balance - amt)
        if cm.refunded_amount >= cm.refund_payable_amount:
            cm.status = "REFUNDED"

        tx.emit_service_call(
            GeneralLedgerApi,
            "post_customer_refund",
            params={
                "credit_memo_id": cm.id,
                "customer_id": cust.id,
                "refund_voucher_no": vno,
                "refund_amount": amt,
                "idem_key": f"gl-rf-{cm.id}-{vno}",
            },
            idempotency_key=f"gl-rf-{cm.id}-{vno}",
            dead_letter_role="SdComplianceRole",
        )
        return {
            "红字贷项凭证号": cm.id,
            "银行退款回单号": vno,
            "本次退款金额（元）": str(amt),
            "贷项结算状态": _state_zh(SdCreditMemo, cm.status),
            "客户待退货款余额（元）": str(cust.refund_payable_balance),
        }

    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def record_invoice_dispute(
        self,
        tx: TxContext,
        *,
        invoice_id: Annotated[Ref.where(SdInvoice, allocatable=True, price_field="gross_amount"), field(description="争议蓝字发票")],
        dispute_amount: Annotated[Decimal, field(description="争议扣款金额（元）")],
        reason: Annotated[str, field(description="客户争议说明")],
        auditor_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="定向抄送稽核人",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """登记客户争议扣款挂账：仅转入争议科目并定向预警稽核终端，绝不直接释放信用敞口。"""
        inv = tx.require(SdInvoice, invoice_id)
        if inv.status not in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED"):
            raise InvariantError("仅未结清的生效蓝字发票可登记争议扣款", code="DISPUTE_STAGE_INVALID")
        amt = _q2(dispute_amount)
        rem_inv = _q2(inv.gross_amount - inv.cleared_amount - inv.credit_ar_offset_amount - inv.disputed_amount)
        if amt <= _ZERO or amt > rem_inv:
            raise InvariantError("争议金额必须大于零且不得超过发票剩余未争议应收余额", code="DISPUTE_AMOUNT_INVALID")
        if not reason.strip():
            raise InvariantError("登记争议扣款必须填写原因说明", code="DISPUTE_REASON_REQUIRED")
        cust = tx.require(SdCustomer, inv.customer_id)
        inv.disputed_amount = _q2(inv.disputed_amount + amt)
        target_auditor = auditor_actor_id.strip() or "organ:auditor_sun"
        alert = SdControlAlertWorkItem(
            item_id=tx.generate_id(SdControlAlertWorkItem),
            customer_name=cust.customer_name,
            alert_title=f"{inv.id}·争议挂账预警",
            ref_doc_id=inv.id,
            customer_id=inv.customer_id,
            alert_type="DISPUTE_REGISTERED",
            detail_note=f"发票 {inv.id} 登记争议扣款 {amt:.2f} 元（不释放敞口，须走退货红冲审批）：{reason.strip()}",
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="AuditTerminal",
            assignee_actor_id=target_auditor,
            operation="内控合规预警阅知",
            summary=f"【客户争议挂账】{inv.id} · {cust.customer_name} · {amt:,.2f} 元",
            payload={"发票编号": inv.id, "客户名称": cust.customer_name, "争议金额（元）": str(amt), "争议说明": reason.strip()},
        )
        tx.add(alert)
        return {
            "蓝字发票号": inv.id,
            "累计争议挂账金额（元）": str(inv.disputed_amount),
            "稽核预警单号": alert.item_id,
            "指定稽核人": _actor_zh(target_auditor),
        }

    @op(readonly=False, roles=("SdCashApplierRole", "admin"))
    def bounce_bank_receipt(
        self,
        tx: TxContext,
        *,
        receipt_id: Annotated[Ref.with_price(SdBankReceipt, "receipt_amount"), field(description="退汇银行回单")],
        bounce_code: Annotated[str, field(description="退汇原因码及说明")],
        auditor_actor_id: Annotated[
            str,
            field(
                default="organ:auditor_sun",
                choice_labels=_AUDITOR_CHOICE_LABELS,
                description="定向抄送稽核人",
            ),
        ] = "organ:auditor_sun",
    ) -> dict[str, Any]:
        """银行回单退汇红字冲销：严禁删账，原子回滚原核销应收、重算敞口、自动冻结客户并定向预警稽核终端。"""
        br = tx.require(SdBankReceipt, receipt_id)
        if br.status == "BOUNCED":
            raise InvariantError("该银行回单已完成退汇红字冲销，禁止重复冲销", code="BOUNCE_DUPLICATE")
        bcode = bounce_code.strip()
        if not bcode:
            raise InvariantError("退汇冲销必须填写银行退汇原因码", code="BOUNCE_CODE_REQUIRED")
        cust = tx.require(SdCustomer, br.customer_id)
        reversed_total = _q2(br.allocated_amount)

        if reversed_total > _ZERO:
            breakdown = _parse_alloc_breakdown(br.allocation_breakdown)
            for inv_id, inv_amt in breakdown.items():
                inv = tx.require(SdInvoice, inv_id)
                if inv.status == "CLOSED":
                    raise InvariantError(f"发票 {inv.id} 已期末归档锁账，请走下期专项坏账追偿流程", code="INVOICE_ARCHIVED")
                inv.cleared_amount = _q2(inv.cleared_amount - inv_amt)
                settled_ar = _q2(inv.cleared_amount + inv.credit_ar_offset_amount)
                if settled_ar >= inv.gross_amount:
                    inv.status = "CLEARED"
                    inv.allocatable = False
                elif inv.cleared_amount > _ZERO:
                    inv.status = "PARTIAL_CLEARED"
                    inv.allocatable = True
                elif inv.credit_ar_offset_amount > _ZERO:
                    inv.status = "PARTIAL_CREDITED"
                    inv.allocatable = True
                else:
                    inv.status = "ISSUED"
                    inv.allocatable = True
            cust.billed_exposure = _q2(cust.billed_exposure + reversed_total)
            br.reversed_amount = reversed_total
            rev_id = f"REV-{br.id}"
            tx.emit_service_call(
                GeneralLedgerApi,
                "post_cash_clearing",
                params={
                    "clearing_id": rev_id,
                    "receipt_no": br.bank_receipt_no,
                    "customer_id": cust.id,
                    "amount": reversed_total,
                    "is_reversal": True,
                    "idem_key": f"gl-rev-{br.id}",
                },
                idempotency_key=f"gl-rev-{br.id}",
                dead_letter_role="SdComplianceRole",
            )

        br.status = "BOUNCED"
        br.allocatable = False
        br.bounce_reason = f"退汇红字冲销：{bcode}"
        if cust.status == "ACTIVE":
            cust.status = "CREDIT_FROZEN"
            cust.freeze_reason = f"回单 {br.bank_receipt_no} 发生退汇（{bcode}），已自动红字冲销并冻结新单"

        target_auditor = auditor_actor_id.strip() or "organ:auditor_sun"
        alert = SdControlAlertWorkItem(
            item_id=tx.generate_id(SdControlAlertWorkItem),
            customer_name=cust.customer_name,
            alert_title=f"{br.bank_receipt_no}·退汇冲销预警",
            ref_doc_id=br.id,
            customer_id=cust.id,
            alert_type="RECEIPT_BOUNCED",
            detail_note=f"回单 {br.bank_receipt_no} 退汇（{bcode}），已红字冲销 {reversed_total:.2f} 元并冻结客户「{cust.customer_name}」",
            from_role=tx.actor.role,
            reply_role="SdComplianceRole",
            to_target="AuditTerminal",
            assignee_actor_id=target_auditor,
            operation="内控合规预警阅知",
            summary=f"【回单退汇冲销预警】{br.bank_receipt_no} · {cust.customer_name} · 冲销 {reversed_total:,.2f} 元",
            payload={
                "银行回单号": br.bank_receipt_no,
                "客户名称": cust.customer_name,
                "红字冲销金额（元）": str(reversed_total),
                "退汇原因": bcode,
            },
        )
        tx.add(alert)
        return {
            "收款回单编号": br.id,
            "红字冲销金额（元）": str(reversed_total),
            "客户授信状态": _state_zh(SdCustomer, cust.status),
            "稽核预警单号": alert.item_id,
            "指定稽核人": _actor_zh(target_auditor),
        }

    # -----------------------------------------------------------------
    # 8.6 只读全景看板与受控财务成本核查
    # -----------------------------------------------------------------
    @op(
        readonly=True,
        roles=(
            "SdStewardRole",
            "SdSalesRepRole",
            "SdFulfillmentRole",
            "SdBillingClerkRole",
            "SdCashApplierRole",
            "SdComplianceRole",
            "admin",
        ),
    )
    def inspect_customer_credit(
        self,
        ctx: ReadContext,
        *,
        customer_id: Annotated[Ref.with_price(SdCustomer, "credit_limit"), field(description="买方客户")],
    ) -> dict[str, Any]:
        """客户信用敞口全景看板：只读汇总信用额度、三栏敞口、待退货款、订单、发货与发票。"""
        cust = ctx.get(SdCustomer, customer_id)
        if cust is None:
            raise InvariantError(f"未找到客户档案 {customer_id}", code="CUSTOMER_NOT_FOUND")
        orders = ctx.query(SdSalesOrder, customer_id=cust.id)
        pgis = ctx.query(SdPgiVoucher, customer_id=cust.id)
        invoices = ctx.query(SdInvoice, customer_id=cust.id)
        total_exposure = _q2(cust.unbilled_exposure + cust.billed_exposure + cust.committed_order_exposure)
        avail = _q2(cust.credit_limit - total_exposure)
        return {
            "客户编号": cust.id,
            "客户名称": cust.customer_name,
            "授信状态": _state_zh(SdCustomer, cust.status),
            "拟申请信用额度": str(cust.requested_credit_limit),
            "已核定生效信用额度": str(cust.credit_limit),
            "已发货未开票敞口": str(cust.unbilled_exposure),
            "已开票未收款敞口": str(cust.billed_exposure),
            "已放行在途订单敞口": str(cust.committed_order_exposure),
            "实时总信用敞口": str(total_exposure),
            "剩余可用额度": str(avail),
            "已收款退货待退货款": str(cust.refund_payable_balance),
            "最长逾期天数": cust.overdue_days,
            "冻结订单数": sum(1 for o in orders if o.status == "FROZEN"),
            "已放行或发货订单数": sum(1 for o in orders if o.status in ("RELEASED", "PARTIAL_DELIVERED", "DELIVERED")),
            "发货过账凭证数": len(pgis),
            "生效蓝字发票数": sum(
                1 for i in invoices if i.status in ("ISSUED", "PARTIAL_CREDITED", "PARTIAL_CLEARED", "CLEARED", "CLOSED")
            ),
        }


# =====================================================================
# 9. 对外公开客户订单与发票查询台（public=True + 信用代码后4位二次核验）
# =====================================================================
@erp_sd.service
class PublicCustomerOrderPortal(Service):
    """对外客户订单与发票查询台：凭客户编号与统一社会信用代码后 4 位二次核验提供脱敏只读查询。"""

    public: ClassVar[bool] = True

    @staticmethod
    def _verify_customer(ctx: ReadContext, customer_id: str, credit_code_last4: str) -> SdCustomer:
        cid = (customer_id or "").strip()
        last4 = (credit_code_last4 or "").strip().upper()
        cust = ctx.get(SdCustomer, cid) if cid else None
        if cust is None or len(last4) != 4 or not cust.credit_code.strip().upper().endswith(last4):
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
        credit_code_last4: Annotated[str, field(description="统一社会信用代码后4位（安全核验）")],
    ) -> list[dict[str, Any]]:
        """查询客户脱敏订单进度：经信用代码后 4 位核验后返回进度，自动剥离成本、底价与内部风控备注。"""
        cust = self._verify_customer(ctx, customer_id, credit_code_last4)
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
        credit_code_last4: Annotated[str, field(description="统一社会信用代码后4位（安全核验）")],
    ) -> list[dict[str, Any]]:
        """查询客户应收发票对账单：经信用代码后 4 位核验后展示未结应收与待退货款，准确区分部分红冲与部分收款。"""
        cust = self._verify_customer(ctx, customer_id, credit_code_last4)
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
