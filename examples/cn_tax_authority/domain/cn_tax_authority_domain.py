"""中国税务征管与数电票服务（纯业务领域模型 · Pure PIM）。

覆盖纳税人税务登记与信用治理、数电票月度授信与蓝红字开具冲红、增值税申报与国库清分入库、
退税与公共财政转移支付拨付、电子会计档案十年法定保管与销毁鉴定、税务稽查执法与二道防线法制复议，
并完整实现跨机构标准水平协议 ``PublicFiscalProtocol``，消费 ``ClearingHouseProtocol`` 与
``AttestationRegistryProtocol``。零数据库驱动、零网络 IO、零同步技术字段。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar

from openontology import (
    Actor,
    AgentInterface,
    Entity,
    InvariantError,
    Ontology,
    PermissionDeniedError,
    ReadContext,
    Ref,
    Role,
    Service,
    TxContext,
    Value,
    WorkItem,
    field,
    op,
    skill,
    sop,
)
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
    ClearingHouseProtocol,
    ClearingTransferDTO,
    EscrowLockDTO,
    FiscalDisbursementDTO,
    PublicFiscalProtocol,
    TaxRemittanceDTO,
)

DEFAULT_TAX_BUREAU_ORG = "国家税务总局某省税务局"
TAX_AUTHORITY_ORG_ID = "国家金库某省分库"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")
_PENNY_TOL = Decimal("0.01")

# 中国法定增值税税率与征收率白名单（《增值税法》及数电票管理办法硬约束）
STATUTORY_VAT_RATES: frozenset[Decimal] = frozenset(
    {
        Decimal("0.00"),
        Decimal("0.01"),
        Decimal("0.03"),
        Decimal("0.06"),
        Decimal("0.09"),
        Decimal("0.13"),
    }
)
# 小规模纳税人适用简易计税征收率（严禁适用 6%/9%/13% 一般纳税人适用税率）
SMALL_SCALE_VAT_RATES: frozenset[Decimal] = frozenset(
    {
        Decimal("0.00"),
        Decimal("0.01"),
        Decimal("0.03"),
    }
)
# 中国法定企业所得税税率白名单（含基准 25%、小微 20%/5%、高新 15%、重点软件 10%）
STATUTORY_CIT_RATES: frozenset[Decimal] = frozenset(
    {
        Decimal("0.05"),
        Decimal("0.10"),
        Decimal("0.15"),
        Decimal("0.20"),
        Decimal("0.25"),
    }
)
_TAX_TYPE_LABELS: dict[str, str] = {
    "CN_VAT_13PCT": "增值税（13%）",
    "CN_VAT_9PCT": "增值税（9%）",
    "CN_VAT_6PCT": "增值税（6%）",
    "CN_VAT_3PCT": "增值税（3%征收率）",
    "CN_VAT_1PCT": "增值税（1%征收率）",
    "CN_VAT_0PCT": "增值税（0%免税）",
    "CIT": "企业所得税",
    "CN_CIT": "企业所得税",
    "CN_CIT_25PCT": "企业所得税（25%）",
    "CN_CIT_20PCT": "企业所得税（20%）",
    "CN_CIT_15PCT": "企业所得税（15%）",
    "CN_CIT_10PCT": "企业所得税（10%）",
    "CN_CIT_5PCT": "企业所得税（5%小微）",
}
_CURRENCY_LABELS: dict[str, str] = {
    "CNY": "人民币",
    "RMB": "人民币",
    "USD": "美元",
    "EUR": "欧元",
    "HKD": "港币",
}
_DISBURSEMENT_PROGRAM_LABELS: dict[str, str] = {
    "CN_VAT_CREDIT_REFUND": "增值税留抵退税",
    "VAT_REFUND": "增值税退税",
    "EXPORT_TAX_REFUND": "出口退税",
    "OVERPAID_TAX_REFUND": "误收多缴退税",
    "FISCAL_SUBSIDY": "公共财政转移支付",
}
_CREDIT_GRADE_LABELS: dict[str, str] = {
    "A": "A级优秀",
    "B": "B级良好",
    "M": "M级新办",
    "C": "C级一般",
    "D": "D级重大失信",
}
_RED_REASON_LABELS: dict[str, str] = {
    "01_ERR": "01-开票有误",
    "02_RETURN": "02-销货退回",
    "03_ABORT": "03-服务中止",
    "04_ALLOWANCE": "04-销售折让",
}
_ARCHIVE_DOC_TYPE_LABELS: dict[str, str] = {
    "BLUE_INVOICE": "蓝字数电票",
    "RED_INVOICE": "红字数电票",
    "TAX_RECEIPT": "纳税申报入库凭证",
    "AUDIT_CASE": "税务稽查决定文书",
}
_VAT_RATE_LABELS: dict[str, str] = {
    "0.00": "0%",
    "0.0": "0%",
    "0": "0%",
    "0.01": "1%",
    "0.03": "3%",
    "0.06": "6%",
    "0.09": "9%",
    "0.13": "13%",
}
_TAX_RATE_LABELS: dict[str, str] = {
    **_VAT_RATE_LABELS,
    "0.05": "5%",
    "0.10": "10%",
    "0.15": "15%",
    "0.20": "20%",
    "0.25": "25%",
}
DEFAULT_STAFF_NAMES: dict[str, str] = {
    "human:tax_registry_zhao": "赵卫东",
    "human:tax_invoice_qian": "钱思敏",
    "human:tax_filing_sun": "孙志刚",
    "human:tax_archive_li": "李秀兰",
    "human:tax_audit_wu": "吴铁军",
    "human:tax_legal_zheng": "郑清风",
    "organ:tax_advisor_chen": "陈明远",
    "organ:tax_advisor_zhou": "周雅琴",
    "organ:tax_advisor_liu": "刘建华",
    "organ:taxpayer_clerk_chen": "陈海涛",
    "organ:taxpayer_clerk_lin": "林晓雯",
}
_ROLE_FALLBACK_STAFF_NAMES: dict[str, str] = {
    "TaxRegistryRole": "税源登记专员",
    "InvoiceCreditRole": "数电票授信专员",
    "TaxFilingRole": "纳税申报核验专员",
    "ArchiveAdminRole": "电子档案专员",
    "TaxAuditRole": "税务稽查专员",
    "TaxLegalReviewRole": "法制复核专员",
    "admin": "税务系统管理员",
}
_MACHINE_ACTOR_PREFIXES: tuple[str, ...] = (
    "system:",
    "human:",
    "organ:",
    "agent:",
    "agent_ext:",
    "m0:",
    "bfs:",
    "test:",
)
MIN_ARCHIVE_RETENTION_YEARS: int = 10
_VAT_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|PCT)", re.IGNORECASE)
_VAT_NUM_RE = re.compile(r"(?:CN_VAT|VAT|增值税)[_\-:\s]*(\d+(?:\.\d+)?)", re.IGNORECASE)
_SENSITIVE_TEXT_TOKENS = ("底价", "成本线", "返利点位", "额度余额", "授信余额", "折扣率")


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _add_calendar_years(dt: datetime, years: int) -> datetime:
    base = _as_utc(dt)
    target_year = base.year + int(years)
    try:
        return base.replace(year=target_year)
    except ValueError:
        return base.replace(year=target_year, day=28)


def _next_version_no(current: str) -> str:
    num_str = str(current or "V1").removeprefix("V")
    cur_num = int(num_str) if num_str.isdigit() else 1
    return f"V{cur_num + 1}"


def _norm_vat_rate(rate: Decimal | int | str) -> Decimal:
    return _q2(Decimal(str(rate)))


def _assert_statutory_vat(taxable_base: Decimal, vat_rate: Decimal, tax_amount: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """强校验中国法定增值税率白名单与价税分离公式 abs(tax - round(base * rate, 2)) <= 0.01。"""
    base = _q2(taxable_base)
    rate = _norm_vat_rate(vat_rate)
    tax = _q2(tax_amount)
    if base < _ZERO or tax < _ZERO:
        raise InvariantError("计税依据与税额均不得为负数", code="VAT_NEGATIVE_AMOUNT")
    if rate not in STATUTORY_VAT_RATES:
        raise InvariantError(
            f"税率 {rate} 不属于中国法定增值税税率白名单（0%/1%/3%/6%/9%/13%）",
            code="INVALID_STATUTORY_VAT_RATE",
        )
    expected_tax = _q2(base * rate)
    if abs(tax - expected_tax) > _PENNY_TOL:
        raise InvariantError(
            f"价税分离核对不平：不含税金额 {base} × 法定税率 {rate} 应计税额 {expected_tax}，实报税额 {tax}",
            code="VAT_FORMULA_MISMATCH",
        )
    return base, rate, tax


def _is_cit_tax_type(tax_type: str | None) -> bool:
    tt = str(tax_type or "").strip()
    return ("CIT" in tt.upper()) or ("所得税" in tt)


def _validate_protocol_tax_filing(
    tax_type: str,
    taxable_base: Decimal,
    tax_amount: Decimal,
) -> tuple[Decimal, Decimal, Decimal | None]:
    """对跨机构标准协议申报的税种执行法定税率与价税分离校验。"""
    tt = tax_type.strip()
    if not tt:
        raise InvariantError("申报税种编码不能为空", code="TAX_TYPE_REQUIRED")
    base = _q2(taxable_base)
    tax = _q2(tax_amount)
    if base < _ZERO or tax < _ZERO:
        raise InvariantError("申报计税依据与税额均不得为负数", code="INVALID_TAX_REMITTANCE")
    upper_tt = tt.upper()
    is_vat = ("VAT" in upper_tt) or ("增值税" in tt)
    if not is_vat:
        if tax <= _ZERO:
            raise InvariantError("非零税率税种申报实缴税额必须大于零", code="INVALID_TAX_REMITTANCE")
        if _is_cit_tax_type(tt):
            m_cit = _VAT_PCT_RE.search(tt)
            if m_cit:
                raw_num = Decimal(m_cit.group(1))
                cit_rate = _norm_vat_rate(
                    raw_num / Decimal("100") if raw_num >= Decimal("1") or "%" in tt or "PCT" in upper_tt else raw_num
                )
                if cit_rate not in STATUTORY_CIT_RATES:
                    raise InvariantError(
                        f"企业所得税税率 {cit_rate} 不属于中国法定税率白名单（5%/10%/15%/20%/25%）",
                        code="INVALID_STATUTORY_CIT_RATE",
                    )
                expected_cit = _q2(base * cit_rate)
                if abs(tax - expected_cit) > _PENNY_TOL:
                    raise InvariantError(
                        f"企业所得税核对不平：应纳税所得额 {base} × 税率 {cit_rate} 应纳税额 {expected_cit}，实报 {tax}",
                        code="CIT_FORMULA_MISMATCH",
                    )
                return base, tax, cit_rate
        return base, tax, None

    m_pct = _VAT_PCT_RE.search(tt) or _VAT_NUM_RE.search(tt)
    if m_pct:
        raw_num = Decimal(m_pct.group(1))
        rate = _norm_vat_rate(raw_num / Decimal("100") if raw_num >= Decimal("1") or "%" in tt or "PCT" in upper_tt else raw_num)
        base, rate, tax = _assert_statutory_vat(base, rate, tax)
        if rate > _ZERO and tax <= _ZERO:
            raise InvariantError("适用正税率增值税申报的应纳税额必须大于零", code="INVALID_TAX_REMITTANCE")
        return base, tax, rate

    # 未在 tax_type 中显式携带税率数字的增值税申报：校验是否命中法定白名单税率之一
    if base == _ZERO and tax == _ZERO:
        return base, tax, Decimal("0.00")
    matched_rate: Decimal | None = None
    for cand in sorted(STATUTORY_VAT_RATES):
        if abs(tax - _q2(base * cand)) <= _PENNY_TOL:
            matched_rate = cand
            break
    if matched_rate is None:
        raise InvariantError(
            f"增值税申报税额 {tax} 与计税依据 {base} 不匹配任何中国法定增值税率（0%/1%/3%/6%/9%/13%）",
            code="VAT_FORMULA_MISMATCH",
        )
    if matched_rate > _ZERO and tax <= _ZERO:
        raise InvariantError("增值税实缴税额必须大于零", code="INVALID_TAX_REMITTANCE")
    return base, tax, matched_rate


def _assert_no_sensitive_text(text: str, field_label: str) -> None:
    for tok in _SENSITIVE_TEXT_TOKENS:
        if tok in text:
            raise InvariantError(
                f"{field_label}包含商业底价或内部授信敏感字样「{tok}」，已依法拦截",
                code="SENSITIVE_TEXT_BLOCKED",
            )


def _has_machine_actor_prefix(value: str) -> bool:
    raw = str(value or "").strip().lower()
    return any(raw.startswith(pfx) for pfx in _MACHINE_ACTOR_PREFIXES)


def _resolve_actor_display_name(actor: Actor) -> str:
    """将当前经办/复核人员标识解析为持久化中文真实姓名，严禁落盘机器英文前缀。"""
    aid = str(actor.actor_id or "").strip()
    if aid in DEFAULT_STAFF_NAMES:
        return DEFAULT_STAFF_NAMES[aid]
    if aid.lower().startswith("system:"):
        return ""
    if aid and ":" not in aid and any("\u4e00" <= ch <= "\u9fff" for ch in aid):
        return aid
    return _ROLE_FALLBACK_STAFF_NAMES.get(actor.role, "税务经办专员")


def _format_appraisal_title(archive_id: str, source_doc_no: str, max_len: int = 24) -> str:
    """构造不超过 24 字符的鉴定案卷摘要，长凭证号采用中间省略以完整保留卷号与尾号。"""
    prefix = f"{archive_id}·"
    full = f"{prefix}{source_doc_no}"
    if len(full) <= max_len:
        return full
    budget = max_len - len(prefix)
    if budget <= 5:
        return full[:max_len]
    tail_len = min(8, max(4, budget // 2))
    head_len = max(1, budget - 1 - tail_len)
    return f"{prefix}{source_doc_no[:head_len]}…{source_doc_no[-tail_len:]}"


cn_tax_authority = Ontology(
    "cn_tax_authority",
    description="中国税务征管与数电票服务",
)


# =====================================================================
# 1. 外部标准水平协议（中文化本地契约投影）与外部人工协作者终端
# =====================================================================
class TaxAttestationStandingDTO(AttestationStandingDTO):
    """市场监管工商存续核验回执。"""

    subject_ref: str = field(description="核验主体标识")
    standing: str = field(description="工商存续状态")
    active: bool = field(description="是否正常存续")
    issuer_org: str = field(description="核验签发机关")
    verification_note: str = field(default="", description="核验结论说明")
    details: dict[str, Any] = field(default_factory=dict, description="工商核验明细")


class TaxClearingHouseProtocol(ClearingHouseProtocol):
    """国库清算与划缴网络：对接人行国库清算系统办理税款划缴入库、强制扣划、退税拨付及账户余额查询。"""

    @op
    def lock_escrow(
        self,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        commitment_ref: Annotated[str, field(description="关联业务单号")],
        payer_org: Annotated[str, field(description="付款机构")],
        payee_org: Annotated[str, field(description="收款机构")],
        amount: Annotated[Decimal, field(description="托管金额·元")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> EscrowLockDTO:
        """冻结清算担保资金：锁定双方履约担保余额。"""
        ...

    @op
    def release_escrow(
        self,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        claim_amount: Annotated[Decimal, field(description="实付解冻金额·元")],
        delivery_proof_ref: Annotated[str, field(default="", description="履约凭证号")] = "",
    ) -> EscrowLockDTO:
        """解冻支付清算担保资金：凭履约凭证完成清算划转。"""
        ...

    @op
    def refund_escrow(
        self,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        refund_amount: Annotated[Decimal, field(description="退回金额·元")],
        reason: Annotated[str, field(default="", description="退回原因")] = "",
    ) -> EscrowLockDTO:
        """退回清算担保资金：将未履约担保资金原路退回付款方。"""
        ...

    @op
    def transfer_direct(
        self,
        transfer_ref: Annotated[str, field(description="清算划缴流水号")],
        commitment_ref: Annotated[str, field(description="关联业务单号")],
        from_org: Annotated[str, field(description="付款机构")],
        to_org: Annotated[str, field(description="收款机构")],
        amount: Annotated[Decimal, field(description="划缴金额·元")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> ClearingTransferDTO:
        """执行国库清算直连划缴：完成税款入库、强制扣划或退税资金拨付。"""
        ...

    @op(readonly=True)
    def get_balance(
        self,
        org_id: Annotated[str, field(description="机构清算账号：查国库填国家金库某省分库")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> Decimal:
        """查询国库清算账户余额：只读核验企业或国库清算可用余额。"""
        ...


class TaxAttestationRegistryProtocol(AttestationRegistryProtocol):
    """市场监管工商存续核验：只读核验企业统一社会信用代码与工商存续状态。"""

    @op(readonly=True)
    def verify_standing(
        self,
        subject_ref: Annotated[str, field(description="信用代码或机构编码")],
    ) -> TaxAttestationStandingDTO:
        """核验企业工商存续状态：只读查验企业是否正常存续或已被吊销。"""
        ...


class TaxLegalAdvisorTerminal(AgentInterface):
    """税务法制与档案鉴定特邀专家终端：接收满期电子会计档案销毁鉴定待办并实名签报意见。"""

    @skill()
    def appraise_archive_disposal(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """特邀鉴定专家本人核验电子会计档案满十年法定保管期并出具鉴定回执。"""
        ...


class TaxpayerTerminal(AgentInterface):
    """外部纳税人办税与文书签收终端：接收涉税文书送达与红字确认通知待办，支持企业办税员签收或拒签退回。"""

    @skill()
    def notify_taxpayer_event(self, taxpayer_org: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部纳税人企业发送数电票、红字确认或税务稽查处理决定送达通知并获取签收或拒签回执。"""
        ...


cn_tax_authority.use(TaxClearingHouseProtocol, alias="ClearingHouseProtocol")
cn_tax_authority.use(TaxAttestationRegistryProtocol, alias="AttestationRegistryProtocol")
cn_tax_authority.use(TaxLegalAdvisorTerminal, trust="organ")
cn_tax_authority.use(TaxpayerTerminal, trust="organ")


# =====================================================================
# 2. 结构化协作回执值对象
# =====================================================================
class TaxCreditReviewReceipt(Value):
    """大额数电票授信调整法制复核回执。"""

    approved: bool = field(default=True, description="复核是否同意调整授信额度")
    review_note: str = field(default="已核验交易合同与申报记录，同意核定生效", description="法制复核意见")


class TaxArchiveAppraisalReceipt(Value):
    """电子会计档案满期销毁特邀专家实名鉴定回执。"""

    approved: bool = field(default=True, description="专家鉴定是否同意销毁")
    retention_verified: bool = field(default=True, description="已核验满足十年以上法定保管年限且无未结稽查")
    appraisal_note: str = field(default="经核验档案已满十年法定保管期且无未决涉税事项，同意销毁", description="专家鉴定结论")


class TaxCounterpartyAckReceipt(Value):
    """外部企业办税终端文书送达回执。"""

    acknowledged: bool = field(default=True, description="企业端是否已签收通知")
    event_type: str = field(default="涉税文书送达通知", description="通知事项类别")
    remark: str = field(default="已送达企业办税终端", description="签收回执说明")


# =====================================================================
# 3. 核心业务对象（主档 / 台账 / 单据 / 带机构前缀 WorkItem）
# =====================================================================
@cn_tax_authority.entity(kind="master")
class TaxPolicy(Entity):
    """税务征管与数电票政策参数版本：锁定大额授信复核阈值与十年档案底线，生效后防篡改。"""

    policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="TXPOL-", description="政策编号")
    name: str = field(description="政策名称")
    version_code: str = field(default="V1", description="政策版本号")
    credit_review_threshold: Decimal = field(default=Decimal("2000000.00"), description="大额授信调增人工复核阈值·元")
    min_archive_years: int = field(default=10, description="电子会计档案最低保管年限·不少于10年")
    late_fee_daily_rate: Decimal = field(default=Decimal("0.0005"), description="滞纳金日加收比例·万分之五")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    retired_at: datetime | None = field(default=None, nullable=True, description="废止时间")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "EFFECTIVE", "RETIRED"),
        choice_labels={"DRAFT": "草稿", "EFFECTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("EFFECTIVE",),
        "EFFECTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "草稿",
        "EFFECTIVE": "生效中",
        "RETIRED": "已废止",
    }


@cn_tax_authority.entity(kind="master")
class TaxpayerProfile(Entity):
    """纳税人资格与信用档案：记录统一社会信用代码、纳税人类型、纳税信用等级与欠税稽查余额。"""

    taxpayer_id: str = field(primary_key=True, auto_generate=True, id_prefix="TPY-", description="纳税人档案号")
    taxpayer_name: str = field(description="纳税人名称")
    taxpayer_type: str = field(
        default="GENERAL",
        choices=("GENERAL", "SMALL_SCALE"),
        choice_labels={"GENERAL": "一般纳税人", "SMALL_SCALE": "小规模纳税人"},
        description="纳税人类型",
    )
    credit_grade: str = field(
        default="M",
        choices=("A", "B", "M", "C", "D"),
        choice_labels=_CREDIT_GRADE_LABELS,
        description="纳税信用等级",
    )
    standing_verified: bool = field(default=False, description="工商核验通过")
    unpaid_audit_balance: Decimal = field(default=_ZERO, description="稽查欠款·元")
    uscc: str = field(index=True, description="统一社会信用代码")
    taxpayer_org: str = field(index=True, description="纳税人编码")
    unpaid_tax_balance: Decimal = field(default=_ZERO, description="欠税余额·元")
    internal_risk_remark: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="内部风险备注",
    )
    tax_bureau_org: str = field(default=DEFAULT_TAX_BUREAU_ORG, description="主管税务机关")
    registered_at: datetime | None = field(default=None, nullable=True, description="登记时间")
    deregistered_at: datetime | None = field(default=None, nullable=True, description="注销认定时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "SUSPENDED", "DEREGISTERED", "REVOKED"),
        choice_labels={
            "ACTIVE": "正常存续",
            "SUSPENDED": "暂停开票",
            "DEREGISTERED": "已注销登记",
            "REVOKED": "已认定非正常户",
        },
        description="税务登记状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("SUSPENDED", "DEREGISTERED", "REVOKED"),
        "SUSPENDED": ("ACTIVE", "DEREGISTERED", "REVOKED"),
        "DEREGISTERED": (),
        "REVOKED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "正常存续",
        "SUSPENDED": "暂停开票",
        "DEREGISTERED": "已注销登记",
        "REVOKED": "已认定非正常户",
    }


@cn_tax_authority.entity(kind="ledger")
class CreditLimitLedger(Entity):
    """数电票月度授信额度台账：严格守护已开具净额与冻结额不超当期生效授信额度。"""

    credit_id: str = field(primary_key=True, auto_generate=True, id_prefix="CRD-", description="授信台账")
    taxpayer_name: str = field(default="", description="纳税人名称")
    taxpayer_id: Ref[TaxpayerProfile] = field(index=True, description="纳税人档案号")
    tax_period: str = field(index=True, description="开票所属期")
    approved_limit: Decimal = field(default=_ZERO, description="当期授信额度·元")
    used_amount: Decimal = field(default=_ZERO, description="已开具净额·元")
    frozen_amount: Decimal = field(default=_ZERO, description="在途冻结额·元")
    version_no: str = field(default="V1", description="额度版本号")
    updated_at: datetime | None = field(default=None, nullable=True, description="更新时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "FROZEN", "CLOSED"),
        choice_labels={"ACTIVE": "正常启用", "FROZEN": "风控冻结", "CLOSED": "已期结关闭"},
        description="授信台账状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("FROZEN", "CLOSED"),
        "FROZEN": ("ACTIVE", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "正常启用",
        "FROZEN": "风控冻结",
        "CLOSED": "已期结关闭",
    }


@cn_tax_authority.entity(kind="document")
class CreditAdjustmentOrder(Entity):
    """数电票授信额度调整单：未生效前严禁预支增量，调减严禁低于已用额度，大额调增须双人复核。"""

    order_id: str = field(primary_key=True, auto_generate=True, id_prefix="ADJ-", description="授信调整单号")
    taxpayer_name: str = field(default="", description="纳税人名称")
    delta_amount: Decimal = field(default=_ZERO, description="额度调整额·元")
    target_limit: Decimal = field(default=_ZERO, description="调整后额度·元")
    maker_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="经办核定人")
    reviewer_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="法制复核人")
    reason: str = field(default="", description="额度调整事由")
    reject_reason: str = field(default="", description="复核驳回理由")
    decided_at: datetime | None = field(default=None, nullable=True, description="审批决定时间")
    credit_id: Ref[CreditLimitLedger] = field(index=True, description="授信台账")
    taxpayer_id: Ref[TaxpayerProfile] = field(index=True, description="纳税人档案号")
    created_at: datetime | None = field(default=None, nullable=True, description="创建时间")
    status: str = field(
        default="PENDING_REVIEW",
        choices=("PENDING_REVIEW", "EFFECTIVE", "REJECTED"),
        choice_labels={"PENDING_REVIEW": "待法制复核", "EFFECTIVE": "已生效", "REJECTED": "已驳回"},
        description="调整单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_REVIEW": ("EFFECTIVE", "REJECTED"),
        "EFFECTIVE": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_REVIEW": "待法制复核",
        "EFFECTIVE": "已生效",
        "REJECTED": "已驳回",
    }


@cn_tax_authority.entity(kind="document")
class BlueInvoice(Entity):
    """蓝字数电票凭证：不可变价税分离法定票面凭证，追踪累计红字冲红余额。"""

    invoice_no: str = field(primary_key=True, auto_generate=True, id_prefix="BFP-", description="发票号码")
    tax_period: str = field(index=True, description="开票所属期")
    vat_rate: Decimal = field(choice_labels=_VAT_RATE_LABELS, description="税率")
    taxable_base: Decimal = field(description="不含税额·元")
    tax_amount: Decimal = field(description="税额·元")
    total_amount: Decimal = field(description="价税合计·元")
    red_offset_total: Decimal = field(default=_ZERO, description="已冲红·元")
    buyer_name: str = field(description="购方名称")
    issued_at: datetime | None = field(default=None, nullable=True, description="开具时间")
    seller_taxpayer_id: Ref[TaxpayerProfile] = field(index=True, description="销方纳税人")
    buyer_uscc: str = field(description="购方信用代码")
    credit_id: Ref[CreditLimitLedger] = field(index=True, description="授信台账")
    tax_category_code: str = field(default="1060512", description="税收分类编码")
    red_offset_base: Decimal = field(default=_ZERO, description="冲红不含税·元")
    red_offset_tax: Decimal = field(default=_ZERO, description="冲红税额·元")
    status: str = field(
        default="ISSUED",
        choices=("ISSUED", "PARTIAL_RED", "FULL_RED"),
        choice_labels={"ISSUED": "正常已开具", "PARTIAL_RED": "部分冲红", "FULL_RED": "全额冲红"},
        description="发票状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ISSUED": ("PARTIAL_RED", "FULL_RED"),
        "PARTIAL_RED": ("FULL_RED",),
        "FULL_RED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ISSUED": "正常已开具",
        "PARTIAL_RED": "部分冲红",
        "FULL_RED": "全额冲红",
    }


@cn_tax_authority.entity(kind="document")
class RedInfoConfirmation(Entity):
    """红字信息确认单：限定标准冲红代码，严禁未确认开红票或超原蓝字剩余可冲红金额。"""

    confirm_no: str = field(primary_key=True, auto_generate=True, id_prefix="HZQ-", description="红字确认单号")
    blue_invoice_no: Ref[BlueInvoice] = field(index=True, description="原蓝字发票号")
    reason_code: str = field(
        default="02_RETURN",
        choices=("01_ERR", "02_RETURN", "03_ABORT", "04_ALLOWANCE"),
        choice_labels={
            "01_ERR": "01-开票有误",
            "02_RETURN": "02-销货退回",
            "03_ABORT": "03-服务中止",
            "04_ALLOWANCE": "04-销售折让",
        },
        description="法定冲红原因",
    )
    vat_rate: Decimal = field(choice_labels=_VAT_RATE_LABELS, description="税率")
    offset_base: Decimal = field(description="冲红不含税·元")
    offset_tax: Decimal = field(description="冲红税额·元")
    offset_total: Decimal = field(description="冲红合计·元")
    submitted_at: datetime | None = field(default=None, nullable=True, description="提交确认时间")
    decided_at: datetime | None = field(default=None, nullable=True, description="审批决定时间")
    status: str = field(
        default="PENDING_CONFIRM",
        choices=("PENDING_CONFIRM", "CONFIRMED", "ISSUED_RED", "REJECTED", "EXPIRED"),
        choice_labels={
            "PENDING_CONFIRM": "待对方确认",
            "CONFIRMED": "已确认待开红票",
            "ISSUED_RED": "已开具红字发票",
            "REJECTED": "已拒收驳回",
            "EXPIRED": "已超时失效",
        },
        description="确认单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_CONFIRM": ("CONFIRMED", "REJECTED", "EXPIRED"),
        "CONFIRMED": ("ISSUED_RED",),
        "ISSUED_RED": (),
        "REJECTED": (),
        "EXPIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_CONFIRM": "待对方确认",
        "CONFIRMED": "已确认待开红票",
        "ISSUED_RED": "已开具红字发票",
        "REJECTED": "已拒收驳回",
        "EXPIRED": "已超时失效",
    }


@cn_tax_authority.entity(kind="document")
class RedInvoice(Entity):
    """红字数电票凭证：凭已确认红字信息确认单生成，一一对应并同步释放授信已用净额。"""

    red_invoice_no: str = field(primary_key=True, auto_generate=True, id_prefix="RFP-", description="红票号码")
    confirm_no: Ref[RedInfoConfirmation] = field(index=True, description="红字确认单号")
    blue_invoice_no: Ref[BlueInvoice] = field(index=True, description="原蓝字发票号")
    seller_taxpayer_id: Ref[TaxpayerProfile] = field(index=True, description="销方纳税人")
    vat_rate: Decimal = field(choice_labels=_VAT_RATE_LABELS, description="税率")
    offset_base: Decimal = field(description="冲红不含税·元")
    offset_tax: Decimal = field(description="冲红税额·元")
    offset_total: Decimal = field(description="冲红合计·元")
    issued_at: datetime | None = field(default=None, nullable=True, description="开具时间")


@cn_tax_authority.entity(kind="ledger")
class FiscalCollectionLedger(Entity):
    """国库税款征缴与退税拨付总账：按财政年度守恒汇总申报入库、稽查追缴与公共拨付。"""

    ledger_id: str = field(primary_key=True, auto_generate=True, id_prefix="FCL-", description="征收总账")
    fiscal_year: str = field(index=True, description="财政年度")
    total_tax_collected: Decimal = field(default=_ZERO, description="累计申报入库·元")
    total_audit_collected: Decimal = field(default=_ZERO, description="累计稽查罚没·元")
    total_disbursed: Decimal = field(default=_ZERO, description="累计退税拨付·元")
    net_treasury_balance: Decimal = field(default=_ZERO, description="国库净入库余额·元")
    last_entry_at: datetime | None = field(default=None, nullable=True, description="最新记账时间")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "CLOSED"),
        choice_labels={"ACTIVE": "运行记账中", "CLOSED": "年度决算关闭"},
        description="总账状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("CLOSED",),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "运行记账中",
        "CLOSED": "年度决算关闭",
    }


@cn_tax_authority.entity(kind="document")
class TaxRemittanceReceipt(Entity):
    """纳税申报与税款入库凭证：承载内部增值税进销项抵扣申报、企业所得税申报及跨机构协议缴税。"""

    remittance_ref: str = field(primary_key=True, auto_generate=True, id_prefix="TAX-", description="凭证号")
    taxpayer_org: str = field(index=True, description="纳税人编码")
    tax_type: str = field(index=True, choice_labels=_TAX_TYPE_LABELS, description="申报税种")
    period: str = field(index=True, description="税款所属期")
    tax_amount: Decimal = field(description="税额·元")
    taxable_base: Decimal = field(description="不含税额·元")
    input_tax_credit: Decimal = field(default=_ZERO, description="进项抵扣·元")
    collected_at: datetime | None = field(default=None, nullable=True, description="入库时间")
    output_tax_amount: Decimal = field(default=_ZERO, description="销项税额·元")
    ledger_id: Ref[FiscalCollectionLedger] = field(index=True, description="征收总账")
    vat_rate: Decimal | None = field(default=None, nullable=True, choice_labels=_TAX_RATE_LABELS, description="税率")
    currency: str = field(
        default="CNY",
        choices=("CNY", "USD", "EUR", "HKD"),
        choice_labels=_CURRENCY_LABELS,
        description="结算币种",
    )
    filed_at: datetime | None = field(default=None, nullable=True, description="申报时间")
    status: str = field(
        default="FILED",
        choices=("FILED", "COLLECTED", "VOIDED"),
        choice_labels={
            "FILED": "已申报待入库",
            "COLLECTED": "已清分入库",
            "VOIDED": "已作废",
            "filed": "已申报待入库",
            "collected": "已清分入库",
            "voided": "已作废",
        },
        description="申报状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "FILED": ("COLLECTED", "VOIDED"),
        "COLLECTED": (),
        "VOIDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "FILED": "已申报待入库",
        "COLLECTED": "已清分入库",
        "VOIDED": "已作废",
        "filed": "已申报待入库",
        "collected": "已清分入库",
        "voided": "已作废",
    }


@cn_tax_authority.entity(kind="document")
class FiscalDisbursementOrder(Entity):
    """退税与公共财政转移支付拨付单：核验后经清算网络执行拨付并计入总账。"""

    disbursement_ref: str = field(primary_key=True, auto_generate=True, id_prefix="DISB-", description="退税拨付单号")
    ledger_id: Ref[FiscalCollectionLedger] = field(index=True, description="征收总账")
    recipient_org: str = field(index=True, description="受款机构编码")
    program_code: str = field(choice_labels=_DISBURSEMENT_PROGRAM_LABELS, description="退税拨付项目")
    amount: Decimal = field(description="拨付金额·元")
    currency: str = field(
        default="CNY",
        choices=("CNY", "USD", "EUR", "HKD"),
        choice_labels=_CURRENCY_LABELS,
        description="结算币种",
    )
    created_at: datetime | None = field(default=None, nullable=True, description="创建时间")
    disbursed_at: datetime | None = field(default=None, nullable=True, description="实际拨付时间")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "DISBURSED", "CANCELLED"),
        choice_labels={
            "DRAFT": "待审批拨付",
            "DISBURSED": "已拨付完成",
            "CANCELLED": "已取消",
            "draft": "待审批拨付",
            "disbursed": "已拨付完成",
            "cancelled": "已取消",
        },
        description="拨付状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("DISBURSED", "CANCELLED"),
        "DISBURSED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "待审批拨付",
        "DISBURSED": "已拨付完成",
        "CANCELLED": "已取消",
        "draft": "待审批拨付",
        "disbursed": "已拨付完成",
        "cancelled": "已取消",
    }


@cn_tax_authority.entity(kind="ledger")
class ElectronicTaxArchive(Entity):
    """电子会计档案保管台账：强制法定保管年限不少于十年，到期鉴定与法制复核后方可销毁。"""

    archive_id: str = field(primary_key=True, auto_generate=True, id_prefix="ARC-", description="档案卷号")
    source_doc_type: str = field(
        default="BLUE_INVOICE",
        choices=("BLUE_INVOICE", "RED_INVOICE", "TAX_RECEIPT", "AUDIT_CASE"),
        choice_labels={
            "BLUE_INVOICE": "蓝字数电票",
            "RED_INVOICE": "红字数电票",
            "TAX_RECEIPT": "纳税申报入库凭证",
            "AUDIT_CASE": "税务稽查决定文书",
        },
        description="凭证类别",
    )
    source_doc_no: str = field(index=True, description="归档凭证号")
    taxpayer_org: str = field(index=True, description="纳税人编码")
    retention_years: int = field(default=10, description="年限")
    retention_expires_at: datetime | None = field(default=None, nullable=True, description="保管到期时间")
    appraisal_passed: bool = field(default=False, description="专家鉴定")
    legal_approved_by: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="法制审批人")
    destroyed_at: datetime | None = field(default=None, nullable=True, description="销毁时间")
    archived_at: datetime | None = field(default=None, nullable=True, description="归档时间")
    content_digest: str = field(description="档案摘要")
    status: str = field(
        default="ARCHIVED",
        choices=("ARCHIVED", "APPRAISAL_PENDING", "APPROVED_FOR_DESTROY", "DESTROYED"),
        choice_labels={
            "ARCHIVED": "在库保管中",
            "APPRAISAL_PENDING": "满期销毁鉴定中",
            "APPROVED_FOR_DESTROY": "已批准待销毁",
            "DESTROYED": "已合规销毁",
        },
        description="保管状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ARCHIVED": ("APPRAISAL_PENDING",),
        "APPRAISAL_PENDING": ("ARCHIVED", "APPROVED_FOR_DESTROY"),
        "APPROVED_FOR_DESTROY": ("DESTROYED",),
        "DESTROYED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ARCHIVED": "在库保管中",
        "APPRAISAL_PENDING": "满期销毁鉴定中",
        "APPROVED_FOR_DESTROY": "已批准待销毁",
        "DESTROYED": "已合规销毁",
    }


@cn_tax_authority.entity(kind="document")
class TaxAuditCase(Entity):
    """税务稽查案件单：承载立案取证、补税滞纳金罚款裁定、强制划缴与二道防线法制复议。"""

    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="AUD-", description="稽查案号")
    taxpayer_name: str = field(default="", description="纳税人名称")
    period: str = field(index=True, description="税款所属期")
    evaded_tax: Decimal = field(default=_ZERO, description="少缴税款·元")
    late_fee: Decimal = field(default=_ZERO, description="滞纳金·元")
    fine_amount: Decimal = field(default=_ZERO, description="罚款·元")
    total_due: Decimal = field(default=_ZERO, description="应缴合计·元")
    collected_amount: Decimal = field(default=_ZERO, description="已清偿·元")
    notice_delivery_status: str = field(
        default="NOT_REQUIRED",
        choices=("NOT_REQUIRED", "PENDING", "DELIVERED", "REFUSED"),
        choice_labels={
            "NOT_REQUIRED": "无需送达",
            "PENDING": "待签收送达",
            "DELIVERED": "已签收送达",
            "REFUSED": "拒签退回待重发",
        },
        description="文书送达状态",
    )
    decision_no: str = field(default="", description="决定书编号")
    internal_clue_note: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="内部案源线索",
    )
    taxpayer_id: Ref[TaxpayerProfile] = field(index=True, description="纳税人档案号")
    ledger_id: Ref[FiscalCollectionLedger] = field(index=True, description="征收总账")
    verified_tax_due: Decimal = field(description="核定应纳税额·元")
    declared_tax_paid: Decimal = field(description="原申报已缴额·元")
    enforced_levy_amount: Decimal = field(default=_ZERO, description="强制划缴·元")
    enforced_levy_count: int = field(default=0, description="强制划缴次数")
    voluntary_payment_count: int = field(default=0, description="主动补缴次数")
    finding_note: str = field(default="", description="稽查审理结论")
    tax_bureau_org: str = field(default=DEFAULT_TAX_BUREAU_ORG, rls_tag=True, description="主管税务机关")
    opened_at: datetime | None = field(default=None, nullable=True, description="立案时间")
    assessed_at: datetime | None = field(default=None, nullable=True, description="决定下达时间")
    settled_at: datetime | None = field(default=None, nullable=True, description="结案撤销时间")
    prior_credit_grade: str = field(
        default="",
        choice_labels=_CREDIT_GRADE_LABELS,
        description="处罚前信用等级",
    )
    status: str = field(
        default="OPEN",
        choices=("OPEN", "CLEARED", "ASSESSED", "ENFORCING", "SETTLED", "REVOKED_BY_REVIEW"),
        choice_labels={
            "OPEN": "立案检查中",
            "CLEARED": "核查合规结案",
            "ASSESSED": "已下达处罚决定",
            "ENFORCING": "强制执行追缴中",
            "SETTLED": "已全额清偿结案",
            "REVOKED_BY_REVIEW": "法制复议撤销",
        },
        description="稽查案件状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("CLEARED", "ASSESSED"),
        "ASSESSED": ("ENFORCING", "SETTLED", "REVOKED_BY_REVIEW"),
        "ENFORCING": ("SETTLED",),
        "CLEARED": (),
        "SETTLED": (),
        "REVOKED_BY_REVIEW": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "立案检查中",
        "CLEARED": "核查合规结案",
        "ASSESSED": "已下达处罚决定",
        "ENFORCING": "强制执行追缴中",
        "SETTLED": "已全额清偿结案",
        "REVOKED_BY_REVIEW": "法制复议撤销",
    }


# =====================================================================
# 4. 跨岗位与外部终端协作待办（带 Tax 机构前缀全局唯一类名）
# =====================================================================
@cn_tax_authority.entity
class TaxCreditReviewWorkItem(WorkItem):
    """大额数电票授信调整法制复核待办：自动交接至二道防线法制复议与复核岗审批。"""

    __result_model__ = TaxCreditReviewReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="TXCRW-", description="任务编号")
    order_id: Ref[CreditAdjustmentOrder] = field(index=True, description="授信调整单号")
    review_title: str = field(default="", description="复核单据摘要")
    taxpayer_name: str = field(default="", description="纳税人名称")
    delta_amount: Decimal = field(default=_ZERO, description="额度调整额·元")


@cn_tax_authority.entity
class TaxArchiveAppraisalWorkItem(WorkItem):
    """满期电子会计档案销毁鉴定待办：定向投递至实名特邀专家终端个人收件箱。"""

    __result_model__ = TaxArchiveAppraisalReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="TXAAW-", description="任务编号")
    archive_id: Ref[ElectronicTaxArchive] = field(index=True, description="档案卷号")
    appraisal_title: str = field(default="", description="鉴定案卷摘要")
    taxpayer_name: str = field(default="", description="纳税人名称")
    source_doc_no: str = field(default="", description="归档凭证号")
    appraisal_approved: bool = field(default=False, description="鉴定核销结论")


@cn_tax_authority.entity
class TaxAuditNoticeWorkItem(WorkItem):
    """外部纳税人涉税文书送达待办：向零信任企业办税终端送达红字或稽查决定通知。"""

    __result_model__ = TaxCounterpartyAckReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="TXNTW-", description="任务编号")
    case_id: Ref[TaxAuditCase] | None = field(default=None, nullable=True, index=True, description="稽查案号")
    notice_title: str = field(default="", description="送达文书摘要")
    taxpayer_name: str = field(default="", description="纳税人名称")
    taxpayer_org: str = field(index=True, description="纳税人编码")
    ref_doc_no: str = field(default="", description="关联单据编号")
    notice_kind: str = field(default="", description="通知类别")


# 严防非状态字段（如税率小数 "0"/"0.00" 或单字母信用等级 "A"/"B"）的 choice_labels 混入实体
# __oo_state_labels__，避免校验拦截提示中的数字、百分号或信用等级文字被误替换（字段级 choice_labels 完整保留）。
for _ent_cls in cn_tax_authority.entities.values():
    _decl_st = _ent_cls.__dict__.get("__state_labels__")
    if isinstance(_decl_st, dict):
        _ent_cls.__oo_state_labels__ = {str(k): str(v) for k, v in _decl_st.items()}
    elif not issubclass(_ent_cls, WorkItem) and not getattr(_ent_cls, "__oo_transitions__", None):
        _ent_cls.__oo_state_labels__ = {}


# =====================================================================
# 5. 共用辅助函数（台账单调时钟、活跃总账获取与 DTO 映射）
# =====================================================================
def _monotonic_fiscal_now(tx: TxContext, ledger: FiscalCollectionLedger) -> datetime:
    cur = _as_utc(tx.now)
    if ledger.last_entry_at is None:
        return cur
    prev = _as_utc(ledger.last_entry_at)
    return cur if cur >= prev else prev


def _monotonic_credit_now(tx: TxContext, credit: CreditLimitLedger) -> datetime:
    cur = _as_utc(tx.now)
    if credit.updated_at is None:
        return cur
    prev = _as_utc(credit.updated_at)
    return cur if cur >= prev else prev


def _latest_effective_policy(tx: TxContext) -> TaxPolicy | None:
    eff_policies = tx.query(TaxPolicy, status="EFFECTIVE")
    if not eff_policies:
        return None
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return max(
        eff_policies,
        key=lambda p: (_as_utc(p.effective_from) if p.effective_from is not None else epoch, p.policy_id),
    )


def _get_or_open_active_ledger(tx: TxContext, period_hint: str = "") -> FiscalCollectionLedger:
    hint = period_hint.strip()
    fy = hint[:4] if len(hint) >= 4 and hint[:4].isdigit() else str(_as_utc(tx.now).year)
    same_year = tx.query(FiscalCollectionLedger, fiscal_year=fy)
    if same_year:
        for led in same_year:
            if led.status == "ACTIVE":
                return led
        raise InvariantError(
            f"{fy} 财政年度征收总账（{same_year[0].ledger_id}）已完成年度决算关闭，严禁重开同年度总账或继续记账",
            code="FISCAL_YEAR_ALREADY_CLOSED",
        )
    if not hint:
        actives = tx.query(FiscalCollectionLedger, status="ACTIVE")
        if actives:
            return actives[0]
    led = FiscalCollectionLedger(
        ledger_id=tx.generate_id(FiscalCollectionLedger),
        fiscal_year=fy,
        last_entry_at=_as_utc(tx.now),
        status="ACTIVE",
    )
    tx.add(led)
    return led


def _to_remittance_dto(rec: TaxRemittanceReceipt) -> TaxRemittanceDTO:
    return TaxRemittanceDTO(
        remittance_ref=rec.remittance_ref,
        taxpayer_org=rec.taxpayer_org,
        tax_type=rec.tax_type,
        period=rec.period,
        taxable_base=_q2(rec.taxable_base),
        tax_amount=_q2(rec.tax_amount),
        currency=rec.currency,
        status=rec.status.lower(),
    )


def _to_disbursement_dto(doc: FiscalDisbursementOrder) -> FiscalDisbursementDTO:
    return FiscalDisbursementDTO(
        disbursement_ref=doc.disbursement_ref,
        recipient_org=doc.recipient_org,
        program_code=doc.program_code,
        amount=_q2(doc.amount),
        currency=doc.currency,
        status=doc.status.lower(),
    )


# =====================================================================
# 6. 全局中国法定业务红线（@invariant）
# =====================================================================
@cn_tax_authority.invariant(
    code="CN_TAX_POLICY_STATUTORY_FLOOR",
    description="税务政策参数法定底线：电子档案最低保管年限不得少于10年，大额复核阈值必须为正",
)
def inv_tax_policy_statutory_floor(ctx: ReadContext) -> None:
    for pol in ctx.query(TaxPolicy):
        if pol.min_archive_years < MIN_ARCHIVE_RETENTION_YEARS:
            raise InvariantError(
                f"政策 {pol.policy_id} 设定档案保管年限 {pol.min_archive_years} 年低于中国法定 10 年底线",
                code="POLICY_ARCHIVE_YEARS_TOO_SHORT",
            )
        if pol.credit_review_threshold <= _ZERO:
            raise InvariantError(f"政策 {pol.policy_id} 大额授信复核阈值必须大于零", code="POLICY_THRESHOLD_INVALID")
        if pol.late_fee_daily_rate < _ZERO:
            raise InvariantError(f"政策 {pol.policy_id} 滞纳金日率不得为负", code="POLICY_LATE_FEE_INVALID")


@cn_tax_authority.invariant(
    code="CN_CREDIT_LIMIT_CONSERVATION",
    description="数电票授信额度守恒与实名审批留痕：已开具净额与冻结额均非负且合计严格不超当期生效授信额度，调整单经办/复核人严禁落盘机器前缀",
)
def inv_credit_limit_conservation(ctx: ReadContext) -> None:
    for cr in ctx.query(CreditLimitLedger):
        if cr.approved_limit < _ZERO or cr.used_amount < _ZERO or cr.frozen_amount < _ZERO:
            raise InvariantError(f"授信台账 {cr.credit_id} 出现负数余额", code="CREDIT_NEGATIVE_BALANCE")
        if _q2(cr.used_amount + cr.frozen_amount) > _q2(cr.approved_limit):
            raise InvariantError(
                f"授信台账 {cr.credit_id} 已开具净额与冻结额合计超过当期生效授信额度 {cr.approved_limit}",
                code="CREDIT_LIMIT_EXCEEDED",
            )
        if cr.status == "CLOSED" and cr.frozen_amount != _ZERO:
            raise InvariantError(f"已关闭授信台账 {cr.credit_id} 不得保留未释放冻结额度", code="CLOSED_CREDIT_HAS_FROZEN")
    for ord_item in ctx.query(CreditAdjustmentOrder):
        if ord_item.maker_actor_id and _has_machine_actor_prefix(ord_item.maker_actor_id):
            raise InvariantError(
                f"授信调整单 {ord_item.order_id} 经办核定人严禁写入机器标识「{ord_item.maker_actor_id}」",
                code="MACHINE_APPROVER_FORBIDDEN",
            )
        if ord_item.reviewer_actor_id and _has_machine_actor_prefix(ord_item.reviewer_actor_id):
            raise InvariantError(
                f"授信调整单 {ord_item.order_id} 法制复核人严禁写入机器标识「{ord_item.reviewer_actor_id}」",
                code="MACHINE_APPROVER_FORBIDDEN",
            )


@cn_tax_authority.invariant(
    code="CN_VAT_AND_INVOICE_CONSERVATION",
    description="中国增值税法定税率白名单、小规模纳税人税率互斥、销项减进项核验及红字在途冻结不超原蓝字守恒",
)
def inv_vat_and_invoice_conservation(ctx: ReadContext) -> None:
    tp_type_by_id: dict[str, str] = {}
    tp_type_by_org: dict[str, str] = {}
    for tp in ctx.query(TaxpayerProfile):
        tp_type_by_id[tp.taxpayer_id] = tp.taxpayer_type
        tp_type_by_org[tp.taxpayer_org] = tp.taxpayer_type

    red_sum_by_blue: dict[str, Decimal] = {}
    seen_confirms: set[str] = set()
    for red in ctx.query(RedInvoice):
        _assert_statutory_vat(red.offset_base, red.vat_rate, red.offset_tax)
        if _q2(red.offset_base + red.offset_tax) != _q2(red.offset_total) or red.offset_total <= _ZERO:
            raise InvariantError(f"红字数电票 {red.red_invoice_no} 价税合计校验失败", code="RED_INVOICE_TOTAL_MISMATCH")
        if red.confirm_no in seen_confirms:
            raise InvariantError(f"红字信息确认单 {red.confirm_no} 存在重复开具红字发票", code="DUPLICATE_RED_FOR_CONFIRM")
        seen_confirms.add(red.confirm_no)
        red_sum_by_blue[red.blue_invoice_no] = _q2(red_sum_by_blue.get(red.blue_invoice_no, _ZERO) + red.offset_total)

    inflight_base_by_blue: dict[str, Decimal] = {}
    inflight_tax_by_blue: dict[str, Decimal] = {}
    inflight_total_by_blue: dict[str, Decimal] = {}
    for conf in ctx.query(RedInfoConfirmation):
        _assert_statutory_vat(conf.offset_base, conf.vat_rate, conf.offset_tax)
        if _q2(conf.offset_base + conf.offset_tax) != _q2(conf.offset_total) or conf.offset_total <= _ZERO:
            raise InvariantError(f"红字确认单 {conf.confirm_no} 价税合计非法", code="RED_CONFIRM_TOTAL_MISMATCH")
        if conf.status in ("PENDING_CONFIRM", "CONFIRMED"):
            inflight_base_by_blue[conf.blue_invoice_no] = _q2(
                inflight_base_by_blue.get(conf.blue_invoice_no, _ZERO) + conf.offset_base
            )
            inflight_tax_by_blue[conf.blue_invoice_no] = _q2(
                inflight_tax_by_blue.get(conf.blue_invoice_no, _ZERO) + conf.offset_tax
            )
            inflight_total_by_blue[conf.blue_invoice_no] = _q2(
                inflight_total_by_blue.get(conf.blue_invoice_no, _ZERO) + conf.offset_total
            )

    for blue in ctx.query(BlueInvoice):
        _assert_statutory_vat(blue.taxable_base, blue.vat_rate, blue.tax_amount)
        if (
            tp_type_by_id.get(blue.seller_taxpayer_id) == "SMALL_SCALE"
            and _norm_vat_rate(blue.vat_rate) not in SMALL_SCALE_VAT_RATES
        ):
            raise InvariantError(
                f"蓝字数电票 {blue.invoice_no} 销方为小规模纳税人，严禁开具一般纳税人适用税率 {blue.vat_rate}",
                code="SMALL_SCALE_RATE_MISMATCH",
            )
        if _q2(blue.taxable_base + blue.tax_amount) != _q2(blue.total_amount) or blue.total_amount <= _ZERO:
            raise InvariantError(f"蓝字数电票 {blue.invoice_no} 价税合计与不含税加税额不平", code="BLUE_INVOICE_TOTAL_MISMATCH")
        if blue.red_offset_total < _ZERO or blue.red_offset_tax < _ZERO or blue.red_offset_base < _ZERO:
            raise InvariantError(f"蓝字数电票 {blue.invoice_no} 累计冲红额不可为负", code="RED_OFFSET_NEGATIVE")
        if blue.red_offset_total > blue.total_amount or blue.red_offset_tax > blue.tax_amount or blue.red_offset_base > blue.taxable_base:
            raise InvariantError(
                f"蓝字数电票 {blue.invoice_no} 累计红字冲红超过原蓝字票面金额",
                code="RED_OFFSET_EXCEEDS_BLUE",
            )
        actual_red = red_sum_by_blue.get(blue.invoice_no, _ZERO)
        if _q2(blue.red_offset_total) != actual_red:
            raise InvariantError(
                f"蓝字数电票 {blue.invoice_no} 累计冲红额 {blue.red_offset_total} 与红字发票明细合计 {actual_red} 不平",
                code="RED_OFFSET_LEDGER_DRIFT",
            )
        inf_base = inflight_base_by_blue.get(blue.invoice_no, _ZERO)
        inf_tax = inflight_tax_by_blue.get(blue.invoice_no, _ZERO)
        inf_total = inflight_total_by_blue.get(blue.invoice_no, _ZERO)
        if (
            _q2(blue.red_offset_total + inf_total) > _q2(blue.total_amount)
            or _q2(blue.red_offset_tax + inf_tax) > _q2(blue.tax_amount)
            or _q2(blue.red_offset_base + inf_base) > _q2(blue.taxable_base)
        ):
            raise InvariantError(
                f"蓝字数电票 {blue.invoice_no} 已冲红与在途红字信息确认单合计超过原蓝字可冲红金额",
                code="RED_OFFSET_EXCEEDS_BLUE",
            )

    for rec in ctx.query(TaxRemittanceReceipt):
        if rec.input_tax_credit < _ZERO or rec.output_tax_amount < _ZERO:
            raise InvariantError(f"税单 {rec.remittance_ref} 销项税额或进项抵扣额不可为负", code="INVALID_INPUT_TAX_CREDIT")
        if rec.vat_rate is not None:
            rate = _norm_vat_rate(rec.vat_rate)
            if _is_cit_tax_type(rec.tax_type):
                if rate not in STATUTORY_CIT_RATES:
                    raise InvariantError(
                        f"企业所得税税率 {rate} 不属于中国法定税率白名单（5%/10%/15%/20%/25%）",
                        code="INVALID_STATUTORY_CIT_RATE",
                    )
                if _q2(rec.input_tax_credit) > _ZERO:
                    raise InvariantError(
                        f"企业所得税税单 {rec.remittance_ref} 严禁填报增值税进项抵扣",
                        code="INVALID_INPUT_TAX_CREDIT",
                    )
                expected_cit = _q2(_q2(rec.taxable_base) * rate)
                if abs(_q2(rec.tax_amount) - expected_cit) > _PENNY_TOL:
                    raise InvariantError(
                        f"企业所得税税单 {rec.remittance_ref} 核对不平：应纳税所得额 {rec.taxable_base} × 税率 {rate} 应纳税额 {expected_cit}，实报 {rec.tax_amount}",
                        code="CIT_FORMULA_MISMATCH",
                    )
            else:
                if rate not in STATUTORY_VAT_RATES:
                    raise InvariantError(
                        f"税率 {rate} 不属于中国法定增值税税率白名单（0%/1%/3%/6%/9%/13%）",
                        code="INVALID_STATUTORY_VAT_RATE",
                    )
                if tp_type_by_org.get(rec.taxpayer_org) == "SMALL_SCALE":
                    if rate not in SMALL_SCALE_VAT_RATES:
                        raise InvariantError(
                            f"小规模纳税人 {rec.taxpayer_org} 严禁按一般纳税人税率 {rate} 申报增值税",
                            code="SMALL_SCALE_RATE_MISMATCH",
                        )
                    if _q2(rec.input_tax_credit) > _ZERO:
                        raise InvariantError(
                            f"小规模纳税人 {rec.taxpayer_org} 适用简易计税，严禁抵扣进项税额",
                            code="SMALL_SCALE_NO_INPUT_CREDIT",
                        )
                expected_output = _q2(_q2(rec.taxable_base) * rate)
                expected_payable = _q2(max(_ZERO, expected_output - _q2(rec.input_tax_credit)))
                if abs(_q2(rec.tax_amount) - expected_payable) > _PENNY_TOL:
                    raise InvariantError(
                        f"税单 {rec.remittance_ref} 进销项勾稽不平：销项 {expected_output} 减进项 {rec.input_tax_credit} 应纳税额 {expected_payable}，实报 {rec.tax_amount}",
                        code="VAT_FORMULA_MISMATCH",
                    )


@cn_tax_authority.invariant(
    code="CN_ELECTRONIC_ARCHIVE_TEN_YEAR_FLOOR",
    description="电子会计档案法定保管年限不少于10年，严禁小于10年建档或未满10年及未经审批销毁",
)
def inv_electronic_archive_retention(ctx: ReadContext) -> None:
    for arc in ctx.query(ElectronicTaxArchive):
        if arc.retention_years < MIN_ARCHIVE_RETENTION_YEARS:
            raise InvariantError(
                f"电子会计档案 {arc.archive_id} 保管年限 {arc.retention_years} 年低于法定 10 年红线",
                code="ARCHIVE_RETENTION_TOO_SHORT",
            )
        if arc.archived_at is not None and arc.retention_expires_at is not None:
            min_until = _add_calendar_years(arc.archived_at, MIN_ARCHIVE_RETENTION_YEARS)
            if _as_utc(arc.retention_expires_at) < min_until:
                raise InvariantError(
                    f"电子会计档案 {arc.archive_id} 保管到期日早于归档满 10 年法定底线",
                    code="ARCHIVE_RETENTION_DATE_TOO_EARLY",
                )
        if arc.status in ("APPROVED_FOR_DESTROY", "DESTROYED"):
            if not arc.appraisal_passed or not arc.legal_approved_by.strip():
                raise InvariantError(
                    f"电子会计档案 {arc.archive_id} 未经满期专家鉴定与二道防线法制复核批准严禁放行或销毁",
                    code="ARCHIVE_DESTROY_UNAPPROVED",
                )
            if _has_machine_actor_prefix(arc.legal_approved_by):
                raise InvariantError(
                    f"电子会计档案 {arc.archive_id} 法制复核审批人严禁写入机器标识「{arc.legal_approved_by}」，必须记录真实复核人中文姓名",
                    code="MACHINE_APPROVER_FORBIDDEN",
                )
        if arc.status == "DESTROYED":
            if (
                arc.destroyed_at is None
                or arc.retention_expires_at is None
                or _as_utc(arc.destroyed_at) < _as_utc(arc.retention_expires_at)
            ):
                raise InvariantError(
                    f"电子会计档案 {arc.archive_id} 未满 10 年法定保管期严禁销毁",
                    code="ARCHIVE_RETENTION_NOT_EXPIRED",
                )


@cn_tax_authority.invariant(
    code="CN_AUDIT_CREDIT_AND_DEREGISTRATION_GUARD",
    description="税务稽查补税滞纳金罚款未清偿前严禁恢复A或B级纳税信用或注销税务登记",
)
def inv_audit_credit_and_deregistration_guard(ctx: ReadContext) -> None:
    expected_unpaid: dict[str, Decimal] = {}
    for c in ctx.query(TaxAuditCase):
        if (
            c.verified_tax_due < _ZERO
            or c.declared_tax_paid < _ZERO
            or c.evaded_tax < _ZERO
            or c.late_fee < _ZERO
            or c.fine_amount < _ZERO
            or c.collected_amount < _ZERO
        ):
            raise InvariantError(f"稽查案件 {c.case_id} 金额字段不可为负", code="AUDIT_CASE_NEGATIVE_AMOUNT")
        if c.status in ("ASSESSED", "ENFORCING", "SETTLED"):
            if _q2(c.evaded_tax + c.late_fee + c.fine_amount) != _q2(c.total_due):
                raise InvariantError(f"稽查案件 {c.case_id} 补税加滞纳金加罚款与应缴合计不平", code="AUDIT_TOTAL_MISMATCH")
            if c.collected_amount > c.total_due:
                raise InvariantError(f"稽查案件 {c.case_id} 实收金额超过应缴合计", code="AUDIT_OVER_COLLECTED")
        if c.status in ("ASSESSED", "ENFORCING"):
            rem = _q2(c.total_due - c.collected_amount)
            expected_unpaid[c.taxpayer_id] = _q2(expected_unpaid.get(c.taxpayer_id, _ZERO) + rem)

    open_credits_by_tp: dict[str, int] = {}
    for cr in ctx.query(CreditLimitLedger):
        if cr.status != "CLOSED":
            open_credits_by_tp[cr.taxpayer_id] = open_credits_by_tp.get(cr.taxpayer_id, 0) + 1

    for tp in ctx.query(TaxpayerProfile):
        if tp.unpaid_tax_balance < _ZERO or tp.unpaid_audit_balance < _ZERO:
            raise InvariantError(f"纳税人 {tp.taxpayer_id} 欠税或稽查待清偿余额不可为负", code="TAXPAYER_NEGATIVE_ARREARS")
        exp = expected_unpaid.get(tp.taxpayer_id, _ZERO)
        if _q2(tp.unpaid_audit_balance) != exp:
            raise InvariantError(
                f"纳税人 {tp.taxpayer_id} 未清偿稽查余额 {tp.unpaid_audit_balance} 与未结稽查案件合计 {exp} 不平",
                code="AUDIT_BALANCE_DRIFT",
            )
        if tp.unpaid_audit_balance > _ZERO and tp.credit_grade in ("A", "B"):
            raise InvariantError(
                f"纳税人 {tp.taxpayer_name} 尚有未清偿稽查补税罚没 {tp.unpaid_audit_balance} 元，严禁持有或恢复 A/B 级纳税信用",
                code="UNPAID_AUDIT_BLOCKS_CREDIT_RESTORE",
            )
        if (tp.unpaid_audit_balance > _ZERO or tp.unpaid_tax_balance > _ZERO) and tp.status == "DEREGISTERED":
            raise InvariantError(
                f"纳税人 {tp.taxpayer_name} 存在未清偿欠税或稽查罚没，严禁办理税务注销登记",
                code="UNPAID_AUDIT_BLOCKS_DEREGISTRATION",
            )
        if tp.status == "DEREGISTERED" and open_credits_by_tp.get(tp.taxpayer_id, 0) > 0:
            raise InvariantError(
                f"纳税人 {tp.taxpayer_name} 尚有未期结关闭的数电票授信台账，严禁办理税务注销登记",
                code="OPEN_CREDIT_BLOCKS_DEREGISTRATION",
            )


@cn_tax_authority.invariant(
    code="CN_FISCAL_COLLECTION_LEDGER_CONSERVATION",
    description="国库税款征收与退税拨付总账严格非负且与申报入库单、稽查实收额、拨付单逐账平账",
)
def inv_fiscal_collection_ledger_conservation(ctx: ReadContext) -> None:
    tax_by_ledger: dict[str, Decimal] = {}
    for rec in ctx.query(TaxRemittanceReceipt):
        if rec.taxable_base < _ZERO or rec.tax_amount < _ZERO:
            raise InvariantError(f"税单 {rec.remittance_ref} 计税依据或税额不可为负", code="INVALID_TAX_REMITTANCE")
        if rec.status == "COLLECTED":
            tax_by_ledger[rec.ledger_id] = _q2(tax_by_ledger.get(rec.ledger_id, _ZERO) + rec.tax_amount)

    disb_by_ledger: dict[str, Decimal] = {}
    for doc in ctx.query(FiscalDisbursementOrder):
        if doc.amount <= _ZERO:
            raise InvariantError(f"拨付单 {doc.disbursement_ref} 金额必须大于零", code="INVALID_DISBURSEMENT_AMOUNT")
        if doc.status == "DISBURSED":
            disb_by_ledger[doc.ledger_id] = _q2(disb_by_ledger.get(doc.ledger_id, _ZERO) + doc.amount)

    audit_by_ledger: dict[str, Decimal] = {}
    for case in ctx.query(TaxAuditCase):
        if case.collected_amount > _ZERO:
            audit_by_ledger[case.ledger_id] = _q2(audit_by_ledger.get(case.ledger_id, _ZERO) + case.collected_amount)

    seen_years: set[str] = set()
    for led in ctx.query(FiscalCollectionLedger):
        fy = str(led.fiscal_year or "").strip()
        if fy in seen_years:
            raise InvariantError(f"{fy} 财政年度存在重复开立的多本征收总账", code="DUPLICATE_FISCAL_YEAR_LEDGER")
        seen_years.add(fy)
        if led.total_tax_collected < _ZERO or led.total_audit_collected < _ZERO or led.total_disbursed < _ZERO:
            raise InvariantError(f"征收总账 {led.ledger_id} 累计额不可为负", code="FISCAL_LEDGER_NEGATIVE")
        if _q2(led.total_tax_collected) != tax_by_ledger.get(led.ledger_id, _ZERO):
            raise InvariantError(f"征收总账 {led.ledger_id} 申报入库总额与已入库税单合计不平", code="FISCAL_TAX_LEDGER_DRIFT")
        if _q2(led.total_audit_collected) != audit_by_ledger.get(led.ledger_id, _ZERO):
            raise InvariantError(f"征收总账 {led.ledger_id} 稽查入库总额与案件实收合计不平", code="FISCAL_AUDIT_LEDGER_DRIFT")
        if _q2(led.total_disbursed) != disb_by_ledger.get(led.ledger_id, _ZERO):
            raise InvariantError(f"征收总账 {led.ledger_id} 退税拨付总额与已拨付单据合计不平", code="FISCAL_DISB_LEDGER_DRIFT")
        collected_sum = _q2(led.total_tax_collected + led.total_audit_collected)
        if _q2(led.total_disbursed) > collected_sum:
            raise InvariantError(
                f"征收总账 {led.ledger_id} 累计退税拨付 {led.total_disbursed} 元超过当期累计征收入库总额 {collected_sum} 元",
                code="FISCAL_DISBURSEMENT_EXCEEDS_AVAILABLE",
            )
        expected_net = _q2(collected_sum - led.total_disbursed)
        if _q2(led.net_treasury_balance) != expected_net:
            raise InvariantError(
                f"征收总账 {led.ledger_id} 国库净入库余额 {led.net_treasury_balance} 元与应收减拨付余额 {expected_net} 元不平",
                code="FISCAL_NET_BALANCE_DRIFT",
            )


# =====================================================================
# 7. 六大内部业务岗位（一线经办与二道防线法制复议严格职责分离）
# =====================================================================
@cn_tax_authority.role
class TaxRegistryRole(Role):
    """税源与资格登记岗：负责纳税人登记建档、工商存续核验登记、资格变更、信用修复与注销管理。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.register_taxpayer",
        "TaxGovernanceService.mark_standing_verified",
        "TaxGovernanceService.update_taxpayer_type",
        "TaxGovernanceService.restore_credit_grade",
        "TaxGovernanceService.suspend_taxpayer",
        "TaxGovernanceService.resume_taxpayer",
        "TaxGovernanceService.deregister_taxpayer",
        "TaxGovernanceService.revoke_taxpayer",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "InvoiceCreditRole",
        "TaxLegalReviewRole",
        "AttestationRegistryProtocol",
    )

    @sop(trigger="税源与纳税人资格登记操作指引")
    def guide(self) -> str:
        """1）先通过工商存续核验确认企业合法存续后办理纳税人税务登记建档；2）核验一般/小规模资格并移交数电票授信岗开立授信台账；3）严守红线：存在未清偿欠税或税务稽查补税滞纳金罚款前，严禁恢复 A/B 级纳税信用或办理税务注销登记。"""
        return "核验工商存续状态后维护纳税人资格档案，严禁对未清偿稽查欠款户修复A/B信用或注销登记。"


@cn_tax_authority.role
class InvoiceCreditRole(Role):
    """数电票授信与开票管理岗：负责月度授信开户与调整申请、蓝字数电票开具及红字确认与冲红。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.open_credit_account",
        "TaxGovernanceService.request_credit_adjustment",
        "TaxGovernanceService.freeze_credit_account",
        "TaxGovernanceService.unfreeze_credit_account",
        "TaxGovernanceService.close_credit_account",
        "TaxGovernanceService.issue_blue_invoice",
        "TaxGovernanceService.submit_red_confirmation",
        "TaxGovernanceService.confirm_red_info",
        "TaxGovernanceService.reject_red_info",
        "TaxGovernanceService.expire_red_info",
        "TaxGovernanceService.issue_red_invoice",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "TaxFilingRole",
        "ArchiveAdminRole",
        "TaxLegalReviewRole",
        "AttestationRegistryProtocol",
        "TaxpayerTerminal",
    )

    @sop(trigger="数电票授信与蓝红字开票操作指引")
    def guide(self) -> str:
        """1）为正常存续纳税人开立当期授信台账，大额调增提交法制复核岗审批，未生效前绝不预支，调减不得低于已用额度；2）蓝字开票严守法定增值税率白名单（0%/1%/3%/6%/9%/13%）、小规模纳税人仅限简易征收率（0%/1%/3%）禁止开具6%/9%/13%、价税分离公式及不超授信红线；3）红字信息确认单在途实时冻结可冲红余额，须凭已确认单据开具红票并严守累计冲红不超原蓝字金额。"""
        return "严守法定税率与纳税人资格匹配、授信不超限及红字在途冻结守恒开展数电票业务。"


@cn_tax_authority.role
class TaxFilingRole(Role):
    """纳税申报与入库核验岗：负责年度征收总账维护、增值税与企业所得税申报受理、清分入库及退税拨付。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.open_fiscal_ledger",
        "TaxGovernanceService.close_fiscal_ledger",
        "TaxGovernanceService.file_vat_return",
        "TaxGovernanceService.file_cit_return",
        "TaxGovernanceService.collect_tax_remittance",
        "TaxGovernanceService.void_tax_remittance",
        "TaxGovernanceService.create_fiscal_disbursement",
        "TaxGovernanceService.disburse_fiscal_transfer",
        "TaxGovernanceService.cancel_fiscal_disbursement",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "ArchiveAdminRole",
        "TaxAuditRole",
        "ClearingHouseProtocol",
    )

    @sop(trigger="纳税申报入库与退税拨付操作指引")
    def guide(self) -> str:
        """1）每个财政年度仅可开立一本征收总账，年度决算关账为不可逆高危操作须经二次确认且关账后严禁重开同年度总账；2）受理增值税申报支持一般纳税人按「销项减进项」抵扣核算，小规模纳税人严禁抵扣进项或适用6%/9%/13%税率；3）受理企业所得税申报并核验法定税率；4）税款入库与退税拨付均经国库清算网络执行，办结后及时移交电子档案岗按不少于10年归档。"""
        return "依法受理增值税进销项抵扣申报、企业所得税申报与退税拨付，守护年度总账唯一性与国库平账。"


@cn_tax_authority.role
class ArchiveAdminRole(Role):
    """电子档案管理岗：负责涉税电子会计档案十年以上归档入库、满期销毁鉴定发起及批准后销毁。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.archive_tax_document",
        "TaxGovernanceService.request_archive_appraisal",
        "TaxGovernanceService.destroy_electronic_archive",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "TaxLegalReviewRole",
        "TaxLegalAdvisorTerminal",
    )

    @sop(trigger="电子会计档案归档与销毁操作指引")
    def guide(self) -> str:
        """1）将蓝红字数电票、入库税单与稽查文书打包归档，法定保管年限严禁少于10年；2）未满10年严禁发起销毁鉴定或销毁；3）届满10年后定向派发鉴定待办至实名特邀专家，待专家签报且二道防线法制复核岗核销放行后方可执行二次确认销毁。"""
        return "严守十年电子会计档案保管红线，到期须经专家实名鉴定与法制复核方可销毁。"


@cn_tax_authority.role
class TaxAuditRole(Role):
    """税务稽查执法岗：负责税务稽查立案检查、下达补税滞纳金罚款决定、强制执行划缴与补缴清偿。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.open_audit_case",
        "TaxGovernanceService.conclude_audit_clean",
        "TaxGovernanceService.assess_audit_penalty",
        "TaxGovernanceService.apply_audit_notice_receipt",
        "TaxGovernanceService.resend_audit_notice",
        "TaxGovernanceService.enforce_audit_levy",
        "TaxGovernanceService.record_audit_voluntary_payment",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "TaxLegalReviewRole",
        "TaxRegistryRole",
        "ClearingHouseProtocol",
        "TaxpayerTerminal",
    )

    @sop(trigger="税务稽查执法与追缴操作指引")
    def guide(self) -> str:
        """1）依据案源立案检查并严格保密内部举报线索；2）核实无误即合规结案，查实偷逃税款即下达补税、滞纳金与行政处罚决定并自动降级为D级失信；3）拒不履行时依法向清算网络发起强制执行划缴，或登记主动补缴直至全额清偿结案。"""
        return "依法开展税务稽查、处罚裁定与强制划缴追缴，未清偿前锁定失信与注销禁令。"


@cn_tax_authority.role
class TaxLegalReviewRole(Role):
    """二道防线法制复议与复核岗：独立掌管政策版本发布、大额授信复核、档案销毁核销与稽查复议撤销。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "TaxGovernanceService.create_policy",
        "TaxGovernanceService.publish_policy",
        "TaxGovernanceService.retire_policy",
        "TaxGovernanceService.approve_credit_adjustment",
        "TaxGovernanceService.reject_credit_adjustment",
        "TaxGovernanceService.apply_archive_appraisal_receipt",
        "TaxGovernanceService.revoke_audit_decision",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "TaxRegistryRole",
        "InvoiceCreditRole",
        "ArchiveAdminRole",
        "TaxAuditRole",
    )

    @sop(trigger="二道防线法制复议与复核操作指引")
    def guide(self) -> str:
        """与一线登记、开票、申报、建档、稽查严格职责分离：1）制定发布与废止税务政策版本，生效后严禁溯及篡改；2）独立复核大额授信调增申请，严禁经办人自审自批；3）核销外部专家实名提交的满期档案销毁鉴定回执；4）受理纳税人行政复议，依法撤销程序或事实有误且未强扣的稽查决定。"""
        return "独立履行二道防线政策治理、大额授信复核、档案销毁把关与行政复议监督。"


# =====================================================================
# 8. 核心内部受控业务服务
# =====================================================================
@cn_tax_authority.service
class TaxGovernanceService(Service):
    """中国税务征管与数电票全生命周期内部受控业务服务。"""

    # ---------- 政策参数治理（二道防线） ----------
    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        name: Annotated[str, field(default="全国统一数电票与征管政策参数", description="政策名称")] = "全国统一数电票与征管政策参数",
        version_code: Annotated[str, field(default="V1", description="政策版本号")] = "V1",
        credit_review_threshold: Annotated[Decimal, field(default=Decimal("2000000.00"), description="大额复核阈值·元：调增达此额须法制复核")] = Decimal("2000000.00"),
        min_archive_years: Annotated[int, field(default=10, description="最低保管年限：不得低于10年")] = 10,
    ) -> dict[str, Any]:
        """起草税务政策参数：初始化大额授信复核阈值与十年档案底线。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("政策名称不能为空", code="POLICY_NAME_REQUIRED")
        if min_archive_years < MIN_ARCHIVE_RETENTION_YEARS:
            raise InvariantError("电子会计档案法定保管年限不得少于 10 年", code="POLICY_ARCHIVE_YEARS_TOO_SHORT")
        pol = TaxPolicy(
            policy_id=tx.generate_id(TaxPolicy),
            name=clean_name,
            version_code=version_code.strip() or "V1",
            credit_review_threshold=_q2(credit_review_threshold),
            min_archive_years=int(min_archive_years),
            status="DRAFT",
        )
        tx.add(pol)
        return {"policy_id": pol.policy_id, "version_code": pol.version_code, "status": pol.status}

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"))
    def publish_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(TaxPolicy, status="DRAFT"), field(description="待发布草稿政策")],
    ) -> dict[str, Any]:
        """发布税务政策生效：锁定法定参数版本供新业务适用。"""
        pol = tx.require(TaxPolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("仅草稿状态的政策可发布生效", code="POLICY_NOT_DRAFT")
        pol.status = "EFFECTIVE"
        pol.effective_from = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"), requires_confirm=True)
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(TaxPolicy, status="EFFECTIVE"), field(description="待废止生效政策")],
    ) -> dict[str, Any]:
        """废止旧版税务政策：停止新业务继续引用该历史参数版本。"""
        pol = tx.require(TaxPolicy, policy_id)
        if pol.status != "EFFECTIVE":
            raise InvariantError("仅生效中的政策可执行废止", code="POLICY_NOT_EFFECTIVE")
        pol.status = "RETIRED"
        pol.retired_at = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    # ---------- 税源与纳税人资格登记 ----------
    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def register_taxpayer(
        self,
        tx: TxContext,
        *,
        taxpayer_org: Annotated[str, field(description="纳税人机构编码")],
        taxpayer_name: Annotated[str, field(description="纳税人名称")],
        uscc: Annotated[str, field(description="统一社会信用代码：18位代码")],
        taxpayer_type: Annotated[
            str,
            field(
                default="GENERAL",
                choices=("GENERAL", "SMALL_SCALE"),
                choice_labels={"GENERAL": "一般纳税人", "SMALL_SCALE": "小规模纳税人"},
                description="纳税人类型",
            ),
        ] = "GENERAL",
        credit_grade: Annotated[
            str,
            field(
                default="B",
                choices=("A", "B", "M", "C", "D"),
                choice_labels=_CREDIT_GRADE_LABELS,
                description="初始纳税信用等级",
            ),
        ] = "B",
        standing_verified: Annotated[bool, field(default=True, description="已过工商存续核验")] = True,
        internal_risk_remark: Annotated[str, field(default="", description="内部风险备注：强制脱敏")] = "",
    ) -> dict[str, Any]:
        """办理纳税人税务登记：建立纳税人资格与信用档案。"""
        org = taxpayer_org.strip()
        name = taxpayer_name.strip()
        code = uscc.strip().upper()
        if not org or not name or not code:
            raise InvariantError("纳税人机构编码、名称与统一社会信用代码均为必填项", code="TAXPAYER_INPUT_REQUIRED")
        if taxpayer_type not in ("GENERAL", "SMALL_SCALE"):
            raise InvariantError("纳税人类型必须为一般纳税人或小规模纳税人", code="INVALID_TAXPAYER_TYPE")
        if credit_grade not in ("A", "B", "M", "C", "D"):
            raise InvariantError("纳税信用等级必须为 A/B/M/C/D 之一", code="INVALID_CREDIT_GRADE")
        if tx.query(TaxpayerProfile, taxpayer_org=org):
            raise InvariantError(f"纳税人机构编码「{org}」已办理税务登记，禁止重复建档", code="DUPLICATE_TAXPAYER_ORG")
        if tx.query(TaxpayerProfile, uscc=code):
            raise InvariantError(f"统一社会信用代码「{code}」已办理税务登记，禁止重复建档", code="DUPLICATE_USCC")
        tp = TaxpayerProfile(
            taxpayer_id=tx.generate_id(TaxpayerProfile),
            taxpayer_org=org,
            taxpayer_name=name,
            uscc=code,
            taxpayer_type=taxpayer_type,
            credit_grade=credit_grade,
            standing_verified=bool(standing_verified),
            internal_risk_remark=internal_risk_remark.strip() or None,
            registered_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(tp)
        return {"taxpayer_id": tp.taxpayer_id, "taxpayer_org": tp.taxpayer_org, "status": tp.status}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def mark_standing_verified(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="待核验纳税人")],
        verified: Annotated[bool, field(default=True, description="工商存续核验通过")] = True,
        internal_risk_remark: Annotated[str, field(default="", description="内部风险说明：强制脱敏")] = "",
    ) -> dict[str, Any]:
        """登记工商存续核验结果：更新企业存续状态并在异常时暂停开票。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status in ("DEREGISTERED", "REVOKED"):
            raise InvariantError("已注销或非正常户纳税人不可更新存续核验状态", code="TAXPAYER_TERMINAL")
        tp.standing_verified = bool(verified)
        if internal_risk_remark.strip():
            tp.internal_risk_remark = internal_risk_remark.strip()
        if not verified and tp.status == "ACTIVE":
            tp.status = "SUSPENDED"
        return {"taxpayer_id": tp.taxpayer_id, "standing_verified": tp.standing_verified, "status": tp.status}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def update_taxpayer_type(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref.where(TaxpayerProfile, status="ACTIVE"), field(description="正常存续纳税人")],
        taxpayer_type: Annotated[
            str,
            field(
                choices=("GENERAL", "SMALL_SCALE"),
                choice_labels={"GENERAL": "一般纳税人", "SMALL_SCALE": "小规模纳税人"},
                description="目标纳税人类型",
            ),
        ],
    ) -> dict[str, Any]:
        """变更纳税人资格类型：办理一般纳税人与小规模纳税人资格认定切换。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status != "ACTIVE":
            raise InvariantError("仅正常存续纳税人可变更资格类型", code="TAXPAYER_NOT_ACTIVE")
        if taxpayer_type not in ("GENERAL", "SMALL_SCALE"):
            raise InvariantError("纳税人资格类型非法", code="INVALID_TAXPAYER_TYPE")
        if tp.taxpayer_type == "GENERAL" and taxpayer_type == "SMALL_SCALE":
            has_general_inv = any(
                _norm_vat_rate(b.vat_rate) not in SMALL_SCALE_VAT_RATES
                for b in tx.query(BlueInvoice, seller_taxpayer_id=tp.taxpayer_id)
            )
            has_general_filing = any(
                (r.input_tax_credit > _ZERO)
                or (
                    r.vat_rate is not None
                    and not _is_cit_tax_type(r.tax_type)
                    and _norm_vat_rate(r.vat_rate) not in SMALL_SCALE_VAT_RATES
                )
                for r in tx.query(TaxRemittanceReceipt, taxpayer_org=tp.taxpayer_org)
            )
            if has_general_inv or has_general_filing:
                raise InvariantError(
                    "该一般纳税人已开具一般计税税率发票或存在进项抵扣申报，禁止直接转为小规模纳税人",
                    code="CANNOT_DOWNGRADE_TO_SMALL_SCALE",
                )
        tp.taxpayer_type = taxpayer_type
        tp_label = (TaxpayerProfile.__oo_fields__["taxpayer_type"].choice_labels or {}).get(tp.taxpayer_type, tp.taxpayer_type)
        return {"taxpayer_id": tp.taxpayer_id, "taxpayer_type": tp_label}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def restore_credit_grade(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="拟评定修复纳税人")],
        credit_grade: Annotated[
            str,
            field(
                choices=("A", "B", "M", "C", "D"),
                choice_labels=_CREDIT_GRADE_LABELS,
                description="拟评定信用等级",
            ),
        ],
    ) -> dict[str, Any]:
        """评定或修复纳税信用等级：稽查补税滞纳金罚款未清偿前严禁恢复A/B级。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status in ("DEREGISTERED", "REVOKED"):
            raise InvariantError("已注销或非正常户不可修复纳税信用等级", code="TAXPAYER_TERMINAL")
        if credit_grade not in ("A", "B", "M", "C", "D"):
            raise InvariantError("目标纳税信用等级非法", code="INVALID_CREDIT_GRADE")
        open_audits = [
            c for c in tx.query(TaxAuditCase, taxpayer_id=tp.taxpayer_id) if c.status in ("ASSESSED", "ENFORCING")
        ]
        if credit_grade in ("A", "B") and (tp.unpaid_audit_balance > _ZERO or open_audits):
            raise InvariantError(
                f"纳税人「{tp.taxpayer_name}」尚有未清偿稽查补税罚没 {tp.unpaid_audit_balance} 元，严禁恢复 A/B 级纳税信用",
                code="UNPAID_AUDIT_BLOCKS_CREDIT_RESTORE",
            )
        tp.credit_grade = credit_grade
        return {"taxpayer_id": tp.taxpayer_id, "credit_grade": _CREDIT_GRADE_LABELS.get(tp.credit_grade, tp.credit_grade)}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def suspend_taxpayer(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref.where(TaxpayerProfile, status="ACTIVE"), field(description="正常存续纳税人")],
        reason: Annotated[str, field(default="税务风控核查暂停开票资格", description="暂停事由")] = "税务风控核查暂停开票资格",
    ) -> dict[str, Any]:
        """暂停纳税人开票资格：阻断风险企业新增数电票开具与授信调增。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status != "ACTIVE":
            raise InvariantError("仅正常存续纳税人可执行暂停操作", code="TAXPAYER_NOT_ACTIVE")
        tp.status = "SUSPENDED"
        if reason.strip():
            tp.internal_risk_remark = reason.strip()
        return {"taxpayer_id": tp.taxpayer_id, "status": tp.status}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"))
    def resume_taxpayer(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref.where(TaxpayerProfile, status="SUSPENDED"), field(description="暂停中纳税人")],
    ) -> dict[str, Any]:
        """恢复纳税人正常存续状态：核验工商存续后恢复开票资格。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status != "SUSPENDED":
            raise InvariantError("仅暂停中的纳税人可恢复正常状态", code="TAXPAYER_NOT_SUSPENDED")
        if not tp.standing_verified:
            raise InvariantError("尚未通过工商存续核验，禁止恢复正常存续状态", code="STANDING_NOT_VERIFIED")
        tp.status = "ACTIVE"
        return {"taxpayer_id": tp.taxpayer_id, "status": tp.status}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"), requires_confirm=True)
    def deregister_taxpayer(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="拟注销纳税人")],
    ) -> dict[str, Any]:
        """注销税务登记：校验无未入库税单、无未清偿稽查欠款后办理清税注销。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status not in ("ACTIVE", "SUSPENDED"):
            raise InvariantError("该纳税人已处于终态，无需重复注销", code="TAXPAYER_ALREADY_TERMINAL")
        open_audits = [
            c
            for c in tx.query(TaxAuditCase, taxpayer_id=tp.taxpayer_id)
            if c.status in ("OPEN", "ASSESSED", "ENFORCING")
        ]
        if tp.unpaid_audit_balance > _ZERO or open_audits:
            raise InvariantError(
                f"纳税人「{tp.taxpayer_name}」尚有未结稽查案件或未清偿补税罚没 {tp.unpaid_audit_balance} 元，严禁注销税务登记",
                code="UNPAID_AUDIT_BLOCKS_DEREGISTRATION",
            )
        unpaid_filings = tx.query(TaxRemittanceReceipt, taxpayer_org=tp.taxpayer_org, status="FILED")
        if tp.unpaid_tax_balance > _ZERO or unpaid_filings:
            raise InvariantError("纳税人尚有已申报未入库税款，严禁注销税务登记", code="UNPAID_TAX_BLOCKS_DEREGISTRATION")
        open_credits = [
            cr for cr in tx.query(CreditLimitLedger, taxpayer_id=tp.taxpayer_id) if cr.status != "CLOSED"
        ]
        if open_credits:
            raise InvariantError(
                f"纳税人「{tp.taxpayer_name}」尚有未期结关闭的数电票授信台账（{open_credits[0].credit_id} 等共 {len(open_credits)} 本），"
                "须先关闭全部授信台账方可办理税务注销登记",
                code="OPEN_CREDIT_BLOCKS_DEREGISTRATION",
            )
        tp.status = "DEREGISTERED"
        tp.deregistered_at = _as_utc(tx.now)
        return {"taxpayer_id": tp.taxpayer_id, "status": tp.status}

    @op(readonly=False, roles=("TaxRegistryRole", "admin"), requires_confirm=True)
    def revoke_taxpayer(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="拟认定非正常户")],
        reason: Annotated[str, field(default="走逃失联或工商吊销，认定为税务非正常户", description="认定依据")] = "走逃失联或工商吊销，认定为税务非正常户",
    ) -> dict[str, Any]:
        """认定税务非正常户：永久冻结重大失信或工商吊销企业开票资格。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status in ("DEREGISTERED", "REVOKED"):
            raise InvariantError("该纳税人已处于终态", code="TAXPAYER_ALREADY_TERMINAL")
        tp.status = "REVOKED"
        tp.credit_grade = "D"
        tp.internal_risk_remark = reason.strip() or "非正常户认定"
        tp.deregistered_at = _as_utc(tx.now)
        return {"taxpayer_id": tp.taxpayer_id, "status": tp.status, "credit_grade": tp.credit_grade}

    # ---------- 数电票授信与开具冲红 ----------
    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def open_credit_account(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref.where(TaxpayerProfile, status="ACTIVE"), field(description="正常存续纳税人")],
        tax_period: Annotated[str, field(description="开票所属期：如2026-03")],
        approved_limit: Annotated[Decimal, field(description="核定授信额度·元")],
    ) -> dict[str, Any]:
        """核定开立数电票授信台账：初始化当期月度开票授信额度。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        if tp.status != "ACTIVE" or not tp.standing_verified:
            raise InvariantError("仅正常存续且已通过工商存续核验的纳税人可开立授信台账", code="TAXPAYER_INELIGIBLE_FOR_CREDIT")
        period = tax_period.strip()
        if not period:
            raise InvariantError("开票所属期不能为空", code="TAX_PERIOD_REQUIRED")
        lim = _q2(approved_limit)
        if lim <= _ZERO:
            raise InvariantError("核定授信额度必须大于零", code="INVALID_CREDIT_LIMIT")
        if tx.query(CreditLimitLedger, taxpayer_id=tp.taxpayer_id, tax_period=period):
            raise InvariantError(f"纳税人 {tp.taxpayer_name} 在 {period} 期已开立授信台账", code="DUPLICATE_CREDIT_ACCOUNT")
        cr = CreditLimitLedger(
            credit_id=tx.generate_id(CreditLimitLedger),
            taxpayer_name=tp.taxpayer_name,
            taxpayer_id=tp.taxpayer_id,
            tax_period=period,
            approved_limit=lim,
            updated_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(cr)
        return {
            "credit_id": cr.credit_id,
            "approved_limit": str(cr.approved_limit),
            "status": CreditLimitLedger.__state_labels__.get(cr.status, cr.status),
        }

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def request_credit_adjustment(
        self,
        tx: TxContext,
        *,
        credit_id: Annotated[Ref.where(CreditLimitLedger, status="ACTIVE"), field(description="启用中授信台账")],
        delta_amount: Annotated[Decimal, field(description="额度调整额·元：正为调增负为调减")],
        reason: Annotated[str, field(description="额度调整事由")],
    ) -> dict[str, Any]:
        """提交数电票授信调整单：小额合规即时生效，大额调增须法制复核，调减不得低于已用额度。"""
        cr = tx.require(CreditLimitLedger, credit_id)
        if cr.status != "ACTIVE":
            raise InvariantError("仅启用中的授信台账允许调整额度", code="CREDIT_NOT_ACTIVE")
        tp = tx.require(TaxpayerProfile, cr.taxpayer_id)
        if tp.status != "ACTIVE":
            raise InvariantError("纳税人非正常存续状态，禁止调整授信额度", code="TAXPAYER_NOT_ACTIVE")
        delta = _q2(delta_amount)
        if delta == _ZERO:
            raise InvariantError("授信额度调整增减额不得为零", code="ZERO_ADJUSTMENT")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("授信额度调整必须写明业务理由", code="ADJUSTMENT_REASON_REQUIRED")
        _assert_no_sensitive_text(clean_reason, "授信调整理由")
        target = _q2(cr.approved_limit + delta)
        if target < _ZERO:
            raise InvariantError("调整后目标授信额度不可为负数", code="TARGET_LIMIT_NEGATIVE")
        if delta < _ZERO and target < _q2(cr.used_amount + cr.frozen_amount):
            raise InvariantError(
                f"调减后额度 {target} 低于当前已开具净额与冻结额合计 {_q2(cr.used_amount + cr.frozen_amount)}，拒绝调减",
                code="REDUCE_BELOW_USED_CREDIT",
            )
        eff_pol = _latest_effective_policy(tx)
        review_threshold = eff_pol.credit_review_threshold if eff_pol is not None else Decimal("2000000.00")
        prior_increases = _q2(
            sum(
                (
                    o.delta_amount
                    for o in tx.query(CreditAdjustmentOrder, credit_id=cr.credit_id)
                    if o.status in ("PENDING_REVIEW", "EFFECTIVE") and o.delta_amount > _ZERO
                ),
                _ZERO,
            )
        )
        needs_review = delta > _ZERO and (
            delta >= review_threshold
            or _q2(prior_increases + delta) >= review_threshold
            or delta > cr.approved_limit
        )
        now = _as_utc(tx.now)
        maker_name = _resolve_actor_display_name(tx.actor)
        if not maker_name:
            raise InvariantError("数电票授信额度调整必须由实名岗位经办人提交，严禁系统自动发起", code="SYSTEM_RELAY_APPROVAL_FORBIDDEN")
        order = CreditAdjustmentOrder(
            order_id=tx.generate_id(CreditAdjustmentOrder),
            taxpayer_name=tp.taxpayer_name,
            credit_id=cr.credit_id,
            taxpayer_id=tp.taxpayer_id,
            delta_amount=delta,
            target_limit=target,
            reason=clean_reason,
            maker_actor_id=maker_name,
            created_at=now,
            status="PENDING_REVIEW" if needs_review else "EFFECTIVE",
            decided_at=None if needs_review else now,
        )
        tx.add(order)
        if needs_review:
            wi = TaxCreditReviewWorkItem(
                item_id=tx.generate_id(TaxCreditReviewWorkItem),
                order_id=order.order_id,
                review_title=f"授信调增单{order.order_id}·{delta:,.0f}元",
                taxpayer_name=tp.taxpayer_name,
                delta_amount=delta,
                from_role=tx.actor.role,
                to_target="TaxLegalReviewRole",
                reply_role="InvoiceCreditRole",
                operation="大额授信法制复核",
                summary=f"【大额授信复核】{tp.taxpayer_name} 申请调增授信 {delta:,.2f} 元（单号 {order.order_id}）",
                payload={
                    "调整单号": order.order_id,
                    "纳税人名称": tp.taxpayer_name,
                    "原授信额度（元）": str(cr.approved_limit),
                    "本次调增额（元）": str(delta),
                    "目标授信额度（元）": str(target),
                    "调整理由": clean_reason,
                },
            )
            tx.add(wi)
            return {
                "order_id": order.order_id,
                "status": order.status,
                "复核待办单号": wi.item_id,
                "approved_limit": str(cr.approved_limit),
            }
        cr.approved_limit = target
        cr.version_no = _next_version_no(cr.version_no)
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {
            "order_id": order.order_id,
            "status": CreditAdjustmentOrder.__state_labels__.get(order.status, order.status),
            "approved_limit": str(cr.approved_limit),
        }

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"))
    def approve_credit_adjustment(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CreditAdjustmentOrder, status="PENDING_REVIEW"), field(description="待复核授信调整单")],
        review_note: Annotated[str, field(default="核验合同与申报材料齐备，同意大额授信生效", description="法制复核意见")] = "核验合同与申报材料齐备，同意大额授信生效",
    ) -> dict[str, Any]:
        """复核生效大额授信调整：严格校验制单复核分离后生效额度并销项待办。"""
        order = tx.require(CreditAdjustmentOrder, order_id)
        if order.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的授信调整单可批准生效", code="ADJUSTMENT_NOT_PENDING")
        reviewer_name = _resolve_actor_display_name(tx.actor)
        if not reviewer_name:
            raise InvariantError("大额授信调整复核属于高敏审批节点，严禁系统自动代批", code="SYSTEM_RELAY_APPROVAL_FORBIDDEN")
        if tx.actor.role != "admin" and (tx.actor.actor_id == order.maker_actor_id or reviewer_name == order.maker_actor_id):
            raise InvariantError("大额授信经办人与法制复核人不得为同一自然人", code="MAKER_CHECKER_VIOLATION")
        cr = tx.require(CreditLimitLedger, order.credit_id)
        if cr.status != "ACTIVE":
            raise InvariantError("关联授信台账非启用状态，无法生效调整", code="CREDIT_NOT_ACTIVE")
        new_lim = _q2(cr.approved_limit + order.delta_amount)
        if new_lim < _q2(cr.used_amount + cr.frozen_amount):
            raise InvariantError("生效后额度低于当前已用与冻结额度合计", code="REDUCE_BELOW_USED_CREDIT")
        order.status = "EFFECTIVE"
        order.target_limit = new_lim
        order.reviewer_actor_id = reviewer_name
        order.decided_at = _as_utc(tx.now)
        cr.approved_limit = new_lim
        cr.version_no = _next_version_no(cr.version_no)
        cr.updated_at = _monotonic_credit_now(tx, cr)
        for wi in tx.query(TaxCreditReviewWorkItem, order_id=order.order_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip() or "法制复核通过"
                wi.result_payload = {"approved": True, "review_note": wi.resolution}
        return {
            "order_id": order.order_id,
            "status": CreditAdjustmentOrder.__state_labels__.get(order.status, order.status),
            "approved_limit": str(cr.approved_limit),
            "reviewer_actor_id": order.reviewer_actor_id,
        }

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"))
    def reject_credit_adjustment(
        self,
        tx: TxContext,
        *,
        order_id: Annotated[Ref.where(CreditAdjustmentOrder, status="PENDING_REVIEW"), field(description="待复核授信调整单")],
        reason: Annotated[str, field(description="复核驳回理由")],
    ) -> dict[str, Any]:
        """驳回大额授信调整单：保持原授信额度不变并销项复核待办。"""
        order = tx.require(CreditAdjustmentOrder, order_id)
        if order.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的授信调整单可驳回", code="ADJUSTMENT_NOT_PENDING")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("驳回授信调整必须填写明确理由", code="REJECT_REASON_REQUIRED")
        reviewer_name = _resolve_actor_display_name(tx.actor)
        if not reviewer_name:
            raise InvariantError("驳回大额授信调整须由法制复核专员实名办理", code="SYSTEM_RELAY_APPROVAL_FORBIDDEN")
        if tx.actor.role != "admin" and (tx.actor.actor_id == order.maker_actor_id or reviewer_name == order.maker_actor_id):
            raise InvariantError("大额授信经办人与法制复核人不得为同一自然人", code="MAKER_CHECKER_VIOLATION")
        order.status = "REJECTED"
        order.reviewer_actor_id = reviewer_name
        order.reject_reason = clean_reason
        order.decided_at = _as_utc(tx.now)
        for wi in tx.query(TaxCreditReviewWorkItem, order_id=order.order_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"已驳回：{clean_reason}"
                wi.result_payload = {"approved": False, "review_note": clean_reason}
        return {
            "order_id": order.order_id,
            "status": CreditAdjustmentOrder.__state_labels__.get(order.status, order.status),
            "reviewer_actor_id": order.reviewer_actor_id,
        }

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def freeze_credit_account(
        self,
        tx: TxContext,
        *,
        credit_id: Annotated[Ref.where(CreditLimitLedger, status="ACTIVE"), field(description="启用中授信台账")],
    ) -> dict[str, Any]:
        """风控冻结授信台账：暂停当期数电票蓝字开具。"""
        cr = tx.require(CreditLimitLedger, credit_id)
        if cr.status != "ACTIVE":
            raise InvariantError("仅启用中的授信台账可冻结", code="CREDIT_NOT_ACTIVE")
        cr.status = "FROZEN"
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {"credit_id": cr.credit_id, "status": cr.status}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def unfreeze_credit_account(
        self,
        tx: TxContext,
        *,
        credit_id: Annotated[Ref.where(CreditLimitLedger, status="FROZEN"), field(description="风控冻结授信台账")],
    ) -> dict[str, Any]:
        """解冻恢复授信台账：恢复纳税人当期数电票正常开票。"""
        cr = tx.require(CreditLimitLedger, credit_id)
        if cr.status != "FROZEN":
            raise InvariantError("仅冻结中的授信台账可解冻", code="CREDIT_NOT_FROZEN")
        tp = tx.require(TaxpayerProfile, cr.taxpayer_id)
        if tp.status != "ACTIVE":
            raise InvariantError("纳税人非正常存续状态，禁止解冻授信台账", code="TAXPAYER_NOT_ACTIVE")
        cr.status = "ACTIVE"
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {"credit_id": cr.credit_id, "status": CreditLimitLedger.__state_labels__.get(cr.status, cr.status)}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"), requires_confirm=True)
    def close_credit_account(
        self,
        tx: TxContext,
        *,
        credit_id: Annotated[Ref[CreditLimitLedger], field(description="待关闭授信台账")],
    ) -> dict[str, Any]:
        """期结关闭授信台账：校验无在途冻结额度后结转归档。"""
        cr = tx.require(CreditLimitLedger, credit_id)
        if cr.status not in ("ACTIVE", "FROZEN"):
            raise InvariantError("该授信台账已关闭", code="CREDIT_ALREADY_CLOSED")
        if cr.frozen_amount > _ZERO:
            raise InvariantError("尚有未释放冻结额度，禁止关闭授信台账", code="CLOSED_CREDIT_HAS_FROZEN")
        pending_adj = tx.query(CreditAdjustmentOrder, credit_id=cr.credit_id, status="PENDING_REVIEW")
        if pending_adj:
            raise InvariantError(
                f"授信台账 {cr.credit_id} 尚有待法制复核的调整单（{pending_adj[0].order_id}），请先完成复核或驳回后再期结关闭",
                code="PENDING_ADJUSTMENT_BLOCKS_CREDIT_CLOSE",
            )
        cr.status = "CLOSED"
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {"credit_id": cr.credit_id, "status": cr.status}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def issue_blue_invoice(
        self,
        tx: TxContext,
        *,
        credit_id: Annotated[Ref.where(CreditLimitLedger, status="ACTIVE"), field(description="销方授信台账")],
        buyer_name: Annotated[str, field(description="购方名称")],
        buyer_uscc: Annotated[str, field(description="购方信用代码")],
        vat_rate: Annotated[Decimal, field(description="法定增值税税率：填小数如0.13/0.09/0.06/0.03/0.01/0")],
        taxable_base: Annotated[Decimal, field(description="不含税金额·元")],
        tax_amount: Annotated[Decimal, field(description="税额·元")],
        tax_category_code: Annotated[str, field(default="1060512", description="税收分类编码")] = "1060512",
    ) -> dict[str, Any]:
        """开具蓝字数电票：强校验纳税人资格税率匹配、价税分离与授信余额并扣减当期授信。"""
        cr = tx.require(CreditLimitLedger, credit_id)
        if cr.status != "ACTIVE":
            raise InvariantError("授信台账处于冻结或已关闭状态，禁止开具蓝字数电票", code="CREDIT_NOT_ACTIVE")
        tp = tx.require(TaxpayerProfile, cr.taxpayer_id)
        if tp.status != "ACTIVE" or not tp.standing_verified:
            raise InvariantError("销方纳税人未处于正常存续状态或未过工商核验，禁止开票", code="SELLER_INELIGIBLE")
        bname = buyer_name.strip()
        buscc = buyer_uscc.strip().upper()
        if not bname or not buscc:
            raise InvariantError("购方名称与统一社会信用代码均为必填项", code="BUYER_INFO_REQUIRED")
        base, rate, tax = _assert_statutory_vat(taxable_base, vat_rate, tax_amount)
        if tp.taxpayer_type == "SMALL_SCALE" and rate not in SMALL_SCALE_VAT_RATES:
            raise InvariantError(
                f"小规模纳税人「{tp.taxpayer_name}」仅适用简易计税征收率（0%/1%/3%），严禁开具 {int(rate * Decimal('100'))}% 一般纳税人税率蓝字数电票",
                code="SMALL_SCALE_RATE_MISMATCH",
            )
        total = _q2(base + tax)
        if total <= _ZERO:
            raise InvariantError("蓝字数电票价税合计必须大于零", code="INVOICE_AMOUNT_INVALID")
        available = _q2(cr.approved_limit - cr.used_amount - cr.frozen_amount)
        if total > available:
            raise InvariantError(
                f"本次开票价税合计 {total} 元超过当期剩余可用授信额度 {available} 元",
                code="CREDIT_LIMIT_EXCEEDED",
            )
        inv = BlueInvoice(
            invoice_no=tx.generate_id(BlueInvoice),
            credit_id=cr.credit_id,
            seller_taxpayer_id=tp.taxpayer_id,
            buyer_name=bname,
            buyer_uscc=buscc,
            tax_period=cr.tax_period,
            tax_category_code=tax_category_code.strip() or "1060512",
            vat_rate=rate,
            taxable_base=base,
            tax_amount=tax,
            total_amount=total,
            issued_at=_as_utc(tx.now),
            status="ISSUED",
        )
        tx.add(inv)
        cr.used_amount = _q2(cr.used_amount + total)
        cr.version_no = _next_version_no(cr.version_no)
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {
            "invoice_no": inv.invoice_no,
            "total_amount": str(inv.total_amount),
            "剩余可用授信额度": str(_q2(cr.approved_limit - cr.used_amount - cr.frozen_amount)),
            "status": inv.status,
        }

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def submit_red_confirmation(
        self,
        tx: TxContext,
        *,
        blue_invoice_no: Annotated[Ref[BlueInvoice], field(description="原蓝字数电票")],
        reason_code: Annotated[
            str,
            field(
                default="02_RETURN",
                choices=("01_ERR", "02_RETURN", "03_ABORT", "04_ALLOWANCE"),
                choice_labels=_RED_REASON_LABELS,
                description="法定冲红原因",
            ),
        ] = "02_RETURN",
        offset_base: Annotated[Decimal, field(description="冲红不含税额·元")],
        offset_tax: Annotated[Decimal, field(description="冲红税额·元")],
    ) -> dict[str, Any]:
        """提交红字信息确认单：实时冻结剩余可冲红余额并校验已冲红加在途单不超原蓝字金额。"""
        blue = tx.require(BlueInvoice, blue_invoice_no)
        if blue.status == "FULL_RED":
            raise InvariantError("原蓝字数电票已全额冲红，禁止重复提交红字确认单", code="BLUE_ALREADY_FULL_RED")
        if reason_code not in ("01_ERR", "02_RETURN", "03_ABORT", "04_ALLOWANCE"):
            raise InvariantError("冲红原因必须使用标准法定代码（01~04），严禁自由文本泄密", code="INVALID_RED_REASON_CODE")
        base, rate, tax = _assert_statutory_vat(offset_base, blue.vat_rate, offset_tax)
        total = _q2(base + tax)
        if total <= _ZERO:
            raise InvariantError("冲红价税合计必须大于零", code="RED_AMOUNT_INVALID")
        inflight_confs = [
            c
            for c in tx.query(RedInfoConfirmation, blue_invoice_no=blue.invoice_no)
            if c.status in ("PENDING_CONFIRM", "CONFIRMED")
        ]
        inflight_base = _q2(sum((c.offset_base for c in inflight_confs), _ZERO))
        inflight_tax = _q2(sum((c.offset_tax for c in inflight_confs), _ZERO))
        inflight_total = _q2(sum((c.offset_total for c in inflight_confs), _ZERO))
        remaining_base = _q2(blue.taxable_base - blue.red_offset_base - inflight_base)
        remaining_tax = _q2(blue.tax_amount - blue.red_offset_tax - inflight_tax)
        remaining_total = _q2(blue.total_amount - blue.red_offset_total - inflight_total)
        if total > remaining_total or tax > remaining_tax or base > remaining_base:
            raise InvariantError(
                f"本次申请冲红金额 {total} 元超过原蓝字发票当前剩余可冲红额度 {remaining_total} 元"
                f"（已开红票 {blue.red_offset_total} 元，在途未作废红字确认单已冻结 {inflight_total} 元）",
                code="RED_OFFSET_EXCEEDS_BLUE",
            )
        conf = RedInfoConfirmation(
            confirm_no=tx.generate_id(RedInfoConfirmation),
            blue_invoice_no=blue.invoice_no,
            reason_code=reason_code,
            vat_rate=rate,
            offset_base=base,
            offset_tax=tax,
            offset_total=total,
            submitted_at=_as_utc(tx.now),
            status="PENDING_CONFIRM",
        )
        tx.add(conf)
        seller = tx.require(TaxpayerProfile, blue.seller_taxpayer_id)
        tx.add(
            TaxAuditNoticeWorkItem(
                item_id=tx.generate_id(TaxAuditNoticeWorkItem),
                notice_title=f"红字确认单{conf.confirm_no}·原票{blue.invoice_no}",
                taxpayer_name=seller.taxpayer_name,
                taxpayer_org=seller.taxpayer_org,
                ref_doc_no=conf.confirm_no,
                notice_kind="红字信息确认通知",
                from_role=tx.actor.role,
                to_target="TaxpayerTerminal",
                reply_role="TaxLegalReviewRole",
                operation="红字信息确认送达",
                summary=f"【红字确认通知】蓝字票 {blue.invoice_no} 申请冲红 {total:,.2f} 元（确认单 {conf.confirm_no}）",
                payload={
                    "确认单号": conf.confirm_no,
                    "原蓝字发票号": blue.invoice_no,
                    "法定冲红原因": (RedInfoConfirmation.__oo_fields__["reason_code"].choice_labels or {}).get(reason_code, reason_code),
                    "拟冲红价税合计（元）": str(total),
                },
            )
        )
        return {"confirm_no": conf.confirm_no, "offset_total": str(conf.offset_total), "status": conf.status}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def confirm_red_info(
        self,
        tx: TxContext,
        *,
        confirm_no: Annotated[Ref.where(RedInfoConfirmation, status="PENDING_CONFIRM"), field(description="待确认红字单")],
    ) -> dict[str, Any]:
        """登记受票方全单确认红字信息：放行后续红字数电票开具。"""
        conf = tx.require(RedInfoConfirmation, confirm_no)
        if conf.status != "PENDING_CONFIRM":
            raise InvariantError("仅待确认状态的红字确认单可登记确认", code="RED_CONFIRM_NOT_PENDING")
        blue = tx.require(BlueInvoice, conf.blue_invoice_no)
        if blue.status == "FULL_RED":
            raise InvariantError("原蓝字数电票已全额冲红，不可再确认红字信息单", code="BLUE_ALREADY_FULL_RED")
        conf.status = "CONFIRMED"
        conf.decided_at = _as_utc(tx.now)
        for wi in tx.query(TaxAuditNoticeWorkItem, ref_doc_no=conf.confirm_no):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.resolution = "受票方已全单确认红字信息确认单"
                wi.result_payload = {
                    "acknowledged": True,
                    "event_type": "涉税文书送达通知",
                    "remark": "受票方已确认红字信息单",
                }
        return {"confirm_no": conf.confirm_no, "status": conf.status}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def reject_red_info(
        self,
        tx: TxContext,
        *,
        confirm_no: Annotated[Ref.where(RedInfoConfirmation, status="PENDING_CONFIRM"), field(description="待确认红字单")],
    ) -> dict[str, Any]:
        """登记受票方拒收红字确认单：整单关闭并立即释放冻结的可冲红余额。"""
        conf = tx.require(RedInfoConfirmation, confirm_no)
        if conf.status != "PENDING_CONFIRM":
            raise InvariantError("仅待确认状态的红字确认单可拒收关闭", code="RED_CONFIRM_NOT_PENDING")
        conf.status = "REJECTED"
        conf.decided_at = _as_utc(tx.now)
        for wi in tx.query(TaxAuditNoticeWorkItem, ref_doc_no=conf.confirm_no):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.resolution = "受票方拒收红字信息确认单，冻结可冲红余额已释放"
                wi.result_payload = {
                    "acknowledged": False,
                    "event_type": "涉税文书送达通知",
                    "remark": "受票方拒收红字信息确认单",
                }
        return {"confirm_no": conf.confirm_no, "status": RedInfoConfirmation.__state_labels__.get(conf.status, conf.status)}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"))
    def expire_red_info(
        self,
        tx: TxContext,
        *,
        confirm_no: Annotated[Ref.where(RedInfoConfirmation, status="PENDING_CONFIRM"), field(description="超时红字确认单")],
    ) -> dict[str, Any]:
        """注销超时失效红字确认单：满72小时未确认永久失效并释放冻结可冲红余额。"""
        conf = tx.require(RedInfoConfirmation, confirm_no)
        if conf.status != "PENDING_CONFIRM":
            raise InvariantError("仅待确认状态的红字确认单可执行超时失效", code="RED_CONFIRM_NOT_PENDING")
        conf.status = "EXPIRED"
        conf.decided_at = _as_utc(tx.now)
        for wi in tx.query(TaxAuditNoticeWorkItem, ref_doc_no=conf.confirm_no):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = "红字信息确认单满72小时超时失效，送达待办自动作废"
        return {"confirm_no": conf.confirm_no, "status": conf.status}

    @op(readonly=False, roles=("InvoiceCreditRole", "admin"), requires_confirm=True)
    def issue_red_invoice(
        self,
        tx: TxContext,
        *,
        confirm_no: Annotated[Ref.where(RedInfoConfirmation, status="CONFIRMED"), field(description="已确认红字单")],
    ) -> dict[str, Any]:
        """开具红字数电票：凭已确认单据冲减原蓝字余额并等额回补授信额度。"""
        conf = tx.require(RedInfoConfirmation, confirm_no)
        if conf.status != "CONFIRMED":
            raise InvariantError("仅已确认状态的红字确认单可开具红字数电票", code="RED_CONFIRM_NOT_CONFIRMED")
        if tx.query(RedInvoice, confirm_no=conf.confirm_no):
            raise InvariantError("该红字确认单已开具红字数电票，严禁重复冲红", code="DUPLICATE_RED_FOR_CONFIRM")
        blue = tx.require(BlueInvoice, conf.blue_invoice_no)
        remaining = _q2(blue.total_amount - blue.red_offset_total)
        remaining_tax = _q2(blue.tax_amount - blue.red_offset_tax)
        if conf.offset_total > remaining or conf.offset_tax > remaining_tax:
            raise InvariantError(
                f"累计冲红超限：剩余可冲红金额仅 {remaining} 元，本次申请 {conf.offset_total} 元",
                code="RED_OFFSET_EXCEEDS_BLUE",
            )
        red = RedInvoice(
            red_invoice_no=tx.generate_id(RedInvoice),
            confirm_no=conf.confirm_no,
            blue_invoice_no=blue.invoice_no,
            seller_taxpayer_id=blue.seller_taxpayer_id,
            vat_rate=conf.vat_rate,
            offset_base=conf.offset_base,
            offset_tax=conf.offset_tax,
            offset_total=conf.offset_total,
            issued_at=_as_utc(tx.now),
        )
        tx.add(red)
        conf.status = "ISSUED_RED"
        blue.red_offset_base = _q2(blue.red_offset_base + conf.offset_base)
        blue.red_offset_tax = _q2(blue.red_offset_tax + conf.offset_tax)
        blue.red_offset_total = _q2(blue.red_offset_total + conf.offset_total)
        if blue.red_offset_total == blue.total_amount:
            blue.status = "FULL_RED"
        elif blue.status == "ISSUED":
            blue.status = "PARTIAL_RED"
        cr = tx.require(CreditLimitLedger, blue.credit_id)
        cr.used_amount = _q2(max(_ZERO, cr.used_amount - conf.offset_total))
        cr.version_no = _next_version_no(cr.version_no)
        cr.updated_at = _monotonic_credit_now(tx, cr)
        return {
            "red_invoice_no": red.red_invoice_no,
            "blue_invoice_no": blue.invoice_no,
            "status": blue.status,
            "剩余可冲红金额": str(_q2(blue.total_amount - blue.red_offset_total)),
            "used_amount": str(cr.used_amount),
        }

    # ---------- 纳税申报、清分入库与退税转移支付 ----------
    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def open_fiscal_ledger(
        self,
        tx: TxContext,
        *,
        fiscal_year: Annotated[str, field(default="2026", description="财政年度：四位年份如2026")] = "2026",
    ) -> dict[str, Any]:
        """开立年度国库征收总账：同一财政年度唯一开立，年度决算关账后严禁重开。"""
        fy = fiscal_year.strip()
        if not fy:
            raise InvariantError("财政年度不能为空", code="FISCAL_YEAR_REQUIRED")
        existing = tx.query(FiscalCollectionLedger, fiscal_year=fy)
        if existing:
            if any(l.status == "CLOSED" for l in existing):
                raise InvariantError(
                    f"{fy} 财政年度征收总账（{existing[0].ledger_id}）已完成年度决算关闭，严禁重开同年度第二本总账",
                    code="FISCAL_YEAR_ALREADY_CLOSED",
                )
            raise InvariantError(
                f"{fy} 财政年度已开立运行中的征收总账（{existing[0].ledger_id}），同一财政年度严禁重复开立多本总账",
                code="DUPLICATE_FISCAL_YEAR_LEDGER",
            )
        led = FiscalCollectionLedger(
            ledger_id=tx.generate_id(FiscalCollectionLedger),
            fiscal_year=fy,
            last_entry_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(led)
        return {
            "ledger_id": led.ledger_id,
            "fiscal_year": led.fiscal_year,
            "status": FiscalCollectionLedger.__state_labels__.get(led.status, led.status),
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"), requires_confirm=True)
    def close_fiscal_ledger(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(FiscalCollectionLedger, status="ACTIVE"), field(description="运行中征收总账")],
    ) -> dict[str, Any]:
        """年度决算关闭征收总账：高危不可逆操作，封存前须清理全部在途待审批拨付单，封存后严禁重开同年度总账。"""
        led = tx.require(FiscalCollectionLedger, ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("仅运行中的征收总账可决算关闭", code="LEDGER_NOT_ACTIVE")
        pending_disbs = tx.query(FiscalDisbursementOrder, ledger_id=led.ledger_id, status="DRAFT")
        if pending_disbs:
            raise InvariantError(
                f"{led.fiscal_year} 财政年度征收总账（{led.ledger_id}）尚有 {len(pending_disbs)} 笔在途待审批拨付单"
                f"（如 {pending_disbs[0].disbursement_ref}），须先完成拨付或取消全部在途拨付单后方可办理年度决算关账",
                code="PENDING_DISBURSEMENT_BLOCKS_LEDGER_CLOSE",
            )
        led.status = "CLOSED"
        led.last_entry_at = _monotonic_fiscal_now(tx, led)
        return {
            "ledger_id": led.ledger_id,
            "status": FiscalCollectionLedger.__state_labels__.get(led.status, led.status),
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def file_vat_return(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(FiscalCollectionLedger, status="ACTIVE"), field(description="归属征收总账")],
        taxpayer_org: Annotated[str, field(description="纳税人机构编码")],
        period: Annotated[str, field(description="税款所属期：如2026-03")],
        vat_rate: Annotated[Decimal, field(description="法定增值税税率：填小数如0.13/0.09/0.06/0.03/0.01/0")],
        taxable_base: Annotated[Decimal, field(description="不含税销售额·元")],
        input_tax_credit: Annotated[Decimal, field(default=Decimal("0.00"), description="当期进项抵扣·元：一般纳税人可抵扣，小规模填0")] = Decimal("0.00"),
        tax_amount: Annotated[Decimal, field(description="应纳增值税额·元：销项减进项")],
    ) -> dict[str, Any]:
        """受理增值税纳税申报：校验法定税率、小规模资格互斥与进销项抵扣勾稽并生成待入库税单。"""
        led = tx.require(FiscalCollectionLedger, ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("所选征收总账已关闭，不可受理新申报", code="LEDGER_CLOSED")
        org = taxpayer_org.strip()
        per = period.strip()
        if not org or not per:
            raise InvariantError("纳税主体与税款所属期均为必填项", code="FILING_INPUT_REQUIRED")
        base = _q2(taxable_base)
        rate = _norm_vat_rate(vat_rate)
        in_credit = _q2(input_tax_credit)
        tax = _q2(tax_amount)
        if base < _ZERO or tax < _ZERO:
            raise InvariantError("计税依据与应纳税额均不得为负数", code="VAT_NEGATIVE_AMOUNT")
        if in_credit < _ZERO:
            raise InvariantError("当期可抵扣进项税额不得为负数", code="INVALID_INPUT_TAX_CREDIT")
        if rate not in STATUTORY_VAT_RATES:
            raise InvariantError(
                f"税率 {rate} 不属于中国法定增值税税率白名单（0%/1%/3%/6%/9%/13%）",
                code="INVALID_STATUTORY_VAT_RATE",
            )
        tps = tx.query(TaxpayerProfile, taxpayer_org=org)
        if tps and tps[0].taxpayer_type == "SMALL_SCALE":
            if rate not in SMALL_SCALE_VAT_RATES:
                raise InvariantError(
                    f"小规模纳税人「{tps[0].taxpayer_name}」仅适用简易计税征收率（0%/1%/3%），严禁按 {int(rate * Decimal('100'))}% 申报增值税",
                    code="SMALL_SCALE_RATE_MISMATCH",
                )
            if in_credit > _ZERO:
                raise InvariantError(
                    f"小规模纳税人「{tps[0].taxpayer_name}」适用简易计税方法，严禁抵扣进项税额",
                    code="SMALL_SCALE_NO_INPUT_CREDIT",
                )
        output_tax = _q2(base * rate)
        expected_tax = _q2(max(_ZERO, output_tax - in_credit))
        if abs(tax - expected_tax) > _PENNY_TOL:
            raise InvariantError(
                f"增值税进销项勾稽核对不平：不含税销售额 {base} × 法定税率 {rate} = 销项税额 {output_tax}，"
                f"扣减当期进项税额 {in_credit} 应纳税额 {expected_tax}，实报税额 {tax}",
                code="VAT_FORMULA_MISMATCH",
            )
        rec = TaxRemittanceReceipt(
            remittance_ref=tx.generate_id(TaxRemittanceReceipt),
            ledger_id=led.ledger_id,
            taxpayer_org=org,
            tax_type=f"CN_VAT_{int(rate * Decimal('100'))}PCT",
            period=per,
            vat_rate=rate,
            taxable_base=base,
            output_tax_amount=output_tax,
            input_tax_credit=in_credit,
            tax_amount=tax,
            currency="CNY",
            filed_at=_as_utc(tx.now),
            status="FILED",
        )
        tx.add(rec)
        return {
            "remittance_ref": rec.remittance_ref,
            "output_tax_amount": str(rec.output_tax_amount),
            "input_tax_credit": str(rec.input_tax_credit),
            "tax_amount": str(rec.tax_amount),
            "status": rec.status,
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def file_cit_return(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(FiscalCollectionLedger, status="ACTIVE"), field(description="归属征收总账")],
        taxpayer_org: Annotated[str, field(description="纳税人机构编码")],
        period: Annotated[str, field(description="税款所属期：如2026-Q4")],
        taxable_income: Annotated[Decimal, field(description="应纳税所得额·元")],
        cit_rate: Annotated[Decimal, field(default=Decimal("0.25"), description="法定所得税税率：填小数如0.25/0.20/0.15/0.10/0.05")] = Decimal("0.25"),
        tax_amount: Annotated[Decimal, field(description="应纳所得税额·元")],
    ) -> dict[str, Any]:
        """受理企业所得税纳税申报：校验法定所得税率与应纳税额勾稽并生成待入库税单。"""
        led = tx.require(FiscalCollectionLedger, ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("所选征收总账已关闭，不可受理新申报", code="LEDGER_CLOSED")
        org = taxpayer_org.strip()
        per = period.strip()
        if not org or not per:
            raise InvariantError("纳税主体与税款所属期均为必填项", code="FILING_INPUT_REQUIRED")
        income = _q2(taxable_income)
        rate = _norm_vat_rate(cit_rate)
        tax = _q2(tax_amount)
        if income < _ZERO or tax < _ZERO:
            raise InvariantError("应纳税所得额与应纳所得税额均不得为负数", code="INVALID_TAX_REMITTANCE")
        if rate not in STATUTORY_CIT_RATES:
            raise InvariantError(
                f"企业所得税税率 {rate} 不属于中国法定税率白名单（5%/10%/15%/20%/25%）",
                code="INVALID_STATUTORY_CIT_RATE",
            )
        expected_tax = _q2(income * rate)
        if abs(tax - expected_tax) > _PENNY_TOL:
            raise InvariantError(
                f"企业所得税核对不平：应纳税所得额 {income} × 税率 {rate} 应纳税额 {expected_tax}，实报 {tax}",
                code="CIT_FORMULA_MISMATCH",
            )
        rec = TaxRemittanceReceipt(
            remittance_ref=tx.generate_id(TaxRemittanceReceipt),
            ledger_id=led.ledger_id,
            taxpayer_org=org,
            tax_type=f"CN_CIT_{int(rate * Decimal('100'))}PCT",
            period=per,
            vat_rate=rate,
            taxable_base=income,
            output_tax_amount=_ZERO,
            input_tax_credit=_ZERO,
            tax_amount=tax,
            currency="CNY",
            filed_at=_as_utc(tx.now),
            status="FILED",
        )
        tx.add(rec)
        return {
            "remittance_ref": rec.remittance_ref,
            "taxable_base": str(rec.taxable_base),
            "tax_amount": str(rec.tax_amount),
            "status": rec.status,
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def collect_tax_remittance(
        self,
        tx: TxContext,
        *,
        remittance_ref: Annotated[Ref.where(TaxRemittanceReceipt, status="FILED"), field(description="待入库缴税凭证")],
    ) -> dict[str, Any]:
        """确认税款清分入库：核销税单、入账总账并向清算网络外发税款划缴指令。"""
        rec = tx.require(TaxRemittanceReceipt, remittance_ref)
        if rec.status != "FILED":
            raise InvariantError("仅已申报待入库的税单可执行清分入库", code="TAX_NOT_FILED")
        led = tx.require(FiscalCollectionLedger, rec.ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("归属征收总账已关闭，无法确认入库", code="LEDGER_CLOSED")
        now = _monotonic_fiscal_now(tx, led)
        rec.status = "COLLECTED"
        rec.collected_at = now
        led.total_tax_collected = _q2(led.total_tax_collected + rec.tax_amount)
        led.net_treasury_balance = _q2(led.total_tax_collected + led.total_audit_collected - led.total_disbursed)
        led.last_entry_at = now
        if rec.tax_amount > _ZERO:
            tx.emit_service_call(
                ClearingHouseProtocol,
                "transfer_direct",
                params={
                    "transfer_ref": f"TAX-CLR-{rec.remittance_ref}",
                    "commitment_ref": rec.remittance_ref,
                    "from_org": rec.taxpayer_org,
                    "to_org": TAX_AUTHORITY_ORG_ID,
                    "amount": str(rec.tax_amount),
                    "currency": rec.currency,
                },
                idempotency_key=f"TAX-CLR-{rec.remittance_ref}",
                dead_letter_role="TaxLegalReviewRole",
            )
        return {
            "remittance_ref": rec.remittance_ref,
            "total_tax_collected": str(led.total_tax_collected),
            "status": rec.status,
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def void_tax_remittance(
        self,
        tx: TxContext,
        *,
        remittance_ref: Annotated[Ref.where(TaxRemittanceReceipt, status="FILED"), field(description="待作废未入库税单")],
    ) -> dict[str, Any]:
        """作废未入库税务申报单：仅未入库草稿税单允许作废。"""
        rec = tx.require(TaxRemittanceReceipt, remittance_ref)
        if rec.status != "FILED":
            raise InvariantError("仅未入库税单可作废，已入库税款请走退税流程", code="TAX_CANNOT_VOID")
        rec.status = "VOIDED"
        return {"remittance_ref": rec.remittance_ref, "status": rec.status}

    @staticmethod
    def _assert_disbursement_eligible(
        tx: TxContext,
        led: FiscalCollectionLedger,
        recipient_org: str,
        amount: Decimal,
        *,
        include_drafts: bool,
        exclude_disb_ref: str | None = None,
    ) -> None:
        if led.status != "ACTIVE":
            raise InvariantError("征收总账已完成年度决算关闭，严禁办理退税拨付", code="LEDGER_CLOSED")
        org = recipient_org.strip()
        if not org:
            raise InvariantError("受款机构编码不能为空", code="RECIPIENT_ORG_REQUIRED")
        tps = tx.query(TaxpayerProfile, taxpayer_org=org)
        tp = tps[0] if tps else None
        if tp is not None:
            if tp.status in ("DEREGISTERED", "REVOKED"):
                raise InvariantError(
                    f"纳税人「{tp.taxpayer_name}」已注销或被认定为非正常户，严禁办理退税拨付",
                    code="TAXPAYER_INELIGIBLE_FOR_REFUND",
                )
            open_audits = [
                c for c in tx.query(TaxAuditCase, taxpayer_id=tp.taxpayer_id) if c.status in ("ASSESSED", "ENFORCING")
            ]
            if tp.unpaid_audit_balance > _ZERO or open_audits:
                raise InvariantError(
                    f"纳税人「{tp.taxpayer_name}」尚有未清偿税务稽查补税罚没 {tp.unpaid_audit_balance} 元，严禁办理退税拨付",
                    code="UNPAID_AUDIT_BLOCKS_REFUND",
                )
        unpaid_filings = [
            r for r in tx.query(TaxRemittanceReceipt, taxpayer_org=org, status="FILED") if _q2(r.tax_amount) > _ZERO
        ]
        unpaid_filing_sum = _q2(sum((r.tax_amount for r in unpaid_filings), _ZERO))
        tp_unpaid_tax = tp.unpaid_tax_balance if tp is not None else _ZERO
        if tp_unpaid_tax > _ZERO or unpaid_filing_sum > _ZERO:
            total_unpaid = _q2(tp_unpaid_tax + unpaid_filing_sum)
            disp_name = tp.taxpayer_name if tp is not None else org
            raise InvariantError(
                f"纳税人「{disp_name}」尚有未清偿欠税 {total_unpaid} 元，须先完税入库方可办理退税拨付",
                code="UNPAID_TAX_BLOCKS_REFUND",
            )
        collected_total = _q2(led.total_tax_collected + led.total_audit_collected)
        inflight_drafts = (
            _q2(
                sum(
                    (
                        d.amount
                        for d in tx.query(FiscalDisbursementOrder, ledger_id=led.ledger_id, status="DRAFT")
                        if d.disbursement_ref != exclude_disb_ref
                    ),
                    _ZERO,
                )
            )
            if include_drafts
            else _ZERO
        )
        available = _q2(collected_total - led.total_disbursed - inflight_drafts)
        if amount > available:
            if include_drafts and inflight_drafts > _ZERO:
                raise InvariantError(
                    f"本次退税拨付金额 {amount} 元超过当前征收总账可用余额 {available} 元"
                    f"（累计入库 {collected_total} 元，已拨付 {led.total_disbursed} 元，在途待批 {inflight_drafts} 元）",
                    code="FISCAL_DISBURSEMENT_EXCEEDS_AVAILABLE",
                )
            raise InvariantError(
                f"本次退税拨付金额 {amount} 元超过当前征收总账可用余额 {available} 元"
                f"（累计入库 {collected_total} 元，已拨付 {led.total_disbursed} 元）",
                code="FISCAL_DISBURSEMENT_EXCEEDS_AVAILABLE",
            )

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def create_fiscal_disbursement(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(FiscalCollectionLedger, status="ACTIVE"), field(description="归属征收总账")],
        recipient_org: Annotated[str, field(description="受款机构编码")],
        program_code: Annotated[
            str,
            field(
                default="CN_VAT_CREDIT_REFUND",
                choices=tuple(_DISBURSEMENT_PROGRAM_LABELS.keys()),
                choice_labels=_DISBURSEMENT_PROGRAM_LABELS,
                description="退税拨付项目",
            ),
        ] = "CN_VAT_CREDIT_REFUND",
        amount: Annotated[Decimal, field(description="拨付金额·元")],
    ) -> dict[str, Any]:
        """登记退税与财政转移支付单：强校验无欠税稽查欠款且不超总账可用余额后生成待审批拨付单。"""
        led = tx.require(FiscalCollectionLedger, ledger_id)
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("拨付金额必须大于零", code="INVALID_DISBURSEMENT_AMOUNT")
        org = recipient_org.strip()
        prog = program_code.strip()
        if not prog:
            raise InvariantError("退税拨付项目不能为空", code="DISBURSEMENT_PROGRAM_REQUIRED")
        self._assert_disbursement_eligible(tx, led, org, amt, include_drafts=True)
        doc = FiscalDisbursementOrder(
            disbursement_ref=tx.generate_id(FiscalDisbursementOrder),
            ledger_id=led.ledger_id,
            recipient_org=org,
            program_code=prog,
            amount=amt,
            currency="CNY",
            created_at=_as_utc(tx.now),
            status="DRAFT",
        )
        tx.add(doc)
        return {
            "disbursement_ref": doc.disbursement_ref,
            "amount": str(doc.amount),
            "status": FiscalDisbursementOrder.__state_labels__.get(doc.status, doc.status),
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"), requires_confirm=True)
    def disburse_fiscal_transfer(
        self,
        tx: TxContext,
        *,
        disbursement_ref: Annotated[Ref.where(FiscalDisbursementOrder, status="DRAFT"), field(description="待审批拨付单")],
    ) -> dict[str, Any]:
        """执行退税与转移支付拨付：复核无欠税稽查欠款与总账余额后扣减国库并外发清算拨付指令。"""
        doc = tx.require(FiscalDisbursementOrder, disbursement_ref)
        if doc.status != "DRAFT":
            raise InvariantError("仅待拨付状态的单据可执行资金拨付", code="DISBURSE_NOT_DRAFT")
        led = tx.require(FiscalCollectionLedger, doc.ledger_id)
        self._assert_disbursement_eligible(
            tx,
            led,
            doc.recipient_org,
            doc.amount,
            include_drafts=False,
            exclude_disb_ref=doc.disbursement_ref,
        )
        now = _monotonic_fiscal_now(tx, led)
        doc.status = "DISBURSED"
        doc.disbursed_at = now
        led.total_disbursed = _q2(led.total_disbursed + doc.amount)
        led.net_treasury_balance = _q2(led.total_tax_collected + led.total_audit_collected - led.total_disbursed)
        led.last_entry_at = now
        tx.emit_service_call(
            ClearingHouseProtocol,
            "transfer_direct",
            params={
                "transfer_ref": f"DISB-CLR-{doc.disbursement_ref}",
                "commitment_ref": doc.disbursement_ref,
                "from_org": TAX_AUTHORITY_ORG_ID,
                "to_org": doc.recipient_org,
                "amount": str(doc.amount),
                "currency": doc.currency,
            },
            idempotency_key=f"DISB-CLR-{doc.disbursement_ref}",
            dead_letter_role="TaxLegalReviewRole",
        )
        return {
            "disbursement_ref": doc.disbursement_ref,
            "total_disbursed": str(led.total_disbursed),
            "net_treasury_balance": str(led.net_treasury_balance),
            "status": doc.status,
        }

    @op(readonly=False, roles=("TaxFilingRole", "admin"))
    def cancel_fiscal_disbursement(
        self,
        tx: TxContext,
        *,
        disbursement_ref: Annotated[Ref.where(FiscalDisbursementOrder, status="DRAFT"), field(description="待取消拨付单")],
    ) -> dict[str, Any]:
        """取消未拨付退税申请单：终止未出账的拨付草稿。"""
        doc = tx.require(FiscalDisbursementOrder, disbursement_ref)
        if doc.status != "DRAFT":
            raise InvariantError("仅待拨付草稿单可取消", code="DISBURSE_NOT_DRAFT")
        doc.status = "CANCELLED"
        return {"disbursement_ref": doc.disbursement_ref, "status": doc.status}

    # ---------- 电子会计档案十年硬红线保管与销毁鉴定 ----------
    @op(readonly=False, roles=("ArchiveAdminRole", "admin"))
    def archive_tax_document(
        self,
        tx: TxContext,
        *,
        source_doc_type: Annotated[
            str,
            field(
                default="BLUE_INVOICE",
                choices=("BLUE_INVOICE", "RED_INVOICE", "TAX_RECEIPT", "AUDIT_CASE"),
                choice_labels=_ARCHIVE_DOC_TYPE_LABELS,
                description="归档凭证类别",
            ),
        ] = "BLUE_INVOICE",
        source_doc_no: Annotated[str, field(description="归档凭证编号")],
        taxpayer_org: Annotated[str, field(description="纳税人机构编码")],
        retention_years: Annotated[int, field(default=10, description="法定保管年限：严禁低于10年")] = 10,
        accounting_year: Annotated[str, field(default="", description="凭证会计年度：留空按当年，历史补录填四位年份如2015")] = "",
    ) -> dict[str, Any]:
        """建立电子会计档案卷：硬校验保管年限不少于十年并计算法定到期日。"""
        if source_doc_type not in ("BLUE_INVOICE", "RED_INVOICE", "TAX_RECEIPT", "AUDIT_CASE"):
            raise InvariantError("电子档案归档凭证类别非法", code="INVALID_ARCHIVE_DOC_TYPE")
        eff_pol = _latest_effective_policy(tx)
        min_years = max(MIN_ARCHIVE_RETENTION_YEARS, eff_pol.min_archive_years if eff_pol is not None else 10)
        if int(retention_years) < min_years:
            raise InvariantError(
                f"电子会计档案法定保管年限不得少于 {min_years} 年（实填 {retention_years} 年）",
                code="ARCHIVE_RETENTION_TOO_SHORT",
            )
        doc_no = source_doc_no.strip()
        org = taxpayer_org.strip()
        if not doc_no or not org:
            raise InvariantError("归档凭证号与纳税人编码均为必填项", code="ARCHIVE_INPUT_REQUIRED")
        if tx.query(ElectronicTaxArchive, source_doc_type=source_doc_type, source_doc_no=doc_no):
            raise InvariantError(f"凭证 {doc_no} 已建档归卷，严禁重复归档", code="DUPLICATE_ARCHIVE_DOC")
        now = _as_utc(tx.now)
        yr_raw = accounting_year.strip()
        if yr_raw:
            if not (len(yr_raw) == 4 and yr_raw.isdigit()):
                raise InvariantError("凭证会计年度必须为四位年份数字（如 2015）", code="INVALID_ACCOUNTING_YEAR")
            acc_yr = int(yr_raw)
            if acc_yr < 1990 or acc_yr > now.year:
                raise InvariantError(
                    f"凭证会计年度 {acc_yr} 越界，必须位于 1990 至 {now.year} 年之间",
                    code="INVALID_ACCOUNTING_YEAR",
                )
            if acc_yr < now.year:
                # 防倒签核验：已在本库登记的现行凭证严禁篡改早于真实开具/申报/立案年度的会计年度
                doc_real_year: int | None = None
                if source_doc_type == "BLUE_INVOICE":
                    inv_ref = tx.get(BlueInvoice, doc_no)
                    if inv_ref is not None and inv_ref.issued_at is not None:
                        doc_real_year = _as_utc(inv_ref.issued_at).year
                elif source_doc_type == "RED_INVOICE":
                    rinv_ref = tx.get(RedInvoice, doc_no)
                    if rinv_ref is not None and rinv_ref.issued_at is not None:
                        doc_real_year = _as_utc(rinv_ref.issued_at).year
                elif source_doc_type == "TAX_RECEIPT":
                    rec_ref = tx.get(TaxRemittanceReceipt, doc_no)
                    if rec_ref is not None and rec_ref.filed_at is not None:
                        doc_real_year = _as_utc(rec_ref.filed_at).year
                elif source_doc_type == "AUDIT_CASE":
                    case_ref = tx.get(TaxAuditCase, doc_no)
                    if case_ref is not None and case_ref.opened_at is not None:
                        doc_real_year = _as_utc(case_ref.opened_at).year
                if doc_real_year is not None and acc_yr < doc_real_year:
                    raise InvariantError(
                        f"凭证 {doc_no} 实际形成于 {doc_real_year} 年，严禁倒签会计年度为 {acc_yr} 年以规避十年法定保管期",
                        code="ARCHIVE_BACKDATE_FORBIDDEN",
                    )
                # 依据《会计档案管理办法》第十四条：会计档案保管期限自会计年度终了后的第一天起算
                archived_at = datetime(acc_yr + 1, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
            else:
                archived_at = now
        else:
            archived_at = now
        until = _add_calendar_years(archived_at, int(retention_years))
        # 内容摘要 strictly 基于不可变业务要素生成（16位十六进制单行紧凑展示），确保预演与提交之间零虚假并发冲突
        digest = hashlib.sha256(
            f"{source_doc_type}|{doc_no}|{org}|{int(retention_years)}|{yr_raw or 'CURRENT'}".encode("utf-8")
        ).hexdigest()[:16]
        arc = ElectronicTaxArchive(
            archive_id=tx.generate_id(ElectronicTaxArchive),
            source_doc_type=source_doc_type,
            source_doc_no=doc_no,
            taxpayer_org=org,
            content_digest=digest,
            retention_years=int(retention_years),
            archived_at=archived_at,
            retention_expires_at=until,
            status="ARCHIVED",
        )
        tx.add(arc)
        return {
            "archive_id": arc.archive_id,
            "retention_years": arc.retention_years,
            "retention_expires_at": until.isoformat(),
            "status": arc.status,
        }

    @op(readonly=False, roles=("ArchiveAdminRole", "admin"))
    def request_archive_appraisal(
        self,
        tx: TxContext,
        *,
        archive_id: Annotated[Ref.where(ElectronicTaxArchive, status="ARCHIVED"), field(description="待鉴定档案卷")],
        assignee_actor_id: Annotated[str, field(description="特邀鉴定专家")],
    ) -> dict[str, Any]:
        """发起满期档案销毁鉴定：仅满十年到期后可向实名专家定向派发鉴定待办。"""
        arc = tx.require(ElectronicTaxArchive, archive_id)
        if arc.status != "ARCHIVED":
            raise InvariantError("仅在库保管中的档案卷可发起满期销毁鉴定", code="ARCHIVE_NOT_ARCHIVED")
        if arc.retention_expires_at is None or _as_utc(tx.now) < _as_utc(arc.retention_expires_at):
            raise InvariantError(
                f"电子会计档案 {arc.archive_id} 尚未满 {arc.retention_years} 年法定保管期，严禁发起销毁鉴定",
                code="ARCHIVE_RETENTION_NOT_EXPIRED",
            )
        assignee = assignee_actor_id.strip()
        if not assignee.startswith("organ:tax_advisor_"):
            raise InvariantError("必须定向派发给外部特邀鉴定专家本人实名终端账号", code="ADVISOR_ACTOR_INVALID")
        arc.status = "APPRAISAL_PENDING"
        tp_rows = tx.query(TaxpayerProfile, taxpayer_org=arc.taxpayer_org)
        tp_disp = tp_rows[0].taxpayer_name if tp_rows else arc.taxpayer_org
        wi = TaxArchiveAppraisalWorkItem(
            item_id=tx.generate_id(TaxArchiveAppraisalWorkItem),
            archive_id=arc.archive_id,
            appraisal_title=_format_appraisal_title(arc.archive_id, arc.source_doc_no),
            taxpayer_name=tp_disp,
            source_doc_no=arc.source_doc_no,
            from_role=tx.actor.role,
            to_target="TaxLegalAdvisorTerminal",
            reply_role="TaxLegalReviewRole",
            assignee_actor_id=assignee,
            operation="满期档案销毁鉴定",
            summary=f"【满期档案销毁鉴定】卷号 {arc.archive_id}（凭证 {arc.source_doc_no}，已满 {arc.retention_years} 年）",
            payload={
                "档案卷号": arc.archive_id,
                "归档凭证号": arc.source_doc_no,
                "关联纳税人": tp_disp,
                "法定保管年限": f"{arc.retention_years}年",
            },
        )
        tx.add(wi)
        return {"archive_id": arc.archive_id, "鉴定待办单号": wi.item_id, "status": arc.status}

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"))
    def apply_archive_appraisal_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.where(TaxArchiveAppraisalWorkItem, status="COMPLETED"), field(description="已办结鉴定待办")],
    ) -> dict[str, Any]:
        """核销满期档案销毁鉴定回执：由二道防线法制复核岗实名签批放行或退回续存。"""
        wi = tx.require(TaxArchiveAppraisalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("特邀鉴定专家尚未办结该鉴定待办", code="APPRAISAL_NOT_DONE")
        arc = tx.require(ElectronicTaxArchive, wi.archive_id)
        if arc.status != "APPRAISAL_PENDING":
            st_zh = ElectronicTaxArchive.__state_labels__.get(arc.status, arc.status)
            raise InvariantError(
                f"电子会计档案 {arc.archive_id} 当前状态为「{st_zh}」，不在待核销状态，无需重复办理",
                code="ARCHIVE_NOT_PENDING_APPRAISAL",
            )
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        passed = wi.status == "COMPLETED" and bool(res.get("approved", False)) and bool(res.get("retention_verified", False))
        if passed:
            approver_name = _resolve_actor_display_name(tx.actor)
            if not approver_name or _has_machine_actor_prefix(approver_name):
                raise InvariantError(
                    "满期电子会计档案销毁放行属于高敏法定追责审批节点，严禁系统自动中继代批，须由二道防线法制复核专员实名核销",
                    code="SYSTEM_RELAY_APPROVAL_FORBIDDEN",
                )
            wi.appraisal_approved = True
            arc.appraisal_passed = True
            arc.legal_approved_by = approver_name
            arc.status = "APPROVED_FOR_DESTROY"
        else:
            wi.appraisal_approved = False
            arc.appraisal_passed = False
            arc.legal_approved_by = ""
            arc.status = "ARCHIVED"
        return {
            "archive_id": arc.archive_id,
            "appraisal_passed": arc.appraisal_passed,
            "legal_approved_by": arc.legal_approved_by,
            "status": ElectronicTaxArchive.__state_labels__.get(arc.status, arc.status),
        }

    @op(readonly=False, roles=("ArchiveAdminRole", "admin"), requires_confirm=True)
    def destroy_electronic_archive(
        self,
        tx: TxContext,
        *,
        archive_id: Annotated[Ref.where(ElectronicTaxArchive, status="APPROVED_FOR_DESTROY"), field(description="待销毁电子档案")],
    ) -> dict[str, Any]:
        """执行满期电子会计档案销毁：严禁未满十年或未经法制放行销毁。"""
        arc = tx.require(ElectronicTaxArchive, archive_id)
        if arc.status != "APPROVED_FOR_DESTROY" or not arc.appraisal_passed or not arc.legal_approved_by:
            raise InvariantError("档案未完成满期专家鉴定与二道防线法制复核批准，严禁销毁", code="ARCHIVE_DESTROY_UNAPPROVED")
        now = _as_utc(tx.now)
        if arc.retention_expires_at is None or now < _as_utc(arc.retention_expires_at):
            raise InvariantError("电子会计档案未满法定十年保管期，严禁销毁", code="ARCHIVE_RETENTION_NOT_EXPIRED")
        arc.destroyed_at = now
        arc.status = "DESTROYED"
        return {"archive_id": arc.archive_id, "destroyed_at": now.isoformat(), "status": arc.status}

    # ---------- 税务稽查执法、强制划缴与二道防线法制复议 ----------
    @op(readonly=False, roles=("TaxAuditRole", "admin"))
    def open_audit_case(
        self,
        tx: TxContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="被稽查纳税人")],
        ledger_id: Annotated[Ref.where(FiscalCollectionLedger, status="ACTIVE"), field(description="入库征收总账")],
        period: Annotated[str, field(description="稽查所属税期")],
        verified_tax_due: Annotated[Decimal, field(description="核定应纳税额·元")],
        declared_tax_paid: Annotated[Decimal, field(description="原申报已缴额·元")],
        internal_clue_note: Annotated[str, field(default="", description="内部案源线索：强制脱敏")] = "",
    ) -> dict[str, Any]:
        """立案发起税务稽查检查：登记核定应纳税额与脱敏内部案源线索。"""
        tp = tx.require(TaxpayerProfile, taxpayer_id)
        led = tx.require(FiscalCollectionLedger, ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("所选征收总账已关闭", code="LEDGER_CLOSED")
        v_due = _q2(verified_tax_due)
        d_paid = _q2(declared_tax_paid)
        if v_due < _ZERO or d_paid < _ZERO:
            raise InvariantError("稽查核定与原申报税额不可为负", code="AUDIT_CASE_NEGATIVE_AMOUNT")
        case = TaxAuditCase(
            case_id=tx.generate_id(TaxAuditCase),
            taxpayer_name=tp.taxpayer_name,
            taxpayer_id=tp.taxpayer_id,
            ledger_id=led.ledger_id,
            period=period.strip() or "2026-Q1",
            verified_tax_due=v_due,
            declared_tax_paid=d_paid,
            tax_bureau_org=tp.tax_bureau_org,
            internal_clue_note=internal_clue_note.strip() or None,
            opened_at=_as_utc(tx.now),
            status="OPEN",
        )
        tx.add(case)
        return {"case_id": case.case_id, "status": TaxAuditCase.__state_labels__.get(case.status, case.status)}

    @op(readonly=False, roles=("TaxAuditRole", "admin"))
    def conclude_audit_clean(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(TaxAuditCase, status="OPEN"), field(description="检查中稽查案件")],
        finding_note: Annotated[str, field(default="经检查申报纳税足额合规，无偷逃税款", description="稽查结案说明")] = "经检查申报纳税足额合规，无偷逃税款",
    ) -> dict[str, Any]:
        """税务稽查合规结案放行：核验无少缴税款后结案。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status != "OPEN":
            raise InvariantError("仅立案检查中的稽查案件可结案放行", code="AUDIT_CASE_NOT_OPEN")
        if case.declared_tax_paid < case.verified_tax_due:
            raise InvariantError("案件存在少缴税款差额，禁止无罪放行结案", code="CANNOT_CLEAR_TAX_EVASION")
        case.finding_note = finding_note.strip() or "核查合规结案"
        case.settled_at = _as_utc(tx.now)
        case.status = "CLEARED"
        return {"case_id": case.case_id, "status": case.status}

    @op(readonly=False, roles=("TaxAuditRole", "admin"), requires_confirm=True)
    def assess_audit_penalty(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(TaxAuditCase, status="OPEN"), field(description="检查中稽查案件")],
        decision_no: Annotated[str, field(description="处罚决定书编号")],
        late_fee: Annotated[Decimal, field(default=Decimal("0.00"), description="加收滞纳金·元")] = Decimal("0.00"),
        fine_multiplier: Annotated[Decimal, field(default=Decimal("0.50"), description="行政罚款倍数：法定0至5倍")] = Decimal("0.50"),
        finding_note: Annotated[str, field(default="查实少缴增值税款，依法追缴并处行政罚款", description="处理处罚结论")] = "查实少缴增值税款，依法追缴并处行政罚款",
    ) -> dict[str, Any]:
        """下达稽查补税滞纳金与处罚决定：自动降级为D级信用并锁定注销与信用修复。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status != "OPEN":
            raise InvariantError("仅检查中的案件可下达处理处罚决定", code="AUDIT_CASE_NOT_OPEN")
        if case.verified_tax_due <= case.declared_tax_paid:
            raise InvariantError("未查实少缴税款差额，禁止滥用税务处罚", code="NO_EVASION_TO_ASSESS")
        dec = decision_no.strip()
        if not dec:
            raise InvariantError("下达处理处罚决定必须填写决定书编号", code="DECISION_NO_REQUIRED")
        if tx.query(TaxAuditCase, decision_no=dec):
            raise InvariantError(f"决定书编号「{dec}」已存在，严禁重复下达", code="DUPLICATE_DECISION_NO")
        lf = _q2(late_fee)
        mult = _q4(fine_multiplier)
        if lf < _ZERO or mult < _ZERO or mult > Decimal("5.0000"):
            raise InvariantError("滞纳金不可为负且法定罚款倍数须位于 0 至 5 倍区间", code="INVALID_PENALTY_PARAM")
        evaded = _q2(case.verified_tax_due - case.declared_tax_paid)
        fine = _q2(evaded * mult)
        due = _q2(evaded + lf + fine)
        tp = tx.require(TaxpayerProfile, case.taxpayer_id)
        case.evaded_tax = evaded
        case.late_fee = lf
        case.fine_amount = fine
        case.total_due = due
        case.decision_no = dec
        case.finding_note = finding_note.strip() or "查实偷逃税款并下达处罚决定"
        case.assessed_at = _as_utc(tx.now)
        case.prior_credit_grade = tp.credit_grade
        case.notice_delivery_status = "PENDING"
        case.status = "ASSESSED"
        tp.unpaid_audit_balance = _q2(tp.unpaid_audit_balance + due)
        tp.credit_grade = "D"
        notice_wi = TaxAuditNoticeWorkItem(
            item_id=tx.generate_id(TaxAuditNoticeWorkItem),
            case_id=case.case_id,
            notice_title=f"稽查处罚决定{dec}·{case.case_id}",
            taxpayer_name=tp.taxpayer_name,
            taxpayer_org=tp.taxpayer_org,
            ref_doc_no=dec,
            notice_kind="税务处理处罚决定送达",
            from_role=tx.actor.role,
            to_target="TaxpayerTerminal",
            reply_role="TaxAuditRole",
            operation="稽查处罚决定送达",
            summary=f"【稽查处罚决定送达】{tp.taxpayer_name} 应补税滞纳金罚款合计 {due:,.2f} 元（文书 {dec}）",
            payload={
                "案件编号": case.case_id,
                "决定书编号": dec,
                "补税金额（元）": str(evaded),
                "滞纳金（元）": str(lf),
                "行政罚款（元）": str(fine),
                "合计应缴（元）": str(due),
            },
        )
        tx.add(notice_wi)
        return {
            "case_id": case.case_id,
            "total_due": str(due),
            "credit_grade": tp.credit_grade,
            "送达待办单号": notice_wi.item_id,
            "status": case.status,
        }

    @op(readonly=False, roles=("TaxAuditRole", "TaxLegalReviewRole", "admin"))
    def apply_audit_notice_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[TaxAuditNoticeWorkItem], field(description="已回执送达待办")],
    ) -> dict[str, Any]:
        """登记涉税文书送达回执：根据外部接收方签收或拒签结果同步更新稽查案件文书送达状态。"""
        wi = tx.require(TaxAuditNoticeWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("外部接收方尚未完成签收或拒签退回，无法登记文书送达回执", code="AUDIT_NOTICE_NOT_DONE")
        case: TaxAuditCase | None = None
        if wi.case_id:
            case = tx.get(TaxAuditCase, wi.case_id)
        if case is None and wi.ref_doc_no:
            matched = tx.query(TaxAuditCase, decision_no=wi.ref_doc_no)
            case = matched[0] if matched else None
        if case is None:
            return {"item_id": wi.item_id, "处理结果": "非稽查文书通知，无需联动稽查案件"}
        if case.status != "ASSESSED":
            return {
                "case_id": case.case_id,
                "文书送达状态": (TaxAuditCase.__oo_fields__["notice_delivery_status"].choice_labels or {}).get(
                    case.notice_delivery_status, case.notice_delivery_status
                ),
            }
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        delivered = wi.status == "COMPLETED" and bool(res.get("acknowledged", True))
        if delivered:
            case.notice_delivery_status = "DELIVERED"
        elif case.notice_delivery_status != "DELIVERED":
            case.notice_delivery_status = "REFUSED"
        return {
            "case_id": case.case_id,
            "item_id": wi.item_id,
            "文书送达状态": (TaxAuditCase.__oo_fields__["notice_delivery_status"].choice_labels or {}).get(
                case.notice_delivery_status, case.notice_delivery_status
            ),
        }

    @op(readonly=False, roles=("TaxAuditRole", "admin"))
    def resend_audit_notice(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(TaxAuditCase, status="ASSESSED"), field(description="待重发处罚文书案件")],
        redelivery_note: Annotated[str, field(default="已核对文书要素与送达地址，重新派发送达签收", description="重新送达说明")] = "已核对文书要素与送达地址，重新派发送达签收",
    ) -> dict[str, Any]:
        """重发稽查处罚送达文书：外部接收方拒签退回后更正核验要素并生成新送达待办，保留历史拒签记录。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status != "ASSESSED":
            raise InvariantError("仅已下达处罚决定且未结案的稽查案件可重发送达文书", code="AUDIT_CASE_NOT_ASSESSED")
        if case.notice_delivery_status == "DELIVERED":
            raise InvariantError("该案件税务处理处罚决定书已完成送达签收，无需重复送达", code="AUDIT_NOTICE_ALREADY_DELIVERED")
        active_notices = [
            w for w in tx.query(TaxAuditNoticeWorkItem, case_id=case.case_id) if w.status in ("OPEN", "IN_PROGRESS")
        ]
        if active_notices:
            raise InvariantError(
                f"稽查案件 {case.case_id} 尚有在途送达待办（{active_notices[0].item_id}）未办结，请勿重复派发",
                code="ACTIVE_AUDIT_NOTICE_EXISTS",
            )
        tp = tx.require(TaxpayerProfile, case.taxpayer_id)
        clean_note = redelivery_note.strip() or "已核对文书要素与送达地址，重新派发送达签收"
        case.notice_delivery_status = "PENDING"
        notice_wi = TaxAuditNoticeWorkItem(
            item_id=tx.generate_id(TaxAuditNoticeWorkItem),
            case_id=case.case_id,
            notice_title=f"重发处罚决定{case.decision_no}·{case.case_id}",
            taxpayer_name=tp.taxpayer_name,
            taxpayer_org=tp.taxpayer_org,
            ref_doc_no=case.decision_no,
            notice_kind="税务处理处罚决定重发送达",
            from_role=tx.actor.role,
            to_target="TaxpayerTerminal",
            reply_role="TaxAuditRole",
            operation="稽查处罚决定重发送达",
            summary=f"【重发稽查处罚决定送达】{tp.taxpayer_name} 应补税滞纳金罚款合计 {case.total_due:,.2f} 元（文书 {case.decision_no}）",
            payload={
                "案件编号": case.case_id,
                "决定书编号": case.decision_no,
                "合计应缴（元）": str(case.total_due),
                "重新送达说明": clean_note,
            },
        )
        tx.add(notice_wi)
        return {
            "case_id": case.case_id,
            "送达待办单号": notice_wi.item_id,
            "文书送达状态": "待签收送达",
        }

    @op(readonly=False, roles=("TaxAuditRole", "admin"), requires_confirm=True)
    def enforce_audit_levy(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[TaxAuditCase], field(description="待执行稽查案件")],
        levy_amount: Annotated[Decimal, field(description="强制划缴金额·元")],
    ) -> dict[str, Any]:
        """执行税务稽查强制划缴：校验处罚决定书已依法送达签收后向清算网络发起强制扣划并核减待清偿余额。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status not in ("ASSESSED", "ENFORCING"):
            raise InvariantError("仅已下达处罚决定或执行中的稽查案件可强制划缴", code="AUDIT_NOT_ENFORCEABLE")
        if case.notice_delivery_status != "DELIVERED":
            st_zh = (TaxAuditCase.__oo_fields__["notice_delivery_status"].choice_labels or {}).get(
                case.notice_delivery_status, case.notice_delivery_status
            )
            raise InvariantError(
                f"稽查案件 {case.case_id} 的处理处罚决定书尚未完成法定送达签收（当前文书送达状态：{st_zh}），"
                "依法严禁绕过文书送达程序强行推进强制执行划缴",
                code="AUDIT_NOTICE_NOT_DELIVERED",
            )
        amt = _q2(levy_amount)
        remaining = _q2(case.total_due - case.collected_amount)
        if amt <= _ZERO or amt > remaining:
            raise InvariantError(f"强制划缴金额 {amt} 越界，当前剩余应缴 {remaining} 元", code="INVALID_LEVY_AMOUNT")
        led = tx.require(FiscalCollectionLedger, case.ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("归属征收总账已关闭", code="LEDGER_CLOSED")
        tp = tx.require(TaxpayerProfile, case.taxpayer_id)
        now = _monotonic_fiscal_now(tx, led)
        case.collected_amount = _q2(case.collected_amount + amt)
        case.enforced_levy_amount = _q2(case.enforced_levy_amount + amt)
        case.enforced_levy_count += 1
        tp.unpaid_audit_balance = _q2(max(_ZERO, tp.unpaid_audit_balance - amt))
        led.total_audit_collected = _q2(led.total_audit_collected + amt)
        led.net_treasury_balance = _q2(led.total_tax_collected + led.total_audit_collected - led.total_disbursed)
        led.last_entry_at = now
        if case.collected_amount == case.total_due:
            case.status = "SETTLED"
            case.settled_at = now
        else:
            case.status = "ENFORCING"
        transfer_ref = f"AUD-LEVY-{case.case_id}-{case.enforced_levy_count}"
        tx.emit_service_call(
            ClearingHouseProtocol,
            "transfer_direct",
            params={
                "transfer_ref": transfer_ref,
                "commitment_ref": case.case_id,
                "from_org": tp.taxpayer_org,
                "to_org": TAX_AUTHORITY_ORG_ID,
                "amount": str(amt),
                "currency": "CNY",
            },
            idempotency_key=transfer_ref,
            dead_letter_role="TaxLegalReviewRole",
        )
        return {
            "case_id": case.case_id,
            "collected_amount": str(case.collected_amount),
            "unpaid_audit_balance": str(tp.unpaid_audit_balance),
            "status": case.status,
        }

    @op(readonly=False, roles=("TaxAuditRole", "admin"))
    def record_audit_voluntary_payment(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[TaxAuditCase], field(description="待清偿稽查案件")],
        amount: Annotated[Decimal, field(description="主动补缴金额·元")],
    ) -> dict[str, Any]:
        """登记稽查补税罚没主动清偿：核减待清偿余额并外发国库清算划缴，全额清偿后解锁信用修复。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status not in ("ASSESSED", "ENFORCING"):
            raise InvariantError("仅未清偿的已处罚案件可登记补缴清偿", code="AUDIT_NOT_PAYABLE")
        if case.notice_delivery_status == "REFUSED":
            raise InvariantError(
                f"稽查案件 {case.case_id} 的处罚决定文书已被拒签退回，须先完成重发送达签收方可办理清偿入库",
                code="AUDIT_NOTICE_REFUSED_MUST_RESEND",
            )
        amt = _q2(amount)
        remaining = _q2(case.total_due - case.collected_amount)
        if amt <= _ZERO or amt > remaining:
            raise InvariantError(f"主动补缴金额 {amt} 越界，当前剩余应缴 {remaining} 元", code="INVALID_PAYMENT_AMOUNT")
        led = tx.require(FiscalCollectionLedger, case.ledger_id)
        if led.status != "ACTIVE":
            raise InvariantError("归属征收总账已关闭", code="LEDGER_CLOSED")
        tp = tx.require(TaxpayerProfile, case.taxpayer_id)
        now = _monotonic_fiscal_now(tx, led)
        if case.notice_delivery_status == "PENDING":
            case.notice_delivery_status = "DELIVERED"
            for wi in tx.query(TaxAuditNoticeWorkItem, case_id=case.case_id):
                if wi.status in ("OPEN", "IN_PROGRESS"):
                    wi.status = "COMPLETED"
                    wi.resolution = "纳税人已主动补缴清偿，视同签收处罚决定文书"
                    wi.result_payload = {
                        "acknowledged": True,
                        "event_type": "涉税文书送达通知",
                        "remark": "纳税人主动补缴清偿并确认文书",
                    }
        case.collected_amount = _q2(case.collected_amount + amt)
        case.voluntary_payment_count += 1
        tp.unpaid_audit_balance = _q2(max(_ZERO, tp.unpaid_audit_balance - amt))
        led.total_audit_collected = _q2(led.total_audit_collected + amt)
        led.net_treasury_balance = _q2(led.total_tax_collected + led.total_audit_collected - led.total_disbursed)
        led.last_entry_at = now
        if case.collected_amount == case.total_due:
            case.status = "SETTLED"
            case.settled_at = now
        transfer_ref = f"AUD-PAY-{case.case_id}-{case.voluntary_payment_count}"
        tx.emit_service_call(
            ClearingHouseProtocol,
            "transfer_direct",
            params={
                "transfer_ref": transfer_ref,
                "commitment_ref": case.case_id,
                "from_org": tp.taxpayer_org,
                "to_org": TAX_AUTHORITY_ORG_ID,
                "amount": str(amt),
                "currency": "CNY",
            },
            idempotency_key=transfer_ref,
            dead_letter_role="TaxLegalReviewRole",
        )
        return {
            "case_id": case.case_id,
            "collected_amount": str(case.collected_amount),
            "unpaid_audit_balance": str(tp.unpaid_audit_balance),
            "status": case.status,
        }

    @op(readonly=False, roles=("TaxLegalReviewRole", "admin"), requires_confirm=True)
    def revoke_audit_decision(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(TaxAuditCase, status="ASSESSED"), field(description="待复议撤销案件")],
        review_reason: Annotated[str, field(description="行政复议撤销理由")],
    ) -> dict[str, Any]:
        """法制复议撤销稽查决定：仅未扣划收款案件可直接撤销并冲回待清偿余额。"""
        case = tx.require(TaxAuditCase, case_id)
        if case.status != "ASSESSED":
            raise InvariantError("仅未进入强制执行的已裁定案件可直接复议撤销", code="AUDIT_CANNOT_REVOKE")
        if case.collected_amount > _ZERO:
            raise InvariantError("该案件已发生税款罚没入库，请先走法定误收退税流程", code="AUDIT_ALREADY_COLLECTED")
        reason = review_reason.strip()
        if not reason:
            raise InvariantError("法制复议撤销必须写明法定理由", code="REVIEW_REASON_REQUIRED")
        tp = tx.require(TaxpayerProfile, case.taxpayer_id)
        tp.unpaid_audit_balance = _q2(max(_ZERO, tp.unpaid_audit_balance - case.total_due))
        other_active_penalties = [
            c
            for c in tx.query(TaxAuditCase, taxpayer_id=tp.taxpayer_id)
            if c.case_id != case.case_id and c.status in ("ASSESSED", "ENFORCING")
        ]
        if (
            not other_active_penalties
            and tp.unpaid_audit_balance == _ZERO
            and tp.status != "REVOKED"
            and tp.credit_grade == "D"
        ):
            tp.credit_grade = (
                case.prior_credit_grade
                if case.prior_credit_grade in ("A", "B", "M", "C", "D")
                else "B"
            )
        case.finding_note = f"【法制复议撤销】{reason}"
        case.settled_at = _as_utc(tx.now)
        case.status = "REVOKED_BY_REVIEW"
        for wi in tx.query(TaxAuditNoticeWorkItem, case_id=case.case_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = "处罚决定已依法复议撤销，送达待办自动作废"
        return {
            "case_id": case.case_id,
            "unpaid_audit_balance": str(tp.unpaid_audit_balance),
            "credit_grade": _CREDIT_GRADE_LABELS.get(tp.credit_grade, tp.credit_grade),
            "status": case.status,
        }

    # ---------- 内部只读全景看板 ----------
    @op(
        readonly=True,
        roles=(
            "TaxRegistryRole",
            "InvoiceCreditRole",
            "TaxFilingRole",
            "ArchiveAdminRole",
            "TaxAuditRole",
            "TaxLegalReviewRole",
            "admin",
        ),
    )
    def inspect_taxpayer_overview(
        self,
        ctx: ReadContext,
        *,
        taxpayer_id: Annotated[Ref[TaxpayerProfile], field(description="待查验纳税人")],
    ) -> dict[str, Any]:
        """纳税人全景台账看板：只读汇总信用等级、授信额度、开票与稽查待清偿状态。"""
        tp = ctx.get(TaxpayerProfile, taxpayer_id)
        if tp is None:
            raise InvariantError(f"未找到纳税人档案 {taxpayer_id}", code="TAXPAYER_NOT_FOUND")
        credits = ctx.query(CreditLimitLedger, taxpayer_id=tp.taxpayer_id, status="ACTIVE")
        total_limit = _q2(sum((cr.approved_limit for cr in credits), _ZERO))
        total_used = _q2(sum((cr.used_amount for cr in credits), _ZERO))
        open_audits = [
            c for c in ctx.query(TaxAuditCase, taxpayer_id=tp.taxpayer_id) if c.status in ("OPEN", "ASSESSED", "ENFORCING")
        ]
        return {
            "纳税人档案号": tp.taxpayer_id,
            "纳税人名称": tp.taxpayer_name,
            "统一社会信用代码": tp.uscc,
            "当前状态": TaxpayerProfile.__state_labels__.get(tp.status, tp.status),
            "纳税信用等级": tp.credit_grade,
            "当前生效授信总额": str(total_limit),
            "已开具数电票净额": str(total_used),
            "未清偿稽查欠款": str(tp.unpaid_audit_balance),
            "在办稽查案件数": len(open_audits),
        }


# =====================================================================
# 9. 标准水平协议实现：PublicFiscalProtocol (proto-fiscal@1.0.0)
# =====================================================================
@cn_tax_authority.service
class StdPublicFiscalService(Service, PublicFiscalProtocol):
    """标准跨机构公共财政公开服务（实现 proto-fiscal@1.0.0，严守中国增值税法红线与零信任防冒名）。"""

    @op(description="跨机构纳税申报：按申报凭证号幂等受理并强校验法定增值税率与价税分离")
    def file_tax_remittance(
        self,
        tx: TxContext,
        actor: Actor,
        remittance_ref: Annotated[str, field(description="申报凭证号")],
        taxpayer_org: Annotated[str, field(description="纳税人机构编码")],
        tax_type: Annotated[str, field(description="申报税种")],
        period: Annotated[str, field(description="税款所属期")],
        taxable_base: Annotated[Decimal, field(description="不含税计税额·元")],
        tax_amount: Annotated[Decimal, field(description="应纳税额·元")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> TaxRemittanceDTO:
        if actor.actor_id.startswith("fed:") and actor.actor_id[4:] != taxpayer_org:
            raise PermissionDeniedError(
                f"越权申报拦截：调用机构 {actor.actor_id[4:]!r} 无权冒名代 {taxpayer_org!r} 申报缴税",
                code="UNAUTHORIZED_TAXPAYER_FILING",
            )
        ref = remittance_ref.strip()
        if not ref:
            raise InvariantError("缴税申报凭证号不能为空", code="REMITTANCE_REF_REQUIRED")
        existing = tx.get(TaxRemittanceReceipt, ref)
        if existing is not None:
            if existing.taxpayer_org != taxpayer_org:
                raise PermissionDeniedError(
                    f"凭证号 {ref!r} 已归属其他纳税主体，禁止冒用",
                    code="REMITTANCE_REF_OWNERSHIP_CONFLICT",
                )
            return _to_remittance_dto(existing)
        base, tax, vat_rate = _validate_protocol_tax_filing(tax_type, taxable_base, tax_amount)
        org = taxpayer_org.strip()
        if vat_rate is not None:
            tps = tx.query(TaxpayerProfile, taxpayer_org=org)
            if tps and tps[0].taxpayer_type == "SMALL_SCALE" and vat_rate not in SMALL_SCALE_VAT_RATES:
                raise InvariantError(
                    f"小规模纳税人「{tps[0].taxpayer_name}」严禁按一般纳税人税率 {vat_rate} 申报增值税",
                    code="SMALL_SCALE_RATE_MISMATCH",
                )
        led = _get_or_open_active_ledger(tx, period)
        rec = TaxRemittanceReceipt(
            remittance_ref=ref,
            ledger_id=led.ledger_id,
            taxpayer_org=org,
            tax_type=tax_type.strip(),
            period=period.strip(),
            vat_rate=vat_rate,
            taxable_base=base,
            output_tax_amount=_q2(base * vat_rate) if vat_rate is not None else _ZERO,
            input_tax_credit=_ZERO,
            tax_amount=tax,
            currency=currency.strip().upper() or "CNY",
            filed_at=_as_utc(tx.now),
            status="FILED",
        )
        tx.add(rec)
        return _to_remittance_dto(rec)

    @op(description="跨机构退税与拨付申请：按拨付单号幂等提交退税或公共转移支付申请")
    def request_public_transfer(
        self,
        tx: TxContext,
        actor: Actor,
        disbursement_ref: Annotated[str, field(description="退税拨付单号")],
        recipient_org: Annotated[str, field(description="受款机构编码")],
        program_code: Annotated[str, field(description="退税拨付项目")],
        amount: Annotated[Decimal, field(description="拨付金额·元")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> FiscalDisbursementDTO:
        if actor.actor_id.startswith("fed:") and actor.actor_id[4:] != recipient_org:
            raise PermissionDeniedError(
                f"越权申领拦截：调用机构 {actor.actor_id[4:]!r} 无权冒名代 {recipient_org!r} 申领财政拨付",
                code="UNAUTHORIZED_RECIPIENT_CLAIM",
            )
        ref = disbursement_ref.strip()
        if not ref:
            raise InvariantError("拨付单号不能为空", code="DISBURSEMENT_REF_REQUIRED")
        existing = tx.get(FiscalDisbursementOrder, ref)
        if existing is not None:
            if existing.recipient_org != recipient_org:
                raise PermissionDeniedError(
                    f"拨付单号 {ref!r} 已归属其他受款主体，禁止冒用",
                    code="DISBURSEMENT_REF_OWNERSHIP_CONFLICT",
                )
            return _to_disbursement_dto(existing)
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("公共转移支付申请金额必须大于零", code="INVALID_DISBURSEMENT_AMOUNT")
        led = _get_or_open_active_ledger(tx)
        doc = FiscalDisbursementOrder(
            disbursement_ref=ref,
            ledger_id=led.ledger_id,
            recipient_org=recipient_org.strip(),
            program_code=program_code.strip(),
            amount=amt,
            currency=currency.strip().upper() or "CNY",
            created_at=_as_utc(tx.now),
            status="DRAFT",
        )
        tx.add(doc)
        return _to_disbursement_dto(doc)

    @op(readonly=True, description="查询纳税申报与入库回执：凭申报凭证号查验申报与清分入库状态")
    def get_fiscal_receipt(
        self,
        ctx: ReadContext,
        actor: Actor,
        remittance_ref: Annotated[str, field(description="申报凭证号")],
    ) -> TaxRemittanceDTO:
        rec = ctx.require(TaxRemittanceReceipt, remittance_ref)
        if actor.actor_id.startswith("fed:") and actor.actor_id[4:] != rec.taxpayer_org:
            raise PermissionDeniedError(
                f"越权查询拦截：调用机构 {actor.actor_id[4:]!r} 无权窥探他人缴税凭证",
                code="UNAUTHORIZED_RECEIPT_ACCESS",
            )
        return _to_remittance_dto(rec)


# =====================================================================
# 10. 对外公开数电票查验与纳税信用查询门户（绝不泄露授信余额与脱敏线索）
# =====================================================================
@cn_tax_authority.service
class PublicTaxPortal(Service):
    """对外公开税务查验门户：提供三要素数电票真伪查验与公开纳税信用查询，严禁泄露内部授信与稽查线索。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def verify_invoice_public(
        self,
        ctx: ReadContext,
        *,
        invoice_no: Annotated[str, field(description="数电票号码")],
        issue_date: Annotated[str, field(description="开票日期：格式YYYY-MM-DD")],
        total_amount: Annotated[Decimal, field(description="票面价税合计·元")],
    ) -> dict[str, Any]:
        """三要素查验数电票真伪：区分票面真伪与有效可抵扣状态，严禁泄露授信余额或经营规模。"""
        inv = ctx.get(BlueInvoice, invoice_no.strip())
        if inv is None or inv.issued_at is None:
            return {
                "票面真伪": "未通过三要素核验",
                "是否有效": False,
                "是否可抵扣": "否（核验未通过）",
            }
        cn_tz = timezone(timedelta(hours=8))
        inv_date = _as_utc(inv.issued_at).astimezone(cn_tz).strftime("%Y-%m-%d")
        if inv_date != issue_date.strip() or _q2(total_amount) != _q2(inv.total_amount):
            return {
                "票面真伪": "未通过三要素核验",
                "是否有效": False,
                "是否可抵扣": "否（核验未通过）",
            }
        is_valid = inv.status != "FULL_RED"
        if inv.status == "FULL_RED":
            deductible = "否（已全额冲红）"
        elif inv.status == "PARTIAL_RED":
            rem = _q2(inv.total_amount - inv.red_offset_total)
            deductible = f"仅剩余未冲红部分有效（剩余 {rem} 元，已冲红 {inv.red_offset_total} 元）"
        else:
            deductible = "是（正常有效）"
        return {
            "票面真伪": "核验一致",
            "是否有效": is_valid,
            "是否可抵扣": deductible,
            "发票号码": inv.invoice_no,
            "开票日期": inv_date,
            "价税合计": str(inv.total_amount),
            "票面状态": BlueInvoice.__state_labels__.get(inv.status, inv.status),
        }

    @op(readonly=True)
    def query_taxpayer_credit_public(
        self,
        ctx: ReadContext,
        *,
        uscc: Annotated[str, field(description="统一社会信用代码：18位代码")],
    ) -> dict[str, Any]:
        """公开查询企业纳税信用等级：仅展示公开信用与存续状态，绝不泄露内部风险与稽查线索。"""
        rows = ctx.query(TaxpayerProfile, uscc=uscc.strip().upper())
        if not rows:
            return {"是否查得": False, "提示说明": "未查到该统一社会信用代码对应的公开税务登记信息"}
        tp = rows[0]
        return {
            "是否查得": True,
            "纳税人名称": tp.taxpayer_name,
            "统一社会信用代码": tp.uscc,
            "纳税信用等级": tp.credit_grade,
            "信用等级说明": _CREDIT_GRADE_LABELS.get(tp.credit_grade, tp.credit_grade),
            "税务登记状态": TaxpayerProfile.__state_labels__.get(tp.status, tp.status),
        }


# =====================================================================
# 11. 业务全景流程声明
# =====================================================================
cn_tax_authority.flow(
    "cn_tax_authority_main_flow",
    title="中国税务征管与数电票全生命周期主流程",
    description="纳税人资格登记、数电票授信与蓝红字开具冲红、增值税申报入库、退税拨付、十年电子档案与税务稽查复议闭环",
    entities=(
        TaxPolicy,
        TaxpayerProfile,
        CreditLimitLedger,
        CreditAdjustmentOrder,
        BlueInvoice,
        RedInfoConfirmation,
        RedInvoice,
        FiscalCollectionLedger,
        TaxRemittanceReceipt,
        FiscalDisbursementOrder,
        ElectronicTaxArchive,
        TaxAuditCase,
    ),
    work_items=(
        TaxCreditReviewWorkItem,
        TaxArchiveAppraisalWorkItem,
        TaxAuditNoticeWorkItem,
    ),
    roles=(
        TaxRegistryRole,
        InvoiceCreditRole,
        TaxFilingRole,
        ArchiveAdminRole,
        TaxAuditRole,
        TaxLegalReviewRole,
    ),
)

__all__ = [
    "DEFAULT_TAX_BUREAU_ORG",
    "TAX_AUTHORITY_ORG_ID",
    "STATUTORY_VAT_RATES",
    "SMALL_SCALE_VAT_RATES",
    "STATUTORY_CIT_RATES",
    "MIN_ARCHIVE_RETENTION_YEARS",
    "cn_tax_authority",
    "TaxAttestationStandingDTO",
    "TaxClearingHouseProtocol",
    "TaxAttestationRegistryProtocol",
    "TaxLegalAdvisorTerminal",
    "TaxpayerTerminal",
    "TaxCreditReviewReceipt",
    "TaxArchiveAppraisalReceipt",
    "TaxCounterpartyAckReceipt",
    "TaxPolicy",
    "TaxpayerProfile",
    "CreditLimitLedger",
    "CreditAdjustmentOrder",
    "BlueInvoice",
    "RedInfoConfirmation",
    "RedInvoice",
    "FiscalCollectionLedger",
    "TaxRemittanceReceipt",
    "FiscalDisbursementOrder",
    "ElectronicTaxArchive",
    "TaxAuditCase",
    "TaxCreditReviewWorkItem",
    "TaxArchiveAppraisalWorkItem",
    "TaxAuditNoticeWorkItem",
    "TaxRegistryRole",
    "InvoiceCreditRole",
    "TaxFilingRole",
    "ArchiveAdminRole",
    "TaxAuditRole",
    "TaxLegalReviewRole",
    "TaxGovernanceService",
    "StdPublicFiscalService",
    "PublicTaxPortal",
]
