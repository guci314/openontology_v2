"""中国市场监督管理与工商登记领域模型（纯业务蓝图）。

严格遵循纯领域建模边界：零数据库驱动、零网络通信、零运行态依赖与外部同步字段。
依据《市场主体登记管理条例》《公司法》《行政处罚法》《企业信息公示暂行条例》
及 GB 32100-2015 统一社会信用代码标准构建全生命周期业务红线。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Annotated, Any, ClassVar, Literal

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
from openontology.protocols import (
    AttestationRegistryProtocol,
    AttestationStandingDTO,
)

DEFAULT_REGISTRY_AUTHORITY = "市市场监督管理局"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_DAILY_SURCHARGE_RATE = Decimal("0.03")

# =====================================================================
# 0. GB 32100-2015 18 位统一社会信用代码校验与赋码算法（纯领域内置）
# =====================================================================
USCC_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(USCC_ALPHABET)}
USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
USCC_VALID_DEPT_CODES = ("1", "5", "9", "Y")


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def compute_uscc_check_digit(prefix17: str) -> str:
    """计算国标 18 位统一社会信用代码第 18 位校验码。"""
    p = str(prefix17 or "").strip().upper()
    if len(p) != 17 or p[0] not in USCC_VALID_DEPT_CODES or any(ch not in _USCC_CHAR_TO_VAL for ch in p):
        raise InvariantError(
            "统一社会信用代码前十七位不符合国标格式（首位须为1、5、9或Y且不含非法字符）",
            code="INVALID_CN_USCC",
        )
    total = sum(_USCC_CHAR_TO_VAL[ch] * w for ch, w in zip(p, USCC_WEIGHTS))
    c18 = (31 - (total % 31)) % 31
    return USCC_ALPHABET[c18]


def validate_cn_uscc(uscc: str) -> bool:
    """校验 18 位统一社会信用代码是否符合国标编码与校验位规则。"""
    code = str(uscc or "").strip().upper()
    if len(code) != 18:
        return False
    if code[0] not in USCC_VALID_DEPT_CODES:
        return False
    if any(ch not in _USCC_CHAR_TO_VAL for ch in code):
        return False
    total = sum(_USCC_CHAR_TO_VAL[ch] * w for ch, w in zip(code[:17], USCC_WEIGHTS))
    c18 = (31 - (total % 31)) % 31
    return USCC_ALPHABET[c18] == code[17]


def require_valid_cn_uscc(uscc: str) -> str:
    """强校验 18 位统一社会信用代码，不合规则立即拦截。"""
    code = str(uscc or "").strip().upper()
    if not validate_cn_uscc(code):
        raise InvariantError(
            f"统一社会信用代码「{uscc}」不符合国标编码规则或校验码错误",
            code="INVALID_CN_USCC",
        )
    return code


def generate_cn_uscc(
    *,
    dept_code: str = "9",
    category_code: str = "1",
    region_code: str = "110105",
    org_seq: str = "000000001",
) -> str:
    """按登记管理部门、机构类别、行政区划与主体标识码生成合法 18 位统一社会信用代码。"""
    prefix17 = f"{dept_code}{category_code}{region_code}{org_seq}".strip().upper()
    return prefix17 + compute_uscc_check_digit(prefix17)


def _auto_allocate_uscc(tx: TxContext, region_code: str = "110105") -> str:
    reg = region_code.strip().upper()
    if len(reg) != 6 or any(ch not in _USCC_CHAR_TO_VAL for ch in reg):
        reg = "110105"
    used = {e.uscc for e in tx.query(EnterpriseSubject)}
    seq = len(used) + 1
    while True:
        org_code = f"MA{seq:07d}"
        candidate = generate_cn_uscc(dept_code="9", category_code="1", region_code=reg, org_seq=org_code)
        if candidate not in used:
            return candidate
        seq += 1


# =====================================================================
# 1. 本体声明与通用中文标签字典
# =====================================================================
cn_aic_samr = Ontology(
    "cn_aic_samr",
    description="中国市场监督管理与工商登记",
)

_APP_TYPE_LABELS: dict[str, str] = {
    "ESTABLISH": "设立登记",
    "CHANGE_LEGAL_REP": "法定代表人变更",
    "CHANGE_CAPITAL": "注册资本变更",
    "DEREGISTER": "注销登记",
}
_ABNORMAL_LABELS: dict[str, str] = {"NORMAL": "正常", "LISTED": "已列入经营异常名录"}
_BLACKLIST_LABELS: dict[str, str] = {
    "NORMAL": "正常",
    "LISTED": "严重违法失信黑名单",
    "REPAIRED": "已完成信用修复",
}
_CREDIT_GRADE_LABELS: dict[str, str] = {
    "A": "信用优秀",
    "B": "信用良好",
    "C": "信用预警",
    "D": "严重失信",
}
_LICENSE_LABELS: dict[str, str] = {
    "VALID": "有效存续",
    "OBJECTION_HOLD": "异议核查待核",
    "DEREGISTERED": "已注销失效",
    "REVOKED": "已吊销失效",
}
_WI_STATE_LABELS: dict[str, str] = {
    "OPEN": "待处理",
    "IN_PROGRESS": "处理中",
    "COMPLETED": "已完成",
    "REJECTED": "已驳回",
    "CANCELLED": "已取消",
}
_LEGAL_REVIEW_KIND_LABELS: dict[str, str] = {
    "PENALTY": "行政处罚法制审核",
    "BLACKLIST": "失信黑名单法制审核",
}


# =====================================================================
# 2. 结构化值对象（非税对账、股东出资、待办回执与纯中文业务操作回执）
# =====================================================================
class _SamrReceipt(Value):
    """市场监管业务操作结构化回执基类（支持属性访问与字典键值访问，确保卡片全中文化）。"""

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


class NonTaxVoucherResult(Value):
    """非税收入罚款实缴对账凭证查询结果。"""

    decision_no: str = field(description="行政处罚决定书编号")
    payment_code: str = field(description="非税收入缴款码")
    matched: bool = field(description="决定号与缴款码是否匹配已缴讫")
    paid_amount: Decimal = field(default=_ZERO, description="国库实缴金额·元")
    voucher_status: str = field(default="待对账", description="非税对账凭证状态")
    bank_channel: str = field(default="", description="代收银行渠道说明")


class NonTaxPaymentReceiptDTO(_SamrReceipt):
    """对外财政非税行政罚款电子缴款回执。"""

    voucher_id: str = field(description="非税对账凭证号")
    decision_no: str = field(description="行政处罚决定书编号")
    payment_code: str = field(description="非税收入缴款码")
    paid_amount: str = field(description="本次缴款金额·元")
    voucher_status: str = field(description="非税对账凭证状态")
    bank_channel: str = field(description="财政非税代收渠道")


class SamrAttestationStandingDTO(AttestationStandingDTO):
    """市场主体法定存续与商事信用准入核验回执（兼容标准跨组织核验协议）。"""

    subject_ref: str = field(description="核验统一社会信用代码或主体编号")
    standing: str = field(description="法定存续与信用核验结论")
    active: bool = field(description="商事信用准入是否正常（未注销/未吊销/非黑名单）")
    issuer_org: str = field(description="核验签发登记机关")
    details: dict[str, Any] = field(default_factory=dict, description="法定公开登记与信用详情")


class RegistrationEstSubmitReceipt(_SamrReceipt):
    """设立登记申请受理回执。"""

    app_id: str = field(description="登记申请编号")
    verify_item_id: str = field(description="实名核验工单号")
    status: str = field(description="登记申请状态")
    proposed_uscc: str = field(default="", description="拟赋码统一社会信用代码")


class RegistrationSubSubmitReceipt(_SamrReceipt):
    """变更或注销登记申请受理回执。"""

    app_id: str = field(description="登记申请编号")
    verify_item_id: str = field(description="实名核验工单号")
    status: str = field(description="登记申请状态")


class IdentityVerifyApplyReceipt(_SamrReceipt):
    """实名核验回执核销结果。"""

    app_id: str = field(description="登记申请编号")
    item_id: str = field(description="实名核验工单号")
    identity_verified: bool = field(description="法定代表人实名核验已通过")


class RegistrationAppOnlyReceipt(_SamrReceipt):
    """登记申请单状态流转回执。"""

    app_id: str = field(description="登记申请编号")
    status: str = field(description="登记申请状态")


class RegistrationApprovedReceipt(_SamrReceipt):
    """设立或变更登记核准发照回执。"""

    app_id: str = field(description="登记申请编号")
    subject_id: str = field(description="市场主体编号")
    uscc: str = field(description="统一社会信用代码")
    status: str = field(description="主体登记状态")
    archive_version: int = field(description="登记档案版本号")


class SubjectTerminationReceipt(_SamrReceipt):
    """市场主体注销或吊销终态登记回执。"""

    subject_id: str = field(description="市场主体编号")
    uscc: str = field(description="统一社会信用代码")
    status: str = field(description="主体登记状态")


class RegistrationObjectionReceipt(_SamrReceipt):
    """登记异议核查或撤销登记回执。"""

    app_id: str = field(description="登记申请编号")
    subject_id: str = field(description="市场主体编号")
    status: str = field(description="登记申请状态")


class AnnualReportFiledReceipt(_SamrReceipt):
    """企业年度报告公示回执。"""

    report_id: str = field(description="年报公示编号")
    report_year: str = field(description="报告年度")
    status: str = field(description="年报状态")


class AnnualReportRectifiedReceipt(_SamrReceipt):
    """企业年度报告更正公示回执。"""

    report_id: str = field(description="年报公示编号")
    status: str = field(description="年报状态")


class AbnormalListedReceipt(_SamrReceipt):
    """列入经营异常名录回执。"""

    record_id: str = field(description="异常名录记录号")
    abnormal_status: str = field(description="经营异常名录状态")


class AbnormalRemovedReceipt(_SamrReceipt):
    """移出经营异常名录回执。"""

    record_id: str = field(description="异常名录记录号")
    status: str = field(description="异常名录状态")
    abnormal_status: str = field(description="主体经营异常状态")


class PenaltyDraftReceipt(_SamrReceipt):
    """行政处罚立案拟定回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    review_item_id: str = field(description="法制审核工单号")
    status: str = field(description="行政处罚状态")


class PenaltyApprovedReceipt(_SamrReceipt):
    """行政处罚法制审核下达回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    status: str = field(description="行政处罚状态")
    outstanding_fine_amount: str = field(description="主体待清偿罚款额·元")


class PenaltyRevokedReceipt(_SamrReceipt):
    """行政处罚撤销案件回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    status: str = field(description="行政处罚状态")


class PenaltySurchargeReceipt(_SamrReceipt):
    """逾期加处罚款核算回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    late_surcharge: str = field(description="逾期加处罚款·元")
    total_payable: str = field(description="法定应缴罚款总额·元")
    capped_at_principal: bool = field(description="是否触发本金封顶红线")


class PenaltyWaiverReceipt(_SamrReceipt):
    """行政处罚减免批准回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    total_payable: str = field(description="减免后应缴罚款总额·元")
    status: str = field(description="行政处罚状态")


class PenaltyReconcilingReceipt(_SamrReceipt):
    """非税待对账挂起回执。"""

    penalty_id: str = field(description="行政处罚案件号")
    status: str = field(description="行政处罚状态")
    note: str = field(description="待对账挂起说明")


class FineSettleReceipt(_SamrReceipt):
    """非税罚款核销入账回执。"""

    entry_id: str = field(description="罚款台账流水号")
    penalty_id: str = field(description="行政处罚案件号")
    voucher_id: str = field(description="非税对账凭证号")
    applied_amount: str = field(description="本次冲销金额·元")
    settled_amount: str = field(description="累计已核销金额·元")
    outstanding_fine_amount: str = field(description="主体剩余待清偿罚款额·元")
    status: str = field(description="行政处罚状态")


class FineRefundReceipt(_SamrReceipt):
    """非税超缴差额退付回执。"""

    entry_id: str = field(description="罚款台账流水号")
    refund_amount: str = field(description="本次退付金额·元")
    overpaid_refund_amount: str = field(description="累计超缴退付金额·元")


class BlacklistProposeReceipt(_SamrReceipt):
    """提请列入严重违法失信名单回执。"""

    blacklist_id: str = field(description="失信名单编号")
    review_item_id: str = field(description="法制审核工单号")
    status: str = field(description="黑名单状态")


class BlacklistListedReceipt(_SamrReceipt):
    """法制审核列入黑名单回执。"""

    blacklist_id: str = field(description="失信名单编号")
    status: str = field(description="黑名单状态")
    blacklist_status: str = field(description="主体失信名单状态")


class BlacklistStatusReceipt(_SamrReceipt):
    """黑名单法制审核驳回回执。"""

    blacklist_id: str = field(description="失信名单编号")
    status: str = field(description="黑名单状态")


class CreditRepairSubmitReceipt(_SamrReceipt):
    """信用修复初审移交复核回执。"""

    blacklist_id: str = field(description="失信名单编号")
    repair_item_id: str = field(description="信用修复工单号")
    status: str = field(description="黑名单状态")


class CreditRepairApprovedReceipt(_SamrReceipt):
    """准予信用修复终审回执。"""

    blacklist_id: str = field(description="失信名单编号")
    status: str = field(description="黑名单状态")
    blacklist_status: str = field(description="主体失信名单状态")
    credit_grade: str = field(description="主体信用等级")


class ShareholderContributionInput(Value):
    """股东认缴出资明细入参。"""

    shareholder_name: str = field(description="股东姓名或单位名称")
    subscribed_capital: Decimal = field(description="认缴出资额·万元")


class IdentityVerifyReceipt(Value):
    """法定代表人实名核验回执。"""

    verified: bool = field(default=True, description="本人确认实名核验通过")
    verify_note: str = field(default="经本人核验确认登记申请信息属实", description="实名核验说明")


class LegalReviewReceipt(Value):
    """法制审核监督回执。"""

    approved: bool = field(default=True, description="法制审核是否批准通过")
    review_note: str = field(default="经法制审核事实清楚、程序合法，同意执行", description="法制审核意见")


class CreditRepairReviewReceipt(Value):
    """信用修复复核回执。"""

    approved: bool = field(default=True, description="信用修复复核是否准予移出")
    review_note: str = field(default="经独立复核罚款已结清且违法事实已纠正，准予信用修复", description="信用修复复核意见")


# =====================================================================
# 3. 外部确定性系统接口与外部协作者终端
# =====================================================================
class ElectronicLicenseApi(ServiceInterface):
    """电子营业执照与国家企业信用信息公示平台接口。"""

    @op(readonly=False, description="签发或变更电子营业执照状态")
    def issue_or_update_license(
        self,
        subject_id: Annotated[str, field(description="市场主体编号")],
        uscc: Annotated[str, field(description="统一社会信用代码")],
        enterprise_name: Annotated[str, field(description="企业名称")],
        legal_rep_name: Annotated[str, field(description="法定代表人姓名")],
        registered_capital: Annotated[Decimal, field(description="注册资本·万元")],
        license_action: Annotated[str, field(description="证照动作类别")],
        decision_no: Annotated[str, field(description="法定决定书编号")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="推送企业信用信息公示快照")
    def publish_credit_notice(
        self,
        subject_id: Annotated[str, field(description="市场主体编号")],
        uscc: Annotated[str, field(description="统一社会信用代码")],
        notice_type: Annotated[str, field(description="公示信息类别")],
        enterprise_name: Annotated[str, field(description="企业名称")],
        status_summary: Annotated[str, field(description="法定公开状态摘要")],
        amount: Annotated[Decimal, field(description="涉及金额")],
        decision_no: Annotated[str, field(description="关联决定书或年报编号")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...


class NonTaxPaymentApi(ServiceInterface):
    """非税收入罚款缴纳对账平台接口。"""

    @op(readonly=True, description="查询非税收入罚款实缴对账凭证")
    def query_payment_voucher(
        self,
        decision_no: Annotated[str, field(description="行政处罚决定书编号")],
        payment_code: Annotated[str, field(description="非税收入缴款码")],
    ) -> NonTaxVoucherResult: ...

    @op(readonly=False, description="登记财政非税实缴入库对账凭证")
    def register_payment_voucher(
        self,
        voucher_id: Annotated[str, field(description="非税对账凭证号")],
        decision_no: Annotated[str, field(description="行政处罚决定书编号")],
        payment_code: Annotated[str, field(description="非税收入缴款码")],
        paid_amount: Annotated[Decimal, field(description="国库实缴金额·元")],
        voucher_status: Annotated[str, field(description="非税对账凭证状态")],
        bank_channel: Annotated[str, field(description="财政非税代收渠道")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记非税罚款核销与超缴退付回执")
    def record_fine_reconciliation(
        self,
        penalty_id: Annotated[str, field(description="行政处罚案件号")],
        decision_no: Annotated[str, field(description="行政处罚决定书编号")],
        payment_code: Annotated[str, field(description="非税收入缴款码")],
        entry_kind: Annotated[str, field(description="核销或退付类别")],
        amount: Annotated[Decimal, field(description="核销或退付金额·元")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...


class LegalRepTerminal(AgentInterface):
    """法定代表人实名核验终端：接收本人定向核验待办并签报实名确认回执。"""

    @skill()
    def verify_realname_identity(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """法定代表人本人完成实名身份核验与登记确认。"""
        ...


class EnterpriseApplicantTerminal(AgentInterface):
    """企业经办人通知终端：零信任接收登记核准、补正、公示与处罚通知。"""

    @skill()
    def notify_registry_decision(self, subject_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向企业经办人发送登记决定、年报异常或信用修复结果通知。"""
        ...


cn_aic_samr.use(ElectronicLicenseApi)
cn_aic_samr.use(NonTaxPaymentApi)
cn_aic_samr.use(LegalRepTerminal, trust="organ")
cn_aic_samr.use(EnterpriseApplicantTerminal, trust="counterparty")


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 台账 / 协作待办）
# =====================================================================
@cn_aic_samr.entity(kind="master")
class EnterpriseSubject(Entity):
    """市场主体登记主档：承载统一社会信用代码、法定代表人、注册资本与信用存续终态。"""

    subject_id: str = field(primary_key=True, auto_generate=True, id_prefix="ENT-", description="主体编号")
    uscc: str = field(index=True, description="统一社会信用代码")
    enterprise_name: str = field(description="企业名称")
    legal_rep_name: str = field(description="法定代表人")
    registered_capital: Decimal = field(default=_ZERO, description="注册资本·万元")
    credit_grade: str = field(
        default="A",
        choices=("A", "B", "C", "D"),
        choice_labels=_CREDIT_GRADE_LABELS,
        description="信用等级",
    )
    outstanding_fine_amount: Decimal = field(default=_ZERO, description="待清偿罚款·元")
    license_status: str = field(
        default="VALID",
        choices=("VALID", "OBJECTION_HOLD", "DEREGISTERED", "REVOKED"),
        choice_labels=_LICENSE_LABELS,
        description="执照状态",
    )
    abnormal_status: str = field(
        default="NORMAL",
        choices=("NORMAL", "LISTED"),
        choice_labels=_ABNORMAL_LABELS,
        description="经营异常",
    )
    blacklist_status: str = field(
        default="NORMAL",
        choices=("NORMAL", "LISTED", "REPAIRED"),
        choice_labels=_BLACKLIST_LABELS,
        description="失信名单",
    )
    enterprise_type: str = field(default="有限责任公司", description="企业类型")
    registry_authority: str = field(default=DEFAULT_REGISTRY_AUTHORITY, description="登记机关")
    business_scope: str = field(default="一般经营项目", description="经营范围")
    objection_hold: bool = field(default=False, description="是否处于变更异议核查冻结")
    archive_version: int = field(default=1, description="登记档案版本号")
    established_at: datetime | None = field(default=None, nullable=True, description="核准设立时间")
    terminated_at: datetime | None = field(default=None, nullable=True, description="注销或吊销时间")
    legal_rep_id_no: str = field(default="", masked=True, description="法定代表人身份证号（强制脱敏）")
    legal_rep_phone: str = field(default="", masked=True, description="法定代表人联系电话（强制脱敏）")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "DEREGISTERED", "REVOKED"),
        choice_labels={"ACTIVE": "存续", "DEREGISTERED": "已注销", "REVOKED": "已吊销"},
        description="登记状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("DEREGISTERED", "REVOKED"),
        "DEREGISTERED": (),
        "REVOKED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "存续",
        "DEREGISTERED": "已注销",
        "REVOKED": "已吊销",
    }


@cn_aic_samr.entity(kind="document")
class RegistrationApplication(Entity):
    """市场主体登记申请单：承载设立、变更、减资、注销、补正、异议核查与撤销登记。"""

    app_id: str = field(primary_key=True, auto_generate=True, id_prefix="REG-", description="申请编号")
    app_type: str = field(
        default="ESTABLISH",
        choices=("ESTABLISH", "CHANGE_LEGAL_REP", "CHANGE_CAPITAL", "DEREGISTER"),
        choice_labels={
            "ESTABLISH": "设立登记",
            "CHANGE_LEGAL_REP": "法定代表人变更",
            "CHANGE_CAPITAL": "注册资本变更",
            "DEREGISTER": "注销登记",
        },
        description="业务类型",
    )
    enterprise_name: str = field(description="企业名称")
    proposed_uscc: str = field(default="", description="统一社会信用代码")
    legal_rep_name: str = field(description="法定代表人")
    registered_capital: Decimal = field(default=_ZERO, description="注册资本·万元")
    identity_verified: bool = field(default=False, description="实名核验")
    decision_no: str = field(default="", description="决定书编号")
    subject_id: Ref[EnterpriseSubject] | None = field(default=None, nullable=True, index=True, description="关联主体")
    enterprise_type: str = field(default="有限责任公司", description="企业类型")
    legal_rep_actor_id: str = field(default="", description="实名核验终端")
    shareholder_sum_capital: Decimal = field(default=_ZERO, description="全体股东认缴合计·万元")
    business_scope: str = field(default="一般经营项目", description="经营范围")
    is_capital_reduction: bool = field(default=False, description="是否涉及减少注册资本")
    creditor_notice_voucher: str = field(default="", description="十日通知债权人送达凭证号")
    creditor_announcement_voucher: str = field(default="", description="三十日公示公告凭证号")
    has_unpaid_matured_debt: bool = field(default=False, description="是否存在未清偿到期债务且未担保")
    intake_actor_id: str = field(default="", description="受理初审经办人")
    approver_actor_id: str = field(default="", description="核准发照经办人")
    previous_legal_rep_name: str = field(default="", description="变更前法定代表人姓名")
    previous_registered_capital: Decimal | None = field(default=None, nullable=True, description="变更前注册资本·万元")
    created_at: datetime | None = field(default=None, nullable=True, description="登记受理时间")
    decided_at: datetime | None = field(default=None, nullable=True, description="决定生效时间")
    legal_rep_id_no: str = field(default="", masked=True, description="法定代表人身份证号（强制脱敏）")
    legal_rep_phone: str = field(default="", masked=True, description="法定代表人联系电话（强制脱敏）")
    internal_review_opinion: str = field(default="", masked=True, description="内部受理与审批意见（强制脱敏）")
    status: str = field(
        default="SUBMITTED",
        choices=(
            "SUBMITTED",
            "SUPPLEMENT_REQUIRED",
            "REVIEWED",
            "APPROVED",
            "OBJECTION_CHECKING",
            "REVOKED_DECISION",
            "REJECTED",
        ),
        choice_labels={
            "SUBMITTED": "已受理待初审",
            "SUPPLEMENT_REQUIRED": "待补正材料",
            "REVIEWED": "初审通过待核准",
            "APPROVED": "已核准生效",
            "OBJECTION_CHECKING": "异议核查中",
            "REVOKED_DECISION": "已撤销登记决定",
            "REJECTED": "不予登记已驳回",
        },
        description="申请状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SUBMITTED": ("SUPPLEMENT_REQUIRED", "REVIEWED", "REJECTED"),
        "SUPPLEMENT_REQUIRED": ("REVIEWED", "REJECTED"),
        "REVIEWED": ("APPROVED", "REJECTED"),
        "APPROVED": ("OBJECTION_CHECKING",),
        "OBJECTION_CHECKING": ("APPROVED", "REVOKED_DECISION"),
        "REVOKED_DECISION": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SUBMITTED": "已受理待初审",
        "SUPPLEMENT_REQUIRED": "待补正材料",
        "REVIEWED": "初审通过待核准",
        "APPROVED": "已核准生效",
        "OBJECTION_CHECKING": "异议核查中",
        "REVOKED_DECISION": "已撤销登记决定",
        "REJECTED": "不予登记已驳回",
    }


@cn_aic_samr.entity(kind="document")
class ShareholderRecord(Entity):
    """股东认缴出资明细：守护全体股东认缴额合计严格等于企业注册资本。"""

    shareholder_record_id: str = field(primary_key=True, auto_generate=True, id_prefix="SHR-", description="股东出资记录编号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    shareholder_name: str = field(description="股东名称")
    subscribed_capital: Decimal = field(default=_ZERO, description="认缴出资额·万元")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "SUPERSEDED"),
        choice_labels={"ACTIVE": "现行有效", "SUPERSEDED": "历史已替代"},
        description="出资明细状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("SUPERSEDED",),
        "SUPERSEDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "现行有效",
        "SUPERSEDED": "历史已替代",
    }


@cn_aic_samr.entity(kind="ledger")
class RegistrationArchive(Entity):
    """不可变登记档案台账：只增不改、按版本号与时间单调递增记录法定登记决定。"""

    archive_id: str = field(primary_key=True, auto_generate=True, id_prefix="ARC-", description="登记档案编号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    uscc: str = field(index=True, description="统一社会信用代码")
    archive_version: int = field(default=1, description="登记档案版本号")
    event_type: str = field(
        choices=(
            "ESTABLISH",
            "CHANGE_LEGAL_REP",
            "CHANGE_CAPITAL",
            "OBJECTION_HOLD",
            "REVOKE_CHANGE",
            "DEREGISTER",
            "REVOKE_LICENSE",
        ),
        choice_labels={
            "ESTABLISH": "核准设立登记",
            "CHANGE_LEGAL_REP": "法定代表人变更",
            "CHANGE_CAPITAL": "注册资本变更",
            "OBJECTION_HOLD": "异议核查标注",
            "REVOKE_CHANGE": "撤销变更决定",
            "DEREGISTER": "核准注销登记",
            "REVOKE_LICENSE": "吊销营业执照",
        },
        description="档案事件类型",
    )
    decision_no: str = field(description="法定决定书编号")
    summary: str = field(description="法定公开档案摘要")
    operator_actor_id: str = field(default="", description="签发或核准经办人")
    recorded_at: datetime | None = field(default=None, nullable=True, description="归档记账时间")


@cn_aic_samr.entity(kind="document")
class AnnualReport(Entity):
    """企业年度报告公示记录：支撑按期报送、逾期补报与公示更正。"""

    report_id: str = field(primary_key=True, auto_generate=True, id_prefix="ANR-", description="年报公示编号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    enterprise_name: str = field(default="", description="企业名称")
    report_year: int = field(index=True, description="报告年度")
    is_overdue_remediation: bool = field(default=False, description="是否逾期补报")
    revenue_public_flag: bool = field(default=False, description="是否对外公示营业总收入")
    reported_at: datetime | None = field(default=None, nullable=True, description="年报公示时间")
    status: str = field(
        default="PUBLISHED",
        choices=("PUBLISHED", "RECTIFIED"),
        choice_labels={"PUBLISHED": "已公示", "RECTIFIED": "已更正公示"},
        description="年报状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PUBLISHED": ("RECTIFIED",),
        "RECTIFIED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PUBLISHED": "已公示",
        "RECTIFIED": "已更正公示",
    }


@cn_aic_samr.entity(kind="document")
class AbnormalDirectoryRecord(Entity):
    """经营异常名录列入与移出决定书：未移出前阻断主体注销登记。"""

    record_id: str = field(primary_key=True, auto_generate=True, id_prefix="ABN-", description="异常名录记录号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    enterprise_name: str = field(default="", description="企业名称")
    decision_no: str = field(description="法定决定书编号")
    reason_code: str = field(
        default="OVERDUE_ANNUAL_REPORT",
        choices=("OVERDUE_ANNUAL_REPORT", "UNREACHABLE_ADDRESS", "FALSE_DISCLOSURE"),
        choice_labels={
            "OVERDUE_ANNUAL_REPORT": "逾期未报送年度报告",
            "UNREACHABLE_ADDRESS": "通过登记住所无法联系",
            "FALSE_DISCLOSURE": "公示信息隐瞒真实情况弄虚作假",
        },
        description="列入异常法定事由",
    )
    reason_detail: str = field(description="列入异常事实说明")
    listed_at: datetime | None = field(default=None, nullable=True, description="列入生效时间")
    removed_decision_no: str = field(default="", description="移出异常名录决定书号")
    remediation_note: str = field(default="", description="补报整改核实说明")
    removed_at: datetime | None = field(default=None, nullable=True, description="移出异常时间")
    status: str = field(
        default="LISTED",
        choices=("LISTED", "REMOVED"),
        choice_labels={"LISTED": "已列入异常", "REMOVED": "已移出异常"},
        description="异常名录状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "LISTED": ("REMOVED",),
        "REMOVED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "LISTED": "已列入异常",
        "REMOVED": "已移出异常",
    }


@cn_aic_samr.entity(kind="document")
class BlacklistRecord(Entity):
    """严重违法失信名单记录：经法制审核列入，信用修复须异人复核且罚款已清偿。"""

    blacklist_id: str = field(primary_key=True, auto_generate=True, id_prefix="BLK-", description="失信名单编号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    enterprise_name: str = field(default="", description="企业名称")
    decision_no: str = field(description="法定决定书编号")
    reason: str = field(description="列入失信名单法定事实与依据")
    proposed_by_actor_id: str = field(default="", description="信用监管提请人")
    listed_by_actor_id: str = field(default="", description="列入法制复核人")
    repair_reviewer_actor_id: str = field(default="", description="信用修复复核人")
    violation_rectified: bool = field(default=False, description="违法事实已核实纠正")
    repair_decision_no: str = field(default="", description="准予信用修复决定书号")
    listed_at: datetime | None = field(default=None, nullable=True, description="列入生效时间")
    repaired_at: datetime | None = field(default=None, nullable=True, description="信用修复时间")
    internal_audit_remark: str = field(default="", masked=True, description="内部失信审查备注（强制脱敏）")
    status: str = field(
        default="PENDING_LEGAL_REVIEW",
        choices=("PENDING_LEGAL_REVIEW", "LISTED", "REPAIR_PENDING", "REPAIRED", "REJECTED"),
        choice_labels={
            "PENDING_LEGAL_REVIEW": "待法制审核列入",
            "LISTED": "已列入黑名单",
            "REPAIR_PENDING": "信用修复复核中",
            "REPAIRED": "已完成信用修复",
            "REJECTED": "法制审核不予列入",
        },
        description="黑名单状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_LEGAL_REVIEW": ("LISTED", "REJECTED"),
        "LISTED": ("REPAIR_PENDING",),
        "REPAIR_PENDING": ("REPAIRED", "LISTED"),
        "REPAIRED": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_LEGAL_REVIEW": "待法制审核列入",
        "LISTED": "已列入黑名单",
        "REPAIR_PENDING": "信用修复复核中",
        "REPAIRED": "已完成信用修复",
        "REJECTED": "法制审核不予列入",
    }


@cn_aic_samr.entity(kind="document")
class AdministrativePenalty(Entity):
    """行政处罚决定书：严守执法承办、法制审核与非税核销三权分离及加处罚款封顶红线。"""

    penalty_id: str = field(primary_key=True, auto_generate=True, id_prefix="PEN-", description="行政处罚案件号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    enterprise_name: str = field(default="", description="企业名称")
    decision_no: str = field(index=True, description="法定决定书编号")
    violation_fact: str = field(description="违法事实与处罚依据")
    fine_principal: Decimal = field(default=_ZERO, description="罚款本金·元")
    late_surcharge: Decimal = field(default=_ZERO, description="逾期加处罚款·元")
    total_payable: Decimal = field(default=_ZERO, description="法定应缴罚款总额·元")
    settled_amount: Decimal = field(default=_ZERO, description="累计已核销金额·元")
    overpaid_refund_amount: Decimal = field(default=_ZERO, description="累计超缴退付金额·元")
    recommends_revocation: bool = field(default=False, description="是否并处拟吊销营业执照")
    waiver_decision_no: str = field(default="", description="减免或延期分期批准文书号")
    handler_actor_id: str = field(default="", description="执法承办人")
    legal_reviewer_actor_id: str = field(default="", description="法制审核批准人")
    decided_at: datetime | None = field(default=None, nullable=True, description="决定生效时间")
    settled_at: datetime | None = field(default=None, nullable=True, description="罚款全额结清时间")
    case_clue_secret: str = field(default="", masked=True, description="案件线索与内部裁量意见（强制脱敏）")
    status: str = field(
        default="PENDING_LEGAL_REVIEW",
        choices=("PENDING_LEGAL_REVIEW", "ISSUED", "RECONCILING", "PARTIALLY_PAID", "SETTLED", "REVOKED_CASE"),
        choice_labels={
            "PENDING_LEGAL_REVIEW": "待法制审核",
            "ISSUED": "已下达待缴款",
            "RECONCILING": "待非税对账挂起",
            "PARTIALLY_PAID": "部分核销未结清",
            "SETTLED": "已全额核销结清",
            "REVOKED_CASE": "已撤销案件",
        },
        description="行政处罚状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_LEGAL_REVIEW": ("ISSUED", "REVOKED_CASE"),
        "ISSUED": ("RECONCILING", "PARTIALLY_PAID", "SETTLED", "REVOKED_CASE"),
        "RECONCILING": ("PARTIALLY_PAID", "SETTLED"),
        "PARTIALLY_PAID": ("RECONCILING", "SETTLED"),
        "SETTLED": (),
        "REVOKED_CASE": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_LEGAL_REVIEW": "待法制审核",
        "ISSUED": "已下达待缴款",
        "RECONCILING": "待非税对账挂起",
        "PARTIALLY_PAID": "部分核销未结清",
        "SETTLED": "已全额核销结清",
        "REVOKED_CASE": "已撤销案件",
    }


@cn_aic_samr.entity(kind="document")
class NonTaxPaymentVoucher(Entity):
    """非税收入缴款对账凭证：由财政非税电子缴款渠道生成的国库实缴凭据，作为罚款核销唯一法定依据。"""

    voucher_id: str = field(primary_key=True, auto_generate=True, id_prefix="VCH-", description="非税对账凭证号")
    penalty_id: Ref[AdministrativePenalty] = field(index=True, description="行政处罚案件号")
    decision_no: str = field(index=True, description="法定决定书编号")
    payment_code: str = field(index=True, description="非税收入缴款码")
    paid_amount: Decimal = field(default=_ZERO, description="国库实缴金额·元")
    bank_channel: str = field(default="财政非税国库直连渠道", description="财政非税代收渠道")
    payer_account: str = field(default="", description="缴款主体名称")
    voucher_note: str = field(default="", description="非税对账回执说明")
    paid_at: datetime | None = field(default=None, nullable=True, description="国库缴款时间")
    status: str = field(
        default="PAID_CONFIRMED",
        choices=("PENDING_CLEARING", "PAID_CONFIRMED", "RECONCILED"),
        choice_labels={
            "PENDING_CLEARING": "银行已扣划待国库确认",
            "PAID_CONFIRMED": "国库已缴讫待核销",
            "RECONCILED": "已核销入账",
        },
        description="非税凭证状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_CLEARING": ("PAID_CONFIRMED",),
        "PAID_CONFIRMED": ("RECONCILED",),
        "RECONCILED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_CLEARING": "银行已扣划待国库确认",
        "PAID_CONFIRMED": "国库已缴讫待核销",
        "RECONCILED": "已核销入账",
    }


@cn_aic_samr.entity(kind="ledger")
class FineSettlementLedger(Entity):
    """非税罚款收缴核销与退付台账：只增不改、缴款码唯一绑定处罚决定号且时间单调递增。"""

    entry_id: str = field(primary_key=True, auto_generate=True, id_prefix="FIN-", description="罚款台账流水号")
    penalty_id: Ref[AdministrativePenalty] = field(index=True, description="行政处罚案件号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    decision_no: str = field(index=True, description="法定决定书编号")
    payment_code: str = field(index=True, description="非税收入缴款码")
    entry_kind: str = field(
        default="SETTLE",
        choices=("SETTLE", "REFUND"),
        choice_labels={"SETTLE": "非税实缴核销", "REFUND": "超缴差额退付"},
        description="台账业务类别",
    )
    amount: Decimal = field(default=_ZERO, description="核销或退付金额·元")
    raw_paid_amount: Decimal = field(default=_ZERO, description="非税凭证实缴原额·元")
    settlement_actor_id: str = field(default="", description="非税核销经办人")
    recorded_at: datetime | None = field(default=None, nullable=True, description="归档记账时间")


# =====================================================================
# 5. 全局唯一协作待办子类（带 Samr 前缀避免多机构联邦多态标识冲突）
# =====================================================================
@cn_aic_samr.entity
class SamrIdentityVerifyWorkItem(WorkItem):
    """法定代表人实名核验待办：定向投递至法定代表人本人终端核实登记意愿。"""

    __result_model__ = IdentityVerifyReceipt
    __state_labels__: ClassVar[dict[str, str]] = _WI_STATE_LABELS

    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="SIV-", description="实名核验工单号")
    app_id: Ref[RegistrationApplication] = field(index=True, description="登记申请编号")
    enterprise_name: str = field(default="", description="企业名称")
    legal_rep_name: str = field(default="", description="法定代表人姓名")
    verified: bool = field(default=False, description="实名核验结论已通过")


@cn_aic_samr.entity
class SamrLegalReviewWorkItem(WorkItem):
    """法制审核监督待办：行政处罚与失信黑名单列入事项自动流转至法制审核监督岗。"""

    __result_model__ = LegalReviewReceipt
    __state_labels__: ClassVar[dict[str, str]] = _WI_STATE_LABELS

    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="SLR-", description="法制审核工单号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    review_kind: str = field(
        default="PENALTY",
        choices=("PENALTY", "BLACKLIST"),
        choice_labels=_LEGAL_REVIEW_KIND_LABELS,
        description="法制审核事项类别",
    )
    target_ref_id: str = field(default="", index=True, description="待审处罚或黑名单编号")
    enterprise_name: str = field(default="", description="企业名称")


@cn_aic_samr.entity
class SamrCreditRepairWorkItem(WorkItem):
    """信用修复复核待办：定向移交不同于列入复核人的法制审核监督人员独立复核。"""

    __result_model__ = CreditRepairReviewReceipt
    __state_labels__: ClassVar[dict[str, str]] = _WI_STATE_LABELS

    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="SCR-", description="信用修复工单号")
    blacklist_id: Ref[BlacklistRecord] = field(index=True, description="失信名单编号")
    subject_id: Ref[EnterpriseSubject] = field(index=True, description="市场主体编号")
    enterprise_name: str = field(default="", description="企业名称")


# =====================================================================
# 6. 领域共用辅助函数
# =====================================================================
_SHAREHOLDER_LINE_RE = re.compile(r"(.+?)（认缴\s*(\d+(?:\.\d+)?)\s*万元）(?:；|$)")


def _format_shareholders_summary(shareholders: list[ShareholderContributionInput]) -> str:
    return "；".join(
        f"{s.shareholder_name.strip()}（认缴 {_q2(s.subscribed_capital)} 万元）"
        for s in shareholders
    )


def _parse_shareholders_from_payload(raw: Any) -> list[tuple[str, Decimal]]:
    if isinstance(raw, list):
        out: list[tuple[str, Decimal]] = []
        for item in raw:
            if isinstance(item, dict):
                out.append((str(item["股东名称"]), _q2(item["认缴出资额（万元）"])))
        return out
    if isinstance(raw, str) and raw.strip():
        return [(m.group(1).strip(), _q2(m.group(2))) for m in _SHAREHOLDER_LINE_RE.finditer(raw.strip())]
    return []
def _monotonic_archive_now(tx: TxContext, subject_id: str) -> datetime:
    cur = _as_utc(tx.now)
    prev = [_as_utc(a.recorded_at) for a in tx.query(RegistrationArchive, subject_id=subject_id) if a.recorded_at is not None]
    return max([cur, *prev]) if prev else cur


def _monotonic_fine_ledger_now(tx: TxContext, penalty_id: str) -> datetime:
    cur = _as_utc(tx.now)
    prev = [_as_utc(e.recorded_at) for e in tx.query(FineSettlementLedger, penalty_id=penalty_id) if e.recorded_at is not None]
    return max([cur, *prev]) if prev else cur


def _recompute_subject_credit_and_fines(tx: TxContext, ent: EnterpriseSubject) -> None:
    unpaid = _ZERO
    for pen in tx.query(AdministrativePenalty, subject_id=ent.subject_id):
        if pen.status in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            unpaid = _q2(unpaid + _q2(pen.total_payable - pen.settled_amount))
    ent.outstanding_fine_amount = unpaid

    has_abnormal = any(
        r.status == "LISTED" for r in tx.query(AbnormalDirectoryRecord, subject_id=ent.subject_id)
    )
    ent.abnormal_status = "LISTED" if has_abnormal else "NORMAL"

    bl_rows = tx.query(BlacklistRecord, subject_id=ent.subject_id)
    if any(b.status in ("LISTED", "REPAIR_PENDING") for b in bl_rows):
        ent.blacklist_status = "LISTED"
    elif any(b.status == "REPAIRED" for b in bl_rows):
        ent.blacklist_status = "REPAIRED"
    else:
        ent.blacklist_status = "NORMAL"

    if ent.status == "REVOKED" or ent.blacklist_status == "LISTED":
        ent.credit_grade = "D"
    elif ent.abnormal_status == "LISTED" or ent.outstanding_fine_amount > _ZERO or ent.objection_hold:
        ent.credit_grade = "C"
    elif ent.blacklist_status == "REPAIRED":
        ent.credit_grade = "B"
    else:
        ent.credit_grade = "A"


def _append_archive(
    tx: TxContext,
    ent: EnterpriseSubject,
    *,
    event_type: str,
    decision_no: str,
    summary: str,
) -> RegistrationArchive:
    existing = tx.query(RegistrationArchive, subject_id=ent.subject_id)
    next_ver = (max((a.archive_version for a in existing), default=0)) + 1
    ent.archive_version = next_ver
    arc = RegistrationArchive(
        archive_id=tx.generate_id(RegistrationArchive),
        subject_id=ent.subject_id,
        uscc=ent.uscc,
        archive_version=next_ver,
        event_type=event_type,
        decision_no=decision_no,
        summary=summary,
        operator_actor_id=tx.actor.actor_id,
        recorded_at=_monotonic_archive_now(tx, ent.subject_id),
    )
    tx.add(arc)
    return arc


def _find_enterprise_by_ref(ctx: ReadContext, subject_ref: str) -> EnterpriseSubject | None:
    clean = str(subject_ref or "").strip()
    if not clean:
        return None
    direct = ctx.get(EnterpriseSubject, clean)
    if direct is not None:
        return direct
    matches = ctx.query(EnterpriseSubject, uscc=clean.upper())
    return matches[0] if matches else None


# =====================================================================
# 7. 全局业务红线（@invariant）
# =====================================================================
@cn_aic_samr.invariant
def inv_uscc_and_archive_integrity(ctx: ReadContext) -> None:
    """国标统一社会信用代码合法唯一守恒与登记档案时间单调非递减红线。"""
    seen_uscc: set[str] = set()
    for ent in ctx.query(EnterpriseSubject):
        if not validate_cn_uscc(ent.uscc):
            raise InvariantError(f"企业 {ent.subject_id} 的统一社会信用代码不符合国标规则", code="INVALID_CN_USCC")
        if ent.uscc in seen_uscc:
            raise InvariantError(f"统一社会信用代码 {ent.uscc} 重复赋码", code="DUPLICATE_CN_USCC")
        seen_uscc.add(ent.uscc)
        if ent.registered_capital <= _ZERO:
            raise InvariantError(f"企业 {ent.subject_id} 注册资本必须大于零", code="CAPITAL_NON_POSITIVE")
        if ent.outstanding_fine_amount < _ZERO:
            raise InvariantError(f"企业 {ent.subject_id} 待清偿罚款额不得为负", code="OUTSTANDING_FINE_NEGATIVE")
        if ent.archive_version < 1:
            raise InvariantError(f"企业 {ent.subject_id} 档案版本号必须为正整数", code="ARCHIVE_VERSION_INVALID")

    by_subj: dict[str, list[tuple[int, datetime, str]]] = {}
    for arc in ctx.query(RegistrationArchive):
        if not validate_cn_uscc(arc.uscc):
            raise InvariantError(f"登记档案 {arc.archive_id} 统一社会信用代码非法", code="INVALID_CN_USCC")
        if arc.archive_version < 1:
            raise InvariantError(f"登记档案 {arc.archive_id} 版本号必须大于零", code="ARCHIVE_VERSION_INVALID")
        if arc.recorded_at is not None:
            by_subj.setdefault(arc.subject_id, []).append((arc.archive_version, _as_utc(arc.recorded_at), arc.archive_id))
    for subj_id, rows in by_subj.items():
        rows.sort(key=lambda item: item[0])
        for idx in range(1, len(rows)):
            if rows[idx][1] < rows[idx - 1][1]:
                raise InvariantError(
                    f"主体 {subj_id} 登记档案 {rows[idx][2]} 归档时间早于前置档案 {rows[idx - 1][2]}",
                    code="ARCHIVE_TIMESTAMP_REGRESSION",
                )


@cn_aic_samr.invariant
def inv_registered_capital_conservation(ctx: ReadContext) -> None:
    """注册资本额度守恒：存续企业全体有效股东认缴出资合计必须精确等于登记注册资本。"""
    active_by_subj: dict[str, Decimal] = {}
    for sr in ctx.query(ShareholderRecord):
        if sr.subscribed_capital <= _ZERO:
            raise InvariantError(f"股东出资记录 {sr.shareholder_record_id} 认缴额必须大于零", code="SHAREHOLDER_CAPITAL_INVALID")
        if sr.status == "ACTIVE":
            active_by_subj[sr.subject_id] = _q2(active_by_subj.get(sr.subject_id, _ZERO) + _q2(sr.subscribed_capital))
    for ent in ctx.query(EnterpriseSubject):
        if ent.status == "ACTIVE" and ent.subject_id in active_by_subj:
            if active_by_subj[ent.subject_id] != _q2(ent.registered_capital):
                raise InvariantError(
                    f"企业 {ent.subject_id} 股东认缴出资合计（{active_by_subj[ent.subject_id]}）与注册资本（{ent.registered_capital}）不相等",
                    code="CAPITAL_CONSERVATION_MISMATCH",
                )


@cn_aic_samr.invariant
def inv_penalty_and_fine_conservation(ctx: ReadContext) -> None:
    """行政处罚加处罚款封顶、非税对账凭证唯一绑定与罚款核销台账守恒红线。"""
    code_to_decision: dict[str, str] = {}
    voucher_by_code: dict[str, NonTaxPaymentVoucher] = {}
    for vch in ctx.query(NonTaxPaymentVoucher):
        if _q2(vch.paid_amount) <= _ZERO:
            raise InvariantError(f"非税凭证 {vch.voucher_id} 金额必须大于零", code="NONTAX_VOUCHER_INVALID")
        prev_vdec = code_to_decision.get(vch.payment_code)
        if prev_vdec is not None and prev_vdec != vch.decision_no:
            raise InvariantError(
                f"非税缴款码「{vch.payment_code}」跨处罚决定书复用，违反一单对账红线",
                code="CROSS_CASE_PAYMENT_CODE",
            )
        code_to_decision[vch.payment_code] = vch.decision_no
        voucher_by_code[vch.payment_code] = vch

    settled_by_pen: dict[str, Decimal] = {}
    refund_by_pen: dict[str, Decimal] = {}
    max_refundable_by_pen: dict[str, Decimal] = {}
    times_by_pen: dict[str, list[datetime]] = {}

    for entry in ctx.query(FineSettlementLedger):
        amt = _q2(entry.amount)
        if amt <= _ZERO:
            raise InvariantError(f"罚款台账 {entry.entry_id} 金额必须大于零", code="FINE_LEDGER_AMOUNT_INVALID")
        if entry.entry_kind == "SETTLE":
            prev_dec = code_to_decision.get(entry.payment_code)
            if prev_dec is not None and prev_dec != entry.decision_no:
                raise InvariantError(
                    f"非税缴款码「{entry.payment_code}」跨处罚决定书复用，违反一单对账红线",
                    code="CROSS_CASE_PAYMENT_CODE",
                )
            vch = voucher_by_code.get(entry.payment_code)
            if (
                vch is None
                or vch.status != "RECONCILED"
                or vch.penalty_id != entry.penalty_id
                or vch.decision_no != entry.decision_no
                or _q2(vch.paid_amount) != _q2(entry.raw_paid_amount)
            ):
                raise InvariantError(
                    f"罚款台账 {entry.entry_id} 缺少匹配的国库已缴讫非税对账凭证，严禁无凭证核销",
                    code="NONTAX_VOUCHER_NOT_FOUND",
                )
            code_to_decision[entry.payment_code] = entry.decision_no
            settled_by_pen[entry.penalty_id] = _q2(settled_by_pen.get(entry.penalty_id, _ZERO) + amt)
            over = _q2(max(_ZERO, _q2(entry.raw_paid_amount) - amt))
            max_refundable_by_pen[entry.penalty_id] = _q2(max_refundable_by_pen.get(entry.penalty_id, _ZERO) + over)
        else:
            refund_by_pen[entry.penalty_id] = _q2(refund_by_pen.get(entry.penalty_id, _ZERO) + amt)
        if entry.recorded_at is not None:
            ts = _as_utc(entry.recorded_at)
            prev_list = times_by_pen.setdefault(entry.penalty_id, [])
            if prev_list and ts < prev_list[-1]:
                raise InvariantError(f"案件 {entry.penalty_id} 罚款台账记账时间发生倒退", code="LEDGER_TIMESTAMP_REGRESSION")
            prev_list.append(ts)

    unpaid_by_subj: dict[str, Decimal] = {}
    for pen in ctx.query(AdministrativePenalty):
        if pen.fine_principal <= _ZERO:
            raise InvariantError(f"处罚案件 {pen.penalty_id} 罚款本金必须大于零", code="FINE_PRINCIPAL_INVALID")
        if pen.late_surcharge < _ZERO or _q2(pen.late_surcharge) > _q2(pen.fine_principal):
            raise InvariantError(
                f"处罚案件 {pen.penalty_id} 逾期加处罚款超出法定本金封顶红线",
                code="SURCHARGE_EXCEEDS_PRINCIPAL",
            )
        if _q2(pen.fine_principal + pen.late_surcharge) != _q2(pen.total_payable):
            raise InvariantError(f"处罚案件 {pen.penalty_id} 本金加加处罚款与应缴总额不平", code="PENALTY_TOTAL_MISMATCH")
        led_settled = settled_by_pen.get(pen.penalty_id, _ZERO)
        if _q2(pen.settled_amount) != led_settled or led_settled > _q2(pen.total_payable):
            raise InvariantError(f"处罚案件 {pen.penalty_id} 已核销金额与台账不平或超额核销", code="FINE_SETTLEMENT_OVERFLOW")
        led_refund = refund_by_pen.get(pen.penalty_id, _ZERO)
        if _q2(pen.overpaid_refund_amount) != led_refund or led_refund > max_refundable_by_pen.get(pen.penalty_id, _ZERO):
            raise InvariantError(f"处罚案件 {pen.penalty_id} 超缴退付金额超过差额上限", code="FINE_REFUND_OVERFLOW")
        if pen.status == "SETTLED" and _q2(pen.settled_amount) != _q2(pen.total_payable):
            raise InvariantError(f"处罚案件 {pen.penalty_id} 尚未全额缴清不得置为已结清", code="PARTIAL_FINE_CANNOT_SETTLE")
        if pen.status in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            rem = _q2(pen.total_payable - pen.settled_amount)
            unpaid_by_subj[pen.subject_id] = _q2(unpaid_by_subj.get(pen.subject_id, _ZERO) + rem)

    for ent in ctx.query(EnterpriseSubject):
        expected_unpaid = unpaid_by_subj.get(ent.subject_id, _ZERO)
        if _q2(ent.outstanding_fine_amount) != expected_unpaid:
            raise InvariantError(
                f"企业 {ent.subject_id} 待清偿罚款额（{ent.outstanding_fine_amount}）与在途处罚未结余额（{expected_unpaid}）不一致",
                code="OUTSTANDING_FINE_MISMATCH",
            )


@cn_aic_samr.invariant
def inv_deregistration_and_credit_sod_gates(ctx: ReadContext) -> None:
    """注销三路结清硬门禁、信用修复异人复核与受理核准分离红线。"""
    for ent in ctx.query(EnterpriseSubject):
        if ent.status == "DEREGISTERED":
            if (
                ent.outstanding_fine_amount > _ZERO
                or ent.abnormal_status == "LISTED"
                or ent.blacklist_status == "LISTED"
                or ent.objection_hold
            ):
                raise InvariantError(
                    f"企业 {ent.subject_id} 存在未结罚款、异常名录、黑名单或异议核查，严禁处于已注销状态",
                    code="DEREGISTRATION_UNSETTLED_BLOCKED",
                )
            if ent.credit_grade in ("C", "D"):
                raise InvariantError(
                    f"企业 {ent.subject_id} 已结清义务并依法核准注销，严禁评定为严重失信或信用预警",
                    code="DEREGISTERED_CREDIT_GRADE_INVALID",
                )
        elif ent.status == "REVOKED" and ent.credit_grade != "D":
            raise InvariantError(
                f"企业 {ent.subject_id} 营业执照已依法吊销，信用等级必须保持为严重失信",
                code="REVOKED_CREDIT_GRADE_INVALID",
            )
    for app in ctx.query(RegistrationApplication):
        if (
            app.status == "APPROVED"
            and app.intake_actor_id
            and app.approver_actor_id
            and not app.approver_actor_id.startswith("admin:")
            and app.intake_actor_id == app.approver_actor_id
        ):
            raise InvariantError(f"登记申请 {app.app_id} 违反受理初审与核准发照互斥红线", code="REGISTRATION_SOD_VIOLATION")
    for blk in ctx.query(BlacklistRecord):
        if blk.status == "REPAIRED":
            ent = ctx.get(EnterpriseSubject, blk.subject_id)
            if ent is not None and ent.outstanding_fine_amount > _ZERO:
                raise InvariantError(f"黑名单记录 {blk.blacklist_id} 尚有未清偿罚款不得完成信用修复", code="UNPAID_FINE_BLOCKS_REPAIR")
            if (
                blk.listed_by_actor_id
                and blk.repair_reviewer_actor_id
                and not blk.repair_reviewer_actor_id.startswith("admin:")
                and blk.listed_by_actor_id == blk.repair_reviewer_actor_id
            ):
                raise InvariantError(f"黑名单记录 {blk.blacklist_id} 违反列入复核人与信用修复复核人互斥红线", code="CREDIT_REPAIR_SAME_REVIEWER")
        elif blk.status in ("LISTED", "REPAIR_PENDING"):
            ent = ctx.get(EnterpriseSubject, blk.subject_id)
            if ent is not None and ent.blacklist_status != "LISTED":
                raise InvariantError(f"企业 {ent.subject_id} 存在生效黑名单记录但主档失信状态不一致", code="BLACKLIST_STATUS_DESYNC")
    for abn in ctx.query(AbnormalDirectoryRecord, status="LISTED"):
        ent = ctx.get(EnterpriseSubject, abn.subject_id)
        if ent is not None and ent.abnormal_status != "LISTED":
            raise InvariantError(f"企业 {ent.subject_id} 存在生效异常名录记录但主档异常状态不一致", code="ABNORMAL_STATUS_DESYNC")


# =====================================================================
# 8. 内部治理岗位（六岗职责严格分离 + 完整中文操作指引）
# =====================================================================
@cn_aic_samr.role
class RegistrationIntakeRole(Role):
    """登记受理初审岗：受理设立、变更、减资与注销申请，派发实名核验待办并完成初审。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.submit_establishment_application",
        "SamrRegistryService.submit_change_application",
        "SamrRegistryService.submit_deregistration_application",
        "SamrRegistryService.apply_identity_verify_receipt",
        "SamrRegistryService.request_supplement",
        "SamrRegistryService.complete_intake_review",
        "SamrRegistryService.reject_registration_application",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "RegistrationApprovalRole",
        "LegalRepTerminal",
        "EnterpriseApplicantTerminal",
    )

    @sop(trigger="登记受理初审岗位操作指引")
    def guide(self) -> str:
        """1）受理设立、法定代表人变更、增资减资及注销登记申请，强校验国标统一社会信用代码与股东认缴守恒；2）定向派发法定代表人本人实名核验待办并核销实名回执，严禁人工篡改实名核验结论；3）材料不全出具补正通知，审验齐全后移交核准发照岗独立核准，严禁自审自批。"""
        return "依法受理登记申请、核验实名回执并移交核准发照岗独立审批。"


@cn_aic_samr.role
class RegistrationApprovalRole(Role):
    """核准发照岗：独立复核设立、变更与注销登记，核发电子营业执照并执行吊销终态登记。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.approve_registration",
        "SamrRegistryService.approve_deregistration",
        "SamrRegistryService.reject_registration_application",
        "SamrRegistryService.revoke_business_license",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "LegalSupervisionRole",
        "ElectronicLicenseApi",
        "EnterpriseApplicantTerminal",
    )

    @sop(trigger="核准发照与终态登记操作指引")
    def guide(self) -> str:
        """1）复核与本人不同的受理初审岗提交的设立与变更申请，确认实名核验已通过后核发唯一国标统一社会信用代码与电子营业执照；2）核准注销前必须确认无未结行政罚款、已移出经营异常名录、无严重违法失信黑名单及无异议核查；3）依据生效吊销处罚决定执行营业执照吊销登记，吊销与注销均为不可逆终态。"""
        return "严守受理核准分离、注销三路结清硬门禁与吊销不可逆红线。"


@cn_aic_samr.role
class CreditSupervisionRole(Role):
    """信用监管与年报公示岗：管理企业年报公示与补报、经营异常名录列入移出及失信信用修复初审。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.file_annual_report",
        "SamrRegistryService.rectify_annual_report",
        "SamrRegistryService.list_abnormal_directory",
        "SamrRegistryService.remove_abnormal_directory",
        "SamrRegistryService.propose_blacklist",
        "SamrRegistryService.submit_credit_repair",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "LegalSupervisionRole",
        "ElectronicLicenseApi",
        "EnterpriseApplicantTerminal",
    )

    @sop(trigger="信用监管与年报公示操作指引")
    def guide(self) -> str:
        """1）受理并公示企业年度报告及逾期补报；2）对逾期未报、住所失联或弄虚作假主体列入经营异常名录，补报整改核实且无未结罚款阻碍后依法移出；3）对达到严重违法情形主体提请法制审核监督岗列入严重违法失信黑名单；4）核实罚款清偿且违法事实纠正后方可提交信用修复复核。"""
        return "规范开展年报公示、异常名录动态管理与黑名单修复初审。"


@cn_aic_samr.role
class EnforcementOfficerRole(Role):
    """行政执法与处罚岗：立案调查市场违法行为、拟定行政处罚决定及核算逾期加处罚款。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.draft_administrative_penalty",
        "SamrRegistryService.assess_late_fine_surcharge",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("LegalSupervisionRole", "FineSettlementRole")

    @sop(trigger="行政执法立案与处罚操作指引")
    def guide(self) -> str:
        """1）对违法市场主体立案并拟定行政处罚决定书，自动流转法制审核监督岗复核后方可正式生效下达；2）逾期未缴罚款按每日百分之三核算加处罚款并自动封顶不超过罚款本金；3）严守罚缴分离红线，本岗位严禁手工核销罚款或自审自批处罚决定。"""
        return "依法立案调查并拟定行政处罚，严守法制前置审核与罚缴分离。"


@cn_aic_samr.role
class FineSettlementRole(Role):
    """非税罚款核销岗：依据非税收入对账凭证一一核销行政罚款、处理对账挂起与超缴差额退付。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.mark_fine_reconciliation_pending",
        "SamrRegistryService.settle_penalty_fine",
        "SamrRegistryService.refund_overpaid_fine",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("NonTaxPaymentApi", "LegalSupervisionRole")

    @sop(trigger="非税罚款收缴核销操作指引")
    def guide(self) -> str:
        """1）当事人经对外公开服务台财政非税电子缴款渠道缴款后生成国库实缴对账凭证与唯一缴款码；2）本岗位须先查验非税收入实缴对账凭证，严守处罚决定号与缴款码一一对应；3）查无凭证或尚处银行扣划在途未达国库已缴讫时，严禁核销，须先在处罚详情页置为「待非税对账挂起」，待国库清算完成后经「对外公开服务台 -> 财政非税行政罚款电子缴款」凭原决定书编号、同一缴款码及相同金额选择「财政非税国库直连渠道」确认入库为「国库已缴讫待核销」再返回核销；4）核实国库已缴讫后必须由经办人手动勾选确认并按凭证实缴金额核销（支持部分核销留余、全额结清释放，已结清存在超缴差额时可在本岗工作台办理「退还非税超缴差额」）。"""
        return "以国库已缴讫非税对账凭证为唯一核销依据，严守罚缴分离、手动确认与金额守恒。"


@cn_aic_samr.role
class LegalSupervisionRole(Role):
    """二道防线法制审核监督岗：独立复核行政处罚、黑名单列入、异人信用修复、变更异议冻结与撤销登记。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "SamrRegistryService.raise_registration_objection",
        "SamrRegistryService.clear_registration_objection",
        "SamrRegistryService.revoke_registration_decision",
        "SamrRegistryService.approve_administrative_penalty",
        "SamrRegistryService.revoke_administrative_penalty",
        "SamrRegistryService.waive_or_reduce_penalty",
        "SamrRegistryService.approve_blacklist_listing",
        "SamrRegistryService.reject_blacklist_listing",
        "SamrRegistryService.approve_credit_repair",
        "SamrRegistryService.reject_credit_repair",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "RegistrationApprovalRole",
        "CreditSupervisionRole",
        "FineSettlementRole",
    )

    @sop(trigger="二道防线法制审核监督操作指引")
    def guide(self) -> str:
        """与一线受理、发照、执法、核销严格分离：1）复核行政处罚拟定书、减免批准文书与黑名单列入决定；2）信用修复终审必须由不同于原黑名单列入复核人的另一名法制人员办理；3）收到登记异议时第一时间冻结变更与注销，核查属实后由非原核准人撤销登记并保留不可变档案。"""
        return "独立履行法制审核、黑名单异人修复复核与登记异议撤销监督职责。"


# =====================================================================
# 9. 核心业务服务（登记 / 年报异常 / 执法处罚 / 罚款核销 / 黑名单修复）
# =====================================================================
@cn_aic_samr.service
class SamrRegistryService(Service):
    """市场监督管理登记、信用监管、行政处罚与法制监督受控业务服务。"""

    # ---------- 登记受理初审域 ----------
    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def submit_establishment_application(
        self,
        tx: TxContext,
        *,
        company_name: Annotated[str, field(description="拟设立企业名称")],
        legal_representative: Annotated[str, field(description="法定代表人姓名")],
        legal_rep_id_no: Annotated[str, field(description="法定代表人身份证号")],
        legal_rep_phone: Annotated[str, field(description="法定代表人联系电话")],
        legal_rep_actor_id: Annotated[str, field(description="法定代表人实名终端")],
        registered_capital: Annotated[Decimal, field(description="申请注册资本·万元")],
        shareholders: Annotated[list[ShareholderContributionInput], field(description="全体股东认缴出资明细")],
        enterprise_type: Annotated[str, field(default="有限责任公司", description="企业类型")] = "有限责任公司",
        business_scope: Annotated[str, field(default="一般经营项目", description="经营范围")] = "一般经营项目",
        proposed_uscc: Annotated[str, field(default="", description="指定统一社会信用代码（留空自动按国标赋码）")] = "",
        internal_review_opinion: Annotated[str, field(default="", description="内部初审备注意见")] = "",
    ) -> RegistrationEstSubmitReceipt:
        """受理设立登记申请：强校验国标统一社会信用代码、股东认缴守恒并派发实名核验待办。"""
        name = company_name.strip()
        rep = legal_representative.strip()
        actor_ref = legal_rep_actor_id.strip()
        if not name or not rep:
            raise InvariantError("企业名称与法定代表人姓名均为必填项", code="ESTABLISH_INPUT_REQUIRED")
        if not legal_rep_id_no.strip():
            raise InvariantError("法定代表人身份证号为法定登记必录项", code="LEGAL_REP_ID_REQUIRED")
        if not actor_ref.startswith("organ:legal_rep_"):
            raise InvariantError("必须绑定外部法定代表人实名终端账号，严禁内部人员冒充实名核验", code="LEGAL_REP_ACTOR_INVALID")
        cap = _q2(registered_capital)
        if cap <= _ZERO:
            raise InvariantError("申请注册资本必须大于零", code="CAPITAL_NON_POSITIVE")
        if not shareholders:
            raise InvariantError("设立登记必须提交至少一名股东的认缴出资明细", code="SHAREHOLDERS_REQUIRED")
        sh_sum = _q2(sum((_q2(s.subscribed_capital) for s in shareholders), _ZERO))
        if any(_q2(s.subscribed_capital) <= _ZERO or not s.shareholder_name.strip() for s in shareholders):
            raise InvariantError("每位股东名称不能为空且认缴出资额必须大于零", code="SHAREHOLDER_CAPITAL_INVALID")
        if sh_sum != cap:
            raise InvariantError(
                f"全体股东认缴出资合计（{sh_sum}万元）与申请注册资本（{cap}万元）不一致",
                code="CAPITAL_CONSERVATION_MISMATCH",
            )
        clean_uscc = require_valid_cn_uscc(proposed_uscc) if proposed_uscc.strip() else ""
        if clean_uscc and tx.query(EnterpriseSubject, uscc=clean_uscc):
            raise InvariantError(f"统一社会信用代码「{clean_uscc}」已被占用", code="DUPLICATE_CN_USCC")

        app = RegistrationApplication(
            app_id=tx.generate_id(RegistrationApplication),
            app_type="ESTABLISH",
            proposed_uscc=clean_uscc,
            enterprise_name=name,
            enterprise_type=enterprise_type.strip() or "有限责任公司",
            legal_rep_name=rep,
            legal_rep_actor_id=actor_ref,
            legal_rep_id_no=legal_rep_id_no.strip(),
            legal_rep_phone=legal_rep_phone.strip(),
            registered_capital=cap,
            shareholder_sum_capital=sh_sum,
            business_scope=business_scope.strip() or "一般经营项目",
            intake_actor_id=tx.actor.actor_id,
            internal_review_opinion=internal_review_opinion.strip(),
            previous_registered_capital=None,
            created_at=_as_utc(tx.now),
        )
        tx.add(app)

        wi = SamrIdentityVerifyWorkItem(
            item_id=tx.generate_id(SamrIdentityVerifyWorkItem),
            app_id=app.app_id,
            enterprise_name=name,
            legal_rep_name=rep,
            from_role=tx.actor.role,
            to_target="LegalRepTerminal",
            reply_role="RegistrationIntakeRole",
            assignee_actor_id=actor_ref,
            operation="法定代表人实名身份核验",
            summary=f"【实名核验】企业「{name}」设立登记法定代表人实名确认",
            payload={
                "登记申请编号": app.app_id,
                "企业名称": name,
                "法定代表人姓名": rep,
                "申请注册资本·万元": str(cap),
                "股东出资明细": _format_shareholders_summary(shareholders),
            },
        )
        tx.add(wi)
        return RegistrationEstSubmitReceipt(
            app_id=app.app_id,
            verify_item_id=wi.item_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
            proposed_uscc=clean_uscc,
        )

    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def submit_change_application(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="存续市场主体")],
        change_type: Annotated[
            Literal["法定代表人变更", "注册资本变更"],
            field(description="变更登记业务类型"),
        ],
        new_legal_representative: Annotated[str, field(default="", description="变更后法定代表人姓名")] = "",
        new_legal_rep_id_no: Annotated[str, field(default="", description="变更后法定代表人身份证号")] = "",
        new_legal_rep_phone: Annotated[str, field(default="", description="变更后法定代表人联系电话")] = "",
        legal_rep_actor_id: Annotated[str, field(default="", description="法定代表人实名终端")] = "",
        new_registered_capital: Annotated[Decimal | None, field(default=None, description="变更后注册资本·万元")] = None,
        shareholders: Annotated[list[ShareholderContributionInput] | None, field(default=None, description="变更后全体股东认缴明细")] = None,
        creditor_notice_voucher: Annotated[str, field(default="", description="减资十日通知债权人送达凭证号")] = "",
        creditor_announcement_voucher: Annotated[str, field(default="", description="减资三十日公示公告凭证号")] = "",
        has_unpaid_matured_debt: Annotated[bool, field(default=False, description="是否存在未清偿到期债务且未担保")] = False,
        internal_review_opinion: Annotated[str, field(default="", description="内部初审备注意见")] = "",
    ) -> RegistrationSubSubmitReceipt:
        """受理变更登记申请：阻断已吊销注销与异议冻结主体，严验减资债务保护与出资守恒。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status == "REVOKED":
            raise InvariantError("营业执照已吊销属不可逆终态，严禁受理变更或复活申请", code="REVOKED_TERMINAL_IRREVERSIBLE")
        if ent.status == "DEREGISTERED":
            raise InvariantError("市场主体已注销终态不可逆，严禁受理变更申请", code="DEREGISTERED_TERMINAL_IRREVERSIBLE")
        if ent.objection_hold:
            raise InvariantError("主体处于变更异议核查冻结中，调查未决期间严禁办理新变更登记", code="OBJECTION_BLOCKS_CHANGE")
        raw_ct = change_type.strip()
        if raw_ct in ("法定代表人变更", "CHANGE_LEGAL_REP"):
            ctype = "CHANGE_LEGAL_REP"
        elif raw_ct in ("注册资本变更", "CHANGE_CAPITAL"):
            ctype = "CHANGE_CAPITAL"
        else:
            raise InvariantError("变更类型仅支持法定代表人变更或注册资本变更", code="CHANGE_TYPE_INVALID")

        target_rep = new_legal_representative.strip() or ent.legal_rep_name
        target_cap = _q2(new_registered_capital) if new_registered_capital is not None else _q2(ent.registered_capital)
        sh_sum = target_cap
        is_reduction = False
        sh_summary = ""

        if ctype == "CHANGE_LEGAL_REP":
            if not new_legal_representative.strip() or not new_legal_rep_id_no.strip():
                raise InvariantError("变更法定代表人必须提供新任法定代表人姓名与身份证号", code="LEGAL_REP_INPUT_REQUIRED")
            if not legal_rep_actor_id.strip().startswith("organ:legal_rep_"):
                raise InvariantError("变更法定代表人必须绑定新任法定代表人实名终端账号", code="LEGAL_REP_ACTOR_INVALID")
        else:
            if new_registered_capital is None or target_cap <= _ZERO:
                raise InvariantError("注册资本变更必须填写大于零的目标注册资本", code="CAPITAL_NON_POSITIVE")
            if not shareholders:
                raise InvariantError("注册资本变更必须提交变更后全体股东认缴出资明细", code="SHAREHOLDERS_REQUIRED")
            if any(_q2(s.subscribed_capital) <= _ZERO or not s.shareholder_name.strip() for s in shareholders):
                raise InvariantError("股东名称不能为空且认缴出资额必须大于零", code="SHAREHOLDER_CAPITAL_INVALID")
            sh_sum = _q2(sum((_q2(s.subscribed_capital) for s in shareholders), _ZERO))
            if sh_sum != target_cap:
                raise InvariantError(
                    f"变更后全体股东认缴合计（{sh_sum}万元）与目标注册资本（{target_cap}万元）不一致",
                    code="CAPITAL_CONSERVATION_MISMATCH",
                )
            sh_summary = _format_shareholders_summary(shareholders)
            is_reduction = target_cap < _q2(ent.registered_capital)
            if is_reduction:
                if not creditor_notice_voucher.strip() or not creditor_announcement_voucher.strip():
                    raise InvariantError(
                        "减少注册资本必须齐备十日通知债权人送达凭证与三十日公示公告凭证",
                        code="CAPITAL_REDUCTION_CREDITOR_VOUCHER_MISSING",
                    )
                if has_unpaid_matured_debt:
                    raise InvariantError("存在已到期未清偿债务且未提供担保，禁止减资规避债务", code="UNPAID_DEBT_BLOCKS_REDUCTION")
                if ent.outstanding_fine_amount > _ZERO:
                    raise InvariantError("存在未结清行政处罚罚款，禁止减资规避处罚责任", code="UNPAID_FINE_BLOCKS_REDUCTION")

        actor_ref = legal_rep_actor_id.strip() or "organ:legal_rep_chen"
        if not actor_ref.startswith("organ:legal_rep_"):
            raise InvariantError("实名核验账号必须为外部法定代表人实名终端账号", code="LEGAL_REP_ACTOR_INVALID")

        app = RegistrationApplication(
            app_id=tx.generate_id(RegistrationApplication),
            app_type=ctype,
            subject_id=ent.subject_id,
            proposed_uscc=ent.uscc,
            enterprise_name=ent.enterprise_name,
            enterprise_type=ent.enterprise_type,
            legal_rep_name=target_rep,
            legal_rep_actor_id=actor_ref,
            legal_rep_id_no=new_legal_rep_id_no.strip() or ent.legal_rep_id_no,
            legal_rep_phone=new_legal_rep_phone.strip() or ent.legal_rep_phone,
            registered_capital=target_cap,
            shareholder_sum_capital=sh_sum,
            business_scope=ent.business_scope,
            is_capital_reduction=is_reduction,
            creditor_notice_voucher=creditor_notice_voucher.strip(),
            creditor_announcement_voucher=creditor_announcement_voucher.strip(),
            has_unpaid_matured_debt=has_unpaid_matured_debt,
            intake_actor_id=tx.actor.actor_id,
            internal_review_opinion=internal_review_opinion.strip(),
            previous_legal_rep_name=ent.legal_rep_name if ctype == "CHANGE_LEGAL_REP" else "",
            previous_registered_capital=ent.registered_capital if ctype == "CHANGE_CAPITAL" else None,
            created_at=_as_utc(tx.now),
        )
        tx.add(app)

        wi_payload: dict[str, Any] = {
            "登记申请编号": app.app_id,
            "市场主体编号": ent.subject_id,
            "企业名称": ent.enterprise_name,
            "变更类型": _APP_TYPE_LABELS[ctype],
            "法定代表人姓名": target_rep,
            "目标注册资本·万元": str(target_cap),
        }
        if sh_summary:
            wi_payload["股东出资明细"] = sh_summary

        wi = SamrIdentityVerifyWorkItem(
            item_id=tx.generate_id(SamrIdentityVerifyWorkItem),
            app_id=app.app_id,
            enterprise_name=ent.enterprise_name,
            legal_rep_name=target_rep,
            from_role=tx.actor.role,
            to_target="LegalRepTerminal",
            reply_role="RegistrationIntakeRole",
            assignee_actor_id=actor_ref,
            operation="法定代表人实名身份核验",
            summary=f"【实名核验】企业「{ent.enterprise_name}」变更登记法定代表人实名确认",
            payload=wi_payload,
        )
        tx.add(wi)
        return RegistrationSubSubmitReceipt(
            app_id=app.app_id,
            verify_item_id=wi.item_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def submit_deregistration_application(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="拟注销的存续市场主体")],
        legal_rep_actor_id: Annotated[str, field(description="法定代表人实名终端")],
        internal_review_opinion: Annotated[str, field(default="", description="注销初审内部备注")] = "",
    ) -> RegistrationSubSubmitReceipt:
        """受理注销登记申请：前置拦截未结罚款、经营异常、黑名单与异议核查。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("仅存续状态主体可申请注销登记，已吊销或已注销主体不得重复办理", code="DEREGISTER_STAGE_INVALID")
        self._assert_deregistration_clearance(tx, ent)
        actor_ref = legal_rep_actor_id.strip()
        if not actor_ref.startswith("organ:legal_rep_"):
            raise InvariantError("必须绑定法定代表人实名终端账号进行注销实名确认", code="LEGAL_REP_ACTOR_INVALID")

        app = RegistrationApplication(
            app_id=tx.generate_id(RegistrationApplication),
            app_type="DEREGISTER",
            subject_id=ent.subject_id,
            proposed_uscc=ent.uscc,
            enterprise_name=ent.enterprise_name,
            enterprise_type=ent.enterprise_type,
            legal_rep_name=ent.legal_rep_name,
            legal_rep_actor_id=actor_ref,
            registered_capital=ent.registered_capital,
            shareholder_sum_capital=ent.registered_capital,
            business_scope=ent.business_scope,
            intake_actor_id=tx.actor.actor_id,
            internal_review_opinion=internal_review_opinion.strip(),
            previous_registered_capital=None,
            created_at=_as_utc(tx.now),
        )
        tx.add(app)
        wi = SamrIdentityVerifyWorkItem(
            item_id=tx.generate_id(SamrIdentityVerifyWorkItem),
            app_id=app.app_id,
            enterprise_name=ent.enterprise_name,
            legal_rep_name=ent.legal_rep_name,
            from_role=tx.actor.role,
            to_target="LegalRepTerminal",
            reply_role="RegistrationIntakeRole",
            assignee_actor_id=actor_ref,
            operation="法定代表人实名身份核验",
            summary=f"【实名核验】企业「{ent.enterprise_name}」注销登记法定代表人实名确认",
            payload={
                "登记申请编号": app.app_id,
                "市场主体编号": ent.subject_id,
                "企业名称": ent.enterprise_name,
                "登记业务类型": "注销登记",
            },
        )
        tx.add(wi)
        return RegistrationSubSubmitReceipt(
            app_id=app.app_id,
            verify_item_id=wi.item_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def apply_identity_verify_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[SamrIdentityVerifyWorkItem], field(description="已办结的实名核验待办工单")],
    ) -> IdentityVerifyApplyReceipt:
        """核销实名核验回执：仅认可以本人实名终端办结的回执结论，严禁人工篡改。"""
        wi = tx.require(SamrIdentityVerifyWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("法定代表人尚未完成本人实名核验签报，禁止人工代核销", code="IDENTITY_VERIFY_NOT_DONE")
        app = tx.require(RegistrationApplication, wi.app_id)
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        passed = wi.status == "COMPLETED" and bool(res.get("verified", False))
        wi.verified = passed
        app.identity_verified = passed
        return IdentityVerifyApplyReceipt(app_id=app.app_id, item_id=wi.item_id, identity_verified=passed)

    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def request_supplement(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref.where(RegistrationApplication, status="SUBMITTED"), field(description="待初审的登记申请")],
        supplement_notice: Annotated[str, field(description="一次性补正材料告知内容")],
    ) -> RegistrationAppOnlyReceipt:
        """出具补正材料通知：实名核验未完成或材料缺漏时中止时限并通知补正。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "SUBMITTED":
            raise InvariantError("仅已受理待初审的申请可出具补正通知", code="SUPPLEMENT_STAGE_INVALID")
        if not supplement_notice.strip():
            raise InvariantError("必须填写明确的补正材料清单", code="SUPPLEMENT_NOTICE_REQUIRED")
        app.internal_review_opinion = f"补正告知：{supplement_notice.strip()}"
        app.status = "SUPPLEMENT_REQUIRED"
        return RegistrationAppOnlyReceipt(
            app_id=app.app_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("RegistrationIntakeRole", "admin"))
    def complete_intake_review(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref[RegistrationApplication], field(description="待初审或补正后的登记申请")],
        review_opinion: Annotated[str, field(default="申请材料齐全、实名核验已通过，符合法定形式", description="内部初审意见")] = "申请材料齐全、实名核验已通过，符合法定形式",
    ) -> RegistrationAppOnlyReceipt:
        """完成登记初审送审：校验实名核验已通过且资本守恒后移交核准发照岗。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status not in ("SUBMITTED", "SUPPLEMENT_REQUIRED"):
            raise InvariantError("仅已受理或待补正状态的登记申请可完成初审", code="INTAKE_REVIEW_STAGE_INVALID")
        if not app.identity_verified:
            raise InvariantError("法定代表人实名核验尚未通过，严禁初审放行或预占信用代码", code="IDENTITY_VERIFY_REQUIRED")
        if app.app_type in ("ESTABLISH", "CHANGE_CAPITAL") and _q2(app.shareholder_sum_capital) != _q2(app.registered_capital):
            raise InvariantError("股东认缴出资合计与注册资本不守恒，禁止初审通过", code="CAPITAL_CONSERVATION_MISMATCH")
        if app.app_type == "DEREGISTER" and app.subject_id:
            ent = tx.require(EnterpriseSubject, app.subject_id)
            self._assert_deregistration_clearance(tx, ent)
        app.intake_actor_id = tx.actor.actor_id
        app.internal_review_opinion = review_opinion.strip()
        app.status = "REVIEWED"
        return RegistrationAppOnlyReceipt(
            app_id=app.app_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("RegistrationIntakeRole", "RegistrationApprovalRole", "admin"))
    def reject_registration_application(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref[RegistrationApplication], field(description="不予登记的申请单")],
        reason: Annotated[str, field(description="不予受理或不予登记理由")],
    ) -> RegistrationAppOnlyReceipt:
        """驳回登记申请：不予受理或补正逾期整件退回，不预占统一社会信用代码。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status not in ("SUBMITTED", "SUPPLEMENT_REQUIRED", "REVIEWED"):
            raise InvariantError("仅未核准的在途登记申请可执行驳回", code="REJECT_STAGE_INVALID")
        if not reason.strip():
            raise InvariantError("驳回登记申请必须写明法定理由", code="REJECT_REASON_REQUIRED")
        app.internal_review_opinion = f"驳回理由：{reason.strip()}"
        app.decided_at = _as_utc(tx.now)
        app.status = "REJECTED"
        for wi in tx.query(SamrIdentityVerifyWorkItem, app_id=app.app_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = f"登记申请已驳回：{reason.strip()}"
        return RegistrationAppOnlyReceipt(
            app_id=app.app_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    # ---------- 核准发照与终态登记域 ----------
    @op(readonly=False, roles=("RegistrationApprovalRole", "admin"))
    def approve_registration(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref.where(RegistrationApplication, status="REVIEWED"), field(description="初审通过的设立或变更登记申请")],
        decision_no: Annotated[str, field(description="准予登记通知书编号")],
    ) -> RegistrationApprovedReceipt:
        """核准设立或变更登记：严守受理核准分离、赋码国标信用代码并签发电子营业执照。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "REVIEWED":
            raise InvariantError("仅初审通过的登记申请可执行核准发照", code="APPROVAL_STAGE_INVALID")
        if app.app_type == "DEREGISTER":
            raise InvariantError("注销登记须走二次确认的核准注销登记专用通道", code="USE_DEREGISTER_APPROVAL")
        if not app.identity_verified:
            raise InvariantError("法定代表人实名核验未通过，禁止核准发照", code="IDENTITY_VERIFY_REQUIRED")
        if tx.actor.role != "admin" and app.intake_actor_id and tx.actor.actor_id == app.intake_actor_id:
            raise InvariantError("登记受理初审人与核准发照人不得为同一自然人", code="REGISTRATION_SOD_VIOLATION")
        dec = decision_no.strip()
        if not dec:
            raise InvariantError("必须填写准予登记通知书编号", code="DECISION_NO_REQUIRED")

        now = _as_utc(tx.now)
        wi_rows = tx.query(SamrIdentityVerifyWorkItem, app_id=app.app_id)
        sh_rows: list[tuple[str, Decimal]] = []
        if wi_rows and isinstance(wi_rows[-1].payload, dict):
            sh_rows = _parse_shareholders_from_payload(wi_rows[-1].payload.get("股东出资明细"))

        if app.app_type == "ESTABLISH":
            uscc = require_valid_cn_uscc(app.proposed_uscc) if app.proposed_uscc.strip() else _auto_allocate_uscc(tx)
            if tx.query(EnterpriseSubject, uscc=uscc):
                raise InvariantError(f"统一社会信用代码「{uscc}」已存在", code="DUPLICATE_CN_USCC")
            ent = EnterpriseSubject(
                subject_id=tx.generate_id(EnterpriseSubject),
                uscc=uscc,
                enterprise_name=app.enterprise_name,
                enterprise_type=app.enterprise_type,
                legal_rep_name=app.legal_rep_name,
                legal_rep_id_no=app.legal_rep_id_no,
                legal_rep_phone=app.legal_rep_phone,
                registered_capital=_q2(app.registered_capital),
                business_scope=app.business_scope,
                established_at=now,
            )
            tx.add(ent)
            for sh_name, sh_cap in sh_rows:
                tx.add(
                    ShareholderRecord(
                        shareholder_record_id=tx.generate_id(ShareholderRecord),
                        subject_id=ent.subject_id,
                        shareholder_name=sh_name,
                        subscribed_capital=sh_cap,
                    )
                )
            app.subject_id = ent.subject_id
            app.proposed_uscc = uscc
            event_type = "ESTABLISH"
            lic_action = "签发电子营业执照"
            lic_key = "ISSUE"
            notice_type = "设立登记公示"
            summary = f"核准设立企业「{ent.enterprise_name}」，核发统一社会信用代码 {ent.uscc}，注册资本 {ent.registered_capital} 万元"
        else:
            ent = tx.require(EnterpriseSubject, app.subject_id)
            if ent.status != "ACTIVE":
                raise InvariantError("主体已注销或已吊销，严禁核准变更登记", code="REVOKED_TERMINAL_IRREVERSIBLE")
            if ent.objection_hold:
                raise InvariantError("主体处于异议核查冻结中，禁止核准新变更登记", code="OBJECTION_BLOCKS_CHANGE")
            if app.app_type == "CHANGE_LEGAL_REP":
                old_rep = ent.legal_rep_name
                ent.legal_rep_name = app.legal_rep_name
                ent.legal_rep_id_no = app.legal_rep_id_no
                ent.legal_rep_phone = app.legal_rep_phone
                event_type = "CHANGE_LEGAL_REP"
                summary = f"核准法定代表人由「{old_rep}」变更为「{ent.legal_rep_name}」，统一社会信用代码 {ent.uscc} 保持不变"
            else:
                if app.is_capital_reduction and ent.outstanding_fine_amount > _ZERO:
                    raise InvariantError("存在未结清行政罚款，严禁核准减资登记", code="UNPAID_FINE_BLOCKS_REDUCTION")
                old_cap = ent.registered_capital
                ent.registered_capital = _q2(app.registered_capital)
                for old_sh in tx.query(ShareholderRecord, subject_id=ent.subject_id, status="ACTIVE"):
                    old_sh.status = "SUPERSEDED"
                for sh_name, sh_cap in sh_rows:
                    tx.add(
                        ShareholderRecord(
                            shareholder_record_id=tx.generate_id(ShareholderRecord),
                            subject_id=ent.subject_id,
                            shareholder_name=sh_name,
                            subscribed_capital=sh_cap,
                        )
                    )
                event_type = "CHANGE_CAPITAL"
                summary = f"核准注册资本由 {old_cap} 万元变更为 {ent.registered_capital} 万元，统一社会信用代码 {ent.uscc} 保持不变"
            lic_action = "变更电子营业执照"
            lic_key = "UPDATE"
            notice_type = "变更登记公示"

        app.approver_actor_id = tx.actor.actor_id
        app.decision_no = dec
        app.decided_at = now
        app.status = "APPROVED"
        _append_archive(tx, ent, event_type=event_type, decision_no=dec, summary=summary)

        tx.emit_service_call(
            ElectronicLicenseApi,
            "issue_or_update_license",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "enterprise_name": ent.enterprise_name,
                "legal_rep_name": ent.legal_rep_name,
                "registered_capital": str(ent.registered_capital),
                "license_action": lic_action,
                "decision_no": dec,
                "idem_key": f"LIC-{app.app_id}-{lic_key}",
            },
            idempotency_key=f"LIC-{app.app_id}-{lic_key}",
            dead_letter_role="LegalSupervisionRole",
        )
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": notice_type,
                "enterprise_name": ent.enterprise_name,
                "status_summary": summary,
                "amount": str(ent.registered_capital),
                "decision_no": dec,
                "idem_key": f"PUB-{app.app_id}",
            },
            idempotency_key=f"PUB-{app.app_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return RegistrationApprovedReceipt(
            app_id=app.app_id,
            subject_id=ent.subject_id,
            uscc=ent.uscc,
            status=EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
            archive_version=ent.archive_version,
        )

    @op(readonly=False, roles=("RegistrationApprovalRole", "admin"), requires_confirm=True)
    def approve_deregistration(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[
            Ref.where(RegistrationApplication, status="REVIEWED", app_type="DEREGISTER"),
            field(description="初审通过的注销登记申请"),
        ],
        decision_no: Annotated[str, field(description="准予注销登记通知书编号")],
    ) -> SubjectTerminationReceipt:
        """核准注销登记：执行三路结清硬门禁终审并不可逆终止主体资格。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "REVIEWED" or app.app_type != "DEREGISTER":
            raise InvariantError("仅初审通过的注销登记申请可执行核准注销", code="DEREGISTER_APPROVAL_INVALID")
        if not app.identity_verified:
            raise InvariantError("法定代表人实名核验未通过，禁止核准注销", code="IDENTITY_VERIFY_REQUIRED")
        if tx.actor.role != "admin" and app.intake_actor_id and tx.actor.actor_id == app.intake_actor_id:
            raise InvariantError("注销登记初审人与核准人不得为同一自然人", code="REGISTRATION_SOD_VIOLATION")
        dec = decision_no.strip()
        if not dec:
            raise InvariantError("必须填写准予注销登记通知书编号", code="DECISION_NO_REQUIRED")
        ent = tx.require(EnterpriseSubject, app.subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("主体已注销或已吊销，严禁重复核准注销", code="DEREGISTER_STAGE_INVALID")
        self._assert_deregistration_clearance(tx, ent)

        now = _as_utc(tx.now)
        ent.status = "DEREGISTERED"
        ent.license_status = "DEREGISTERED"
        ent.terminated_at = now
        _recompute_subject_credit_and_fines(tx, ent)
        app.approver_actor_id = tx.actor.actor_id
        app.decision_no = dec
        app.decided_at = now
        app.status = "APPROVED"
        summary = f"依法核准注销企业「{ent.enterprise_name}」（{ent.uscc}），主体资格不可逆终止"
        _append_archive(tx, ent, event_type="DEREGISTER", decision_no=dec, summary=summary)

        tx.emit_service_call(
            ElectronicLicenseApi,
            "issue_or_update_license",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "enterprise_name": ent.enterprise_name,
                "legal_rep_name": ent.legal_rep_name,
                "registered_capital": str(ent.registered_capital),
                "license_action": "注销电子营业执照",
                "decision_no": dec,
                "idem_key": f"LIC-{app.app_id}-DEREGISTER",
            },
            idempotency_key=f"LIC-{app.app_id}-DEREGISTER",
            dead_letter_role="LegalSupervisionRole",
        )
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "注销登记公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": summary,
                "amount": "0.00",
                "decision_no": dec,
                "idem_key": f"PUB-DEREG-{app.app_id}",
            },
            idempotency_key=f"PUB-DEREG-{app.app_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return SubjectTerminationReceipt(
            subject_id=ent.subject_id,
            uscc=ent.uscc,
            status=EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
        )

    @op(readonly=False, roles=("RegistrationApprovalRole", "admin"), requires_confirm=True)
    def revoke_business_license(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="拟吊销营业执照的市场主体")],
        penalty_id: Annotated[Ref.where(AdministrativePenalty, recommends_revocation=True), field(description="已生效的吊销行政处罚决定")],
        reason: Annotated[str, field(description="吊销营业执照法定依据说明")],
    ) -> SubjectTerminationReceipt:
        """吊销营业执照：依据生效法制审核处罚决定永久终止主体经营资格（不可逆终态）。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status == "REVOKED":
            raise InvariantError("该企业营业执照已吊销，属不可逆终态", code="ALREADY_REVOKED")
        if ent.status == "DEREGISTERED":
            raise InvariantError("该企业已注销，无需吊销营业执照", code="ALREADY_DEREGISTERED")
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.subject_id != ent.subject_id:
            raise InvariantError("所选行政处罚决定不属于该市场主体", code="PENALTY_SUBJECT_MISMATCH")
        if pen.status in ("PENDING_LEGAL_REVIEW", "REVOKED_CASE") or not pen.recommends_revocation:
            raise InvariantError("吊销营业执照必须依据已经法制审核生效且裁决吊销的行政处罚决定书", code="REVOCATION_PENALTY_REQUIRED")
        if not reason.strip():
            raise InvariantError("必须写明吊销营业执照的法定依据", code="REVOKE_REASON_REQUIRED")

        now = _as_utc(tx.now)
        ent.status = "REVOKED"
        ent.license_status = "REVOKED"
        ent.terminated_at = now
        _recompute_subject_credit_and_fines(tx, ent)
        summary = f"依据处罚决定书 {pen.decision_no} 依法吊销「{ent.enterprise_name}」营业执照（不可逆终态）：{reason.strip()}"
        _append_archive(tx, ent, event_type="REVOKE_LICENSE", decision_no=pen.decision_no, summary=summary)

        tx.emit_service_call(
            ElectronicLicenseApi,
            "issue_or_update_license",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "enterprise_name": ent.enterprise_name,
                "legal_rep_name": ent.legal_rep_name,
                "registered_capital": str(ent.registered_capital),
                "license_action": "吊销营业执照",
                "decision_no": pen.decision_no,
                "idem_key": f"LIC-REVOKE-{ent.subject_id}",
            },
            idempotency_key=f"LIC-REVOKE-{ent.subject_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "吊销营业执照公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": summary,
                "amount": str(pen.total_payable),
                "decision_no": pen.decision_no,
                "idem_key": f"PUB-REVOKE-{ent.subject_id}",
            },
            idempotency_key=f"PUB-REVOKE-{ent.subject_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return SubjectTerminationReceipt(
            subject_id=ent.subject_id,
            uscc=ent.uscc,
            status=EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
        )

    # ---------- 登记异议核查与撤销登记域（二道防线法制监督） ----------
    @op(readonly=False, roles=("LegalSupervisionRole", "admin"))
    def raise_registration_objection(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref.where(RegistrationApplication, status="APPROVED"), field(description="已核准的变更登记申请")],
        objection_reason: Annotated[str, field(description="利害关系人异议事实说明")],
    ) -> RegistrationObjectionReceipt:
        """受理登记异议核查：冻结主体后续变更与注销并将电子执照降级为待核状态。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "APPROVED" or app.app_type not in ("CHANGE_LEGAL_REP", "CHANGE_CAPITAL"):
            raise InvariantError("仅已核准的变更登记可转入异议核查中", code="OBJECTION_STAGE_INVALID")
        if not objection_reason.strip():
            raise InvariantError("必须填写利害关系人异议事实说明", code="OBJECTION_REASON_REQUIRED")
        ent = tx.require(EnterpriseSubject, app.subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("已终态主体无法发起变更异议冻结", code="OBJECTION_SUBJECT_INACTIVE")
        app.status = "OBJECTION_CHECKING"
        ent.objection_hold = True
        ent.license_status = "OBJECTION_HOLD"
        _recompute_subject_credit_and_fines(tx, ent)
        _append_archive(
            tx,
            ent,
            event_type="OBJECTION_HOLD",
            decision_no=f"OBJ-{app.app_id}",
            summary=f"受理变更登记 {app.app_id} 利害关系人异议核查：{objection_reason.strip()}",
        )
        return RegistrationObjectionReceipt(
            app_id=app.app_id,
            subject_id=ent.subject_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"))
    def clear_registration_objection(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref.where(RegistrationApplication, status="OBJECTION_CHECKING"), field(description="异议核查中的登记申请")],
        conclusion: Annotated[str, field(description="经核查异议不成立的结案结论")],
    ) -> RegistrationObjectionReceipt:
        """解除登记异议核查：核查异议不成立后恢复主体正常登记与电子证照状态。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "OBJECTION_CHECKING":
            raise InvariantError("仅异议核查中的登记申请可解除异议", code="OBJECTION_NOT_CHECKING")
        if not conclusion.strip():
            raise InvariantError("解除异议核查必须写明核查结案结论", code="OBJECTION_CONCLUSION_REQUIRED")
        ent = tx.require(EnterpriseSubject, app.subject_id)
        app.status = "APPROVED"
        app.internal_review_opinion = f"异议结案：{conclusion.strip()}"
        ent.objection_hold = False
        ent.license_status = "VALID"
        _recompute_subject_credit_and_fines(tx, ent)
        return RegistrationObjectionReceipt(
            app_id=app.app_id,
            subject_id=ent.subject_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"), requires_confirm=True)
    def revoke_registration_decision(
        self,
        tx: TxContext,
        *,
        app_id: Annotated[Ref.where(RegistrationApplication, status="OBJECTION_CHECKING"), field(description="异议核查属实待撤销的变更登记")],
        revocation_decision_no: Annotated[str, field(description="撤销变更登记决定书编号")],
        reason: Annotated[str, field(description="查实虚假材料撤销登记的法定理由")],
    ) -> RegistrationObjectionReceipt:
        """撤销虚假变更登记：由非原核准人复核撤销并追加不可变回退档案。"""
        app = tx.require(RegistrationApplication, app_id)
        if app.status != "OBJECTION_CHECKING":
            raise InvariantError("仅处于异议核查中的变更登记可执行撤销决定", code="REVOKE_DECISION_STAGE_INVALID")
        if tx.actor.role != "admin" and app.approver_actor_id and tx.actor.actor_id == app.approver_actor_id:
            raise InvariantError("撤销登记复核人必须与原核准人利益回避，不得为同一自然人", code="REVOKE_DECISION_SAME_ACTOR")
        dec = revocation_decision_no.strip()
        if not dec or not reason.strip():
            raise InvariantError("撤销决定书编号与法定理由均为必填项", code="REVOKE_INPUT_REQUIRED")
        ent = tx.require(EnterpriseSubject, app.subject_id)
        if app.app_type == "CHANGE_LEGAL_REP" and app.previous_legal_rep_name:
            ent.legal_rep_name = app.previous_legal_rep_name
        elif app.app_type == "CHANGE_CAPITAL" and app.previous_registered_capital is not None and app.previous_registered_capital > _ZERO:
            ent.registered_capital = _q2(app.previous_registered_capital)
            for cur_sh in tx.query(ShareholderRecord, subject_id=ent.subject_id, status="ACTIVE"):
                cur_sh.status = "SUPERSEDED"
            tx.add(
                ShareholderRecord(
                    shareholder_record_id=tx.generate_id(ShareholderRecord),
                    subject_id=ent.subject_id,
                    shareholder_name=f"{ent.enterprise_name}原登记股东",
                    subscribed_capital=_q2(app.previous_registered_capital),
                )
            )
        app.status = "REVOKED_DECISION"
        ent.objection_hold = False
        ent.license_status = "VALID"
        _recompute_subject_credit_and_fines(tx, ent)
        summary = f"依据 {dec} 撤销变更登记 {app.app_id}，原始档案保留并回退法定事项：{reason.strip()}"
        _append_archive(tx, ent, event_type="REVOKE_CHANGE", decision_no=dec, summary=summary)
        tx.emit_service_call(
            ElectronicLicenseApi,
            "issue_or_update_license",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "enterprise_name": ent.enterprise_name,
                "legal_rep_name": ent.legal_rep_name,
                "registered_capital": str(ent.registered_capital),
                "license_action": "撤销变更回退证照",
                "decision_no": dec,
                "idem_key": f"LIC-ROLLBACK-{app.app_id}",
            },
            idempotency_key=f"LIC-ROLLBACK-{app.app_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "撤销登记决定公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": summary,
                "amount": str(ent.registered_capital),
                "decision_no": dec,
                "idem_key": f"PUB-ROLLBACK-{app.app_id}",
            },
            idempotency_key=f"PUB-ROLLBACK-{app.app_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return RegistrationObjectionReceipt(
            app_id=app.app_id,
            subject_id=ent.subject_id,
            status=RegistrationApplication.__state_labels__.get(app.status, app.status),
        )

    # ---------- 年度报告与经营异常名录域 ----------
    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def file_annual_report(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="存续市场主体")],
        report_year: Annotated[int, field(description="年报报告年度（如2025）")],
        is_overdue_remediation: Annotated[bool, field(default=False, description="是否属于逾期补报年报")] = False,
        revenue_public_flag: Annotated[bool, field(default=False, description="是否对外公示营业总收入")] = False,
    ) -> AnnualReportFiledReceipt:
        """登记企业年度报告公示：按年度唯一报送并向公示系统推送年报记录。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("仅存续状态企业可报送年度报告", code="ANNUAL_REPORT_INACTIVE")
        if report_year < 2014 or report_year > 2100:
            raise InvariantError("年报报告年度超出合法范围", code="REPORT_YEAR_INVALID")
        if tx.query(AnnualReport, subject_id=ent.subject_id, report_year=report_year):
            raise InvariantError(f"企业 {ent.subject_id} 的 {report_year} 年度报告已公示，如需修改请走更正流程", code="DUPLICATE_ANNUAL_REPORT")

        rep = AnnualReport(
            report_id=tx.generate_id(AnnualReport),
            subject_id=ent.subject_id,
            enterprise_name=ent.enterprise_name,
            report_year=report_year,
            is_overdue_remediation=is_overdue_remediation,
            revenue_public_flag=revenue_public_flag,
            reported_at=_as_utc(tx.now),
        )
        tx.add(rep)
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "年度报告公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"{report_year}年度报告已公示（{'逾期补报' if is_overdue_remediation else '按期报送'}）",
                "amount": "0.00",
                "decision_no": rep.report_id,
                "idem_key": f"PUB-ANR-{rep.report_id}",
            },
            idempotency_key=f"PUB-ANR-{rep.report_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return AnnualReportFiledReceipt(
            report_id=rep.report_id,
            report_year=f"{rep.report_year}年",
            status=AnnualReport.__state_labels__.get(rep.status, rep.status),
        )

    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def rectify_annual_report(
        self,
        tx: TxContext,
        *,
        report_id: Annotated[Ref.where(AnnualReport, status="PUBLISHED"), field(description="已公示的企业年度报告")],
        revenue_public_flag: Annotated[bool, field(default=True, description="更正后是否对外公示营业总收入")] = True,
    ) -> AnnualReportRectifiedReceipt:
        """更正企业年度报告公示：留痕更新已公示年报信息。"""
        rep = tx.require(AnnualReport, report_id)
        if rep.status != "PUBLISHED":
            raise InvariantError("仅已公示状态的年报可执行更正", code="REPORT_NOT_PUBLISHED")
        rep.revenue_public_flag = revenue_public_flag
        rep.status = "RECTIFIED"
        return AnnualReportRectifiedReceipt(
            report_id=rep.report_id,
            status=AnnualReport.__state_labels__.get(rep.status, rep.status),
        )

    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def list_abnormal_directory(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="存续市场主体")],
        decision_no: Annotated[str, field(description="列入经营异常名录决定书号")],
        reason_code: Annotated[
            str,
            field(
                default="OVERDUE_ANNUAL_REPORT",
                choices=("OVERDUE_ANNUAL_REPORT", "UNREACHABLE_ADDRESS", "FALSE_DISCLOSURE"),
                choice_labels={
                    "OVERDUE_ANNUAL_REPORT": "逾期未报送年度报告",
                    "UNREACHABLE_ADDRESS": "通过登记住所无法联系",
                    "FALSE_DISCLOSURE": "公示信息隐瞒真实情况弄虚作假",
                },
                description="列入经营异常法定事由",
            ),
        ] = "OVERDUE_ANNUAL_REPORT",
        reason_detail: Annotated[str, field(default="未在规定期限内公示年度报告", description="列入事实说明")] = "未在规定期限内公示年度报告",
    ) -> AbnormalListedReceipt:
        """列入经营异常名录：标记异常状态、阻断主体注销并推送异常名录公示。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("仅存续企业可列入经营异常名录", code="ABNORMAL_SUBJECT_INACTIVE")
        dec = decision_no.strip()
        if not dec or not reason_detail.strip():
            raise InvariantError("决定书编号与列入事实说明均为必填项", code="ABNORMAL_INPUT_REQUIRED")
        if reason_code not in ("OVERDUE_ANNUAL_REPORT", "UNREACHABLE_ADDRESS", "FALSE_DISCLOSURE"):
            raise InvariantError("不支持的经营异常名录法定事由", code="ABNORMAL_REASON_INVALID")

        rec = AbnormalDirectoryRecord(
            record_id=tx.generate_id(AbnormalDirectoryRecord),
            subject_id=ent.subject_id,
            enterprise_name=ent.enterprise_name,
            decision_no=dec,
            reason_code=reason_code,
            reason_detail=reason_detail.strip(),
            listed_at=_as_utc(tx.now),
        )
        tx.add(rec)
        _recompute_subject_credit_and_fines(tx, ent)
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "经营异常名录列入公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"依据 {dec} 列入经营异常名录：{rec.reason_detail}",
                "amount": "0.00",
                "decision_no": dec,
                "idem_key": f"PUB-ABN-IN-{rec.record_id}",
            },
            idempotency_key=f"PUB-ABN-IN-{rec.record_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return AbnormalListedReceipt(
            record_id=rec.record_id,
            abnormal_status=_ABNORMAL_LABELS.get(ent.abnormal_status, ent.abnormal_status),
        )

    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def remove_abnormal_directory(
        self,
        tx: TxContext,
        *,
        record_id: Annotated[Ref.where(AbnormalDirectoryRecord, status="LISTED"), field(description="已列入的经营异常名录记录")],
        removed_decision_no: Annotated[str, field(description="准予移出经营异常名录决定书号")],
        remediation_note: Annotated[str, field(description="核实补报年报或整改到位的说明")],
    ) -> AbnormalRemovedReceipt:
        """移出经营异常名录：核验已补报年报且无未结罚款阻断后恢复正常信用。"""
        rec = tx.require(AbnormalDirectoryRecord, record_id)
        if rec.status != "LISTED":
            raise InvariantError("该经营异常名录记录已移出", code="ABNORMAL_ALREADY_REMOVED")
        dec = removed_decision_no.strip()
        if not dec or not remediation_note.strip():
            raise InvariantError("移出决定书号与补报整改说明均为必填项", code="ABNORMAL_REMOVE_INPUT_REQUIRED")
        ent = tx.require(EnterpriseSubject, rec.subject_id)
        if ent.outstanding_fine_amount > _ZERO:
            raise InvariantError("主体存在未结清行政处罚罚款，严禁移出经营异常名录", code="UNPAID_FINE_BLOCKS_ABNORMAL_REMOVE")
        if rec.reason_code == "OVERDUE_ANNUAL_REPORT":
            remediated_reports = tx.query(AnnualReport, subject_id=ent.subject_id, is_overdue_remediation=True)
            if not remediated_reports:
                raise InvariantError("因逾期未报年报列入异常的主体，必须先完成逾期年报补报公示方可移出", code="ANNUAL_REPORT_REMEDIATION_REQUIRED")

        rec.removed_decision_no = dec
        rec.remediation_note = remediation_note.strip()
        rec.removed_at = _as_utc(tx.now)
        rec.status = "REMOVED"
        _recompute_subject_credit_and_fines(tx, ent)
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "经营异常名录移出公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"依据 {dec} 准予移出经营异常名录：{rec.remediation_note}",
                "amount": "0.00",
                "decision_no": dec,
                "idem_key": f"PUB-ABN-OUT-{rec.record_id}",
            },
            idempotency_key=f"PUB-ABN-OUT-{rec.record_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return AbnormalRemovedReceipt(
            record_id=rec.record_id,
            status=AbnormalDirectoryRecord.__state_labels__.get(rec.status, rec.status),
            abnormal_status=_ABNORMAL_LABELS.get(ent.abnormal_status, ent.abnormal_status),
        )

    # ---------- 行政执法处罚与法制审核域 ----------
    @op(readonly=False, roles=("EnforcementOfficerRole", "admin"))
    def draft_administrative_penalty(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="被处罚市场主体")],
        decision_no: Annotated[str, field(description="拟定行政处罚决定书编号")],
        violation_fact: Annotated[str, field(description="查明违法事实与法定依据")],
        fine_principal: Annotated[Decimal, field(description="拟定行政罚款本金·元")],
        recommends_revocation: Annotated[bool, field(default=False, description="是否并处拟吊销营业执照")] = False,
        case_clue_secret: Annotated[str, field(default="", description="案件线索与内部裁量备注")] = "",
    ) -> PenaltyDraftReceipt:
        """立案拟定行政处罚：登记罚款本金并自动移交法制审核监督岗独立复核。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("仅存续主体可立案拟定行政处罚决定", code="PENALTY_SUBJECT_INACTIVE")
        dec = decision_no.strip()
        if not dec or not violation_fact.strip():
            raise InvariantError("处罚决定书编号与违法事实均为必填项", code="PENALTY_INPUT_REQUIRED")
        if tx.query(AdministrativePenalty, decision_no=dec):
            raise InvariantError(f"处罚决定书编号「{dec}」已存在，严禁重复立案", code="DUPLICATE_DECISION_NO")
        principal = _q2(fine_principal)
        if principal <= _ZERO:
            raise InvariantError("行政罚款本金必须大于零", code="FINE_PRINCIPAL_INVALID")

        pen = AdministrativePenalty(
            penalty_id=tx.generate_id(AdministrativePenalty),
            subject_id=ent.subject_id,
            enterprise_name=ent.enterprise_name,
            decision_no=dec,
            violation_fact=violation_fact.strip(),
            fine_principal=principal,
            late_surcharge=_ZERO,
            total_payable=principal,
            recommends_revocation=recommends_revocation,
            handler_actor_id=tx.actor.actor_id,
            case_clue_secret=case_clue_secret.strip(),
        )
        tx.add(pen)
        wi = SamrLegalReviewWorkItem(
            item_id=tx.generate_id(SamrLegalReviewWorkItem),
            subject_id=ent.subject_id,
            review_kind="PENALTY",
            target_ref_id=pen.penalty_id,
            enterprise_name=ent.enterprise_name,
            from_role=tx.actor.role,
            to_target="LegalSupervisionRole",
            reply_role="EnforcementOfficerRole",
            operation="行政处罚法制审核",
            summary=f"【法制审核】行政处罚拟定书 {dec}（{ent.enterprise_name} · {principal}元）",
            payload={
                "行政处罚案件号": pen.penalty_id,
                "行政处罚决定书编号": dec,
                "企业名称": ent.enterprise_name,
                "拟定罚款本金·元": str(principal),
                "是否并处拟吊销执照": "是" if recommends_revocation else "否",
            },
        )
        tx.add(wi)
        return PenaltyDraftReceipt(
            penalty_id=pen.penalty_id,
            review_item_id=wi.item_id,
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"), requires_confirm=True)
    def approve_administrative_penalty(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref.where(AdministrativePenalty, status="PENDING_LEGAL_REVIEW"), field(description="待法制审核的行政处罚案件")],
        review_note: Annotated[str, field(default="经法制审核程序合法、裁量适当，准予下达处罚决定", description="法制审核批准意见")] = "经法制审核程序合法、裁量适当，准予下达处罚决定",
    ) -> PenaltyApprovedReceipt:
        """法制审核下达处罚决定：严守执法承办与法制审核分离，生效计入待清偿罚款并公示。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status != "PENDING_LEGAL_REVIEW":
            raise InvariantError("仅待法制审核的处罚案件可执行批准下达", code="PENALTY_NOT_PENDING_REVIEW")
        if tx.actor.role != "admin" and pen.handler_actor_id and tx.actor.actor_id == pen.handler_actor_id:
            raise InvariantError("行政处罚承办人与法制审核批准人不得为同一自然人", code="ENFORCEMENT_LEGAL_SOD_VIOLATION")

        ent = tx.require(EnterpriseSubject, pen.subject_id)
        pen.status = "ISSUED"
        pen.legal_reviewer_actor_id = tx.actor.actor_id
        pen.decided_at = _as_utc(tx.now)
        _recompute_subject_credit_and_fines(tx, ent)

        for wi in tx.query(SamrLegalReviewWorkItem, target_ref_id=pen.penalty_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip()
                wi.result_payload = {"approved": True, "review_note": wi.resolution}

        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "行政处罚决定公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"行政处罚决定书 {pen.decision_no} 生效，罚款 {pen.total_payable} 元",
                "amount": str(pen.total_payable),
                "decision_no": pen.decision_no,
                "idem_key": f"PUB-PEN-{pen.penalty_id}",
            },
            idempotency_key=f"PUB-PEN-{pen.penalty_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return PenaltyApprovedReceipt(
            penalty_id=pen.penalty_id,
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
            outstanding_fine_amount=str(ent.outstanding_fine_amount),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"))
    def revoke_administrative_penalty(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref[AdministrativePenalty], field(description="待撤销的未核销处罚案件")],
        reason: Annotated[str, field(description="法制监督退回或撤销理由")],
    ) -> PenaltyRevokedReceipt:
        """法制监督撤销处罚案件：退回未生效或撤销尚未核销的处罚决定。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status not in ("PENDING_LEGAL_REVIEW", "ISSUED"):
            raise InvariantError("仅待法制审核或尚未核销的处罚案件可撤销", code="PENALTY_REVOKE_STAGE_INVALID")
        if pen.settled_amount > _ZERO:
            raise InvariantError("已发生非税核销的处罚案件禁止直接撤销", code="PENALTY_ALREADY_HAS_SETTLEMENT")
        if tx.query(NonTaxPaymentVoucher, penalty_id=pen.penalty_id):
            raise InvariantError("该处罚案件已生成非税缴款对账凭证，禁止直接撤销", code="PENALTY_HAS_NONTAX_VOUCHER")
        if not reason.strip():
            raise InvariantError("撤销处罚案件必须填写法制监督理由", code="PENALTY_REVOKE_REASON_REQUIRED")
        ent = tx.require(EnterpriseSubject, pen.subject_id)
        pen.status = "REVOKED_CASE"
        _recompute_subject_credit_and_fines(tx, ent)
        for wi in tx.query(SamrLegalReviewWorkItem, target_ref_id=pen.penalty_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"已撤销：{reason.strip()}"
                wi.result_payload = {"approved": False, "review_note": reason.strip()}
        return PenaltyRevokedReceipt(
            penalty_id=pen.penalty_id,
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
        )

    @op(readonly=False, roles=("EnforcementOfficerRole", "admin"))
    def assess_late_fine_surcharge(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref[AdministrativePenalty], field(description="逾期未缴清的生效行政处罚案件")],
        overdue_days: Annotated[int, field(description="法定逾期天数（整数）")],
    ) -> PenaltySurchargeReceipt:
        """核算逾期加处罚款：每日按罚款本金百分之三计收并强制封顶不超过本金。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status not in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            raise InvariantError("仅已生效未结清的行政处罚案件可核算加处罚款", code="SURCHARGE_STAGE_INVALID")
        if overdue_days <= 0:
            raise InvariantError("逾期天数必须为正整数", code="OVERDUE_DAYS_INVALID")
        raw_surcharge = _q2(pen.fine_principal * _DAILY_SURCHARGE_RATE * Decimal(overdue_days))
        capped = min(_q2(pen.fine_principal), raw_surcharge)
        pen.late_surcharge = capped
        pen.total_payable = _q2(pen.fine_principal + capped)
        ent = tx.require(EnterpriseSubject, pen.subject_id)
        _recompute_subject_credit_and_fines(tx, ent)
        return PenaltySurchargeReceipt(
            penalty_id=pen.penalty_id,
            late_surcharge=str(pen.late_surcharge),
            total_payable=str(pen.total_payable),
            capped_at_principal=raw_surcharge > _q2(pen.fine_principal),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"), requires_confirm=True)
    def waive_or_reduce_penalty(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref[AdministrativePenalty], field(description="申请减免的生效行政处罚案件")],
        waiver_decision_no: Annotated[str, field(description="局长办公会或法定批准减免文书编号")],
        reduced_principal: Annotated[Decimal, field(description="批准减免后罚款本金·元")],
    ) -> PenaltyWaiverReceipt:
        """核准法定罚款减免：必须凭正式批准文书且不得低于已核销金额。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status not in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            raise InvariantError("仅在途未结清处罚案件可依法定文书办理减免", code="WAIVER_STAGE_INVALID")
        wdec = waiver_decision_no.strip()
        if not wdec:
            raise InvariantError("无正式批准文书编号的罚款减免申请不予受理", code="WAIVER_DOC_REQUIRED")
        new_p = _q2(reduced_principal)
        if new_p <= _ZERO or new_p >= _q2(pen.fine_principal):
            raise InvariantError("减免后本金必须大于零且低于原罚款本金", code="WAIVER_AMOUNT_INVALID")
        new_sur = min(_q2(pen.late_surcharge), new_p)
        new_total = _q2(new_p + new_sur)
        if new_total < _q2(pen.settled_amount):
            raise InvariantError("减免后应缴总额低于已核销金额，请先依法走超缴退付程序", code="WAIVER_BELOW_SETTLED")
        pen.fine_principal = new_p
        pen.late_surcharge = new_sur
        pen.total_payable = new_total
        pen.waiver_decision_no = wdec
        if pen.settled_amount == pen.total_payable:
            pen.status = "SETTLED"
            pen.settled_at = _as_utc(tx.now)
        ent = tx.require(EnterpriseSubject, pen.subject_id)
        _recompute_subject_credit_and_fines(tx, ent)
        return PenaltyWaiverReceipt(
            penalty_id=pen.penalty_id,
            total_payable=str(pen.total_payable),
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
        )

    # ---------- 非税罚款核销与退付域（严格罚缴分离 + 国库实缴凭证硬校验） ----------
    @op(readonly=False, roles=("FineSettlementRole", "admin"))
    def mark_fine_reconciliation_pending(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref[AdministrativePenalty], field(description="非税对账超时或待到账的处罚案件")],
        note: Annotated[
            str,
            field(
                default="银行已扣划待国库确认，暂挂起等待；待国库清算完成后请经「对外公开服务台 -> 财政非税行政罚款电子缴款」凭原决定书编号、同一缴款码及原金额选择「财政非税国库直连渠道」确认已缴讫，再返回核销。",
                description="挂起说明",
            ),
        ] = "银行已扣划待国库确认，暂挂起等待；待国库清算完成后请经「对外公开服务台 -> 财政非税行政罚款电子缴款」凭原决定书编号、同一缴款码及原金额选择「财政非税国库直连渠道」确认已缴讫，再返回核销。",
    ) -> PenaltyReconcilingReceipt:
        """登记非税待对账挂起：对账超时或查无已缴讫凭证时挂起等待，严禁手工核销。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status not in ("ISSUED", "PARTIALLY_PAID"):
            raise InvariantError("仅已下达或部分核销的处罚案件可置为待对账挂起", code="RECONCILING_STAGE_INVALID")
        if tx.actor.role != "admin" and pen.handler_actor_id and tx.actor.actor_id == pen.handler_actor_id:
            raise InvariantError("行政处罚承办人严禁代行非税对账或核销操作", code="FINE_SETTLEMENT_SOD_VIOLATION")
        pen.status = "RECONCILING"
        return PenaltyReconcilingReceipt(
            penalty_id=pen.penalty_id,
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
            note=note.strip(),
        )

    @op(readonly=False, roles=("FineSettlementRole", "admin"), requires_confirm=True)
    def settle_penalty_fine(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[Ref[AdministrativePenalty], field(description="待核销的行政处罚案件")],
        payment_code: Annotated[str, field(description="非税收入缴款码")],
        paid_amount: Annotated[Decimal, field(description="非税实缴金额·元")],
        reconciled_confirmed: Annotated[bool, field(default=False, description="已核实国库凭证确认为已缴讫")] = False,
    ) -> FineSettleReceipt:
        """核销非税罚款凭证：强制取消默认勾选并硬校验国库已缴讫对账凭证，严禁无凭证手工核销。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status not in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            raise InvariantError("该行政处罚案件非待核销状态", code="SETTLE_STAGE_INVALID")
        if tx.actor.role != "admin" and pen.handler_actor_id and tx.actor.actor_id == pen.handler_actor_id:
            raise InvariantError("行政处罚案件承办人与罚款收缴核销人员不得为同一自然人", code="FINE_SETTLEMENT_SOD_VIOLATION")
        pcode = payment_code.strip().upper()
        if not pcode:
            raise InvariantError("必须填写非税收入缴款码", code="NONTAX_VOUCHER_REQUIRED")
        if not reconciled_confirmed:
            raise InvariantError(
                "高危资金核销严禁默认放行：必须先核实非税对账凭证并由经办人手动勾选确认已缴讫",
                code="NONTAX_VOUCHER_REQUIRED",
            )

        existing_code_rows = tx.query(FineSettlementLedger, payment_code=pcode, entry_kind="SETTLE")
        if existing_code_rows:
            if any(r.decision_no != pen.decision_no for r in existing_code_rows):
                raise InvariantError(f"非税缴款码「{pcode}」已绑定其他处罚决定书，禁止跨案核销", code="CROSS_CASE_PAYMENT_CODE")
            raise InvariantError(f"非税缴款码「{pcode}」已核销入账，禁止重复核销", code="DUPLICATE_PAYMENT_CODE")

        raw_amt = _q2(paid_amount)
        if raw_amt <= _ZERO:
            raise InvariantError("非税实缴金额必须大于零", code="FINE_LEDGER_AMOUNT_INVALID")

        # 硬风控门禁：必须命中真实存在的国库已缴讫非税对账凭证（决定号、缴款码、金额严格一致）
        matched_vouchers = tx.query(NonTaxPaymentVoucher, payment_code=pcode)
        if not matched_vouchers:
            raise InvariantError(
                f"非税对账系统未查得缴款码「{pcode}」的实缴凭证，严禁无凭证手工核销；"
                "请先确认当事人已通过财政非税渠道完成缴款，或先执行「登记非税待对账挂起」。",
                code="NONTAX_VOUCHER_NOT_FOUND",
            )
        vch = matched_vouchers[0]
        if vch.decision_no != pen.decision_no or vch.penalty_id != pen.penalty_id:
            raise InvariantError(
                f"非税缴款码「{pcode}」绑定处罚决定书「{vch.decision_no}」，与当前案件「{pen.decision_no}」不匹配，禁止跨案核销",
                code="CROSS_CASE_PAYMENT_CODE",
            )
        if vch.status == "PENDING_CLEARING":
            raise InvariantError(
                f"非税缴款码「{pcode}」当前为「银行已扣划待国库确认」在途状态，尚未到达国库已缴讫，严禁提前核销；"
                "请先在处罚详情页执行「登记非税待对账挂起」，待国库清算完成后经「对外公开服务台 -> 财政非税行政罚款电子缴款」"
                "凭原决定书编号、同一缴款码及相同金额选择「财政非税国库直连渠道」确认已缴讫，再返回本岗核销。",
                code="NONTAX_VOUCHER_PENDING_CLEARING",
            )
        if vch.status == "RECONCILED":
            raise InvariantError(f"非税缴款码「{pcode}」已完成核销入账，禁止重复核销", code="DUPLICATE_PAYMENT_CODE")
        if vch.status != "PAID_CONFIRMED":
            raise InvariantError(f"非税缴款码「{pcode}」未达国库已缴讫状态，严禁核销", code="NONTAX_VOUCHER_REQUIRED")
        if _q2(vch.paid_amount) != raw_amt:
            raise InvariantError(
                f"录入核销金额（{raw_amt}元）与非税国库对账凭证实缴金额（{vch.paid_amount}元）不一致，严禁手工篡改核销金额",
                code="NONTAX_AMOUNT_MISMATCH",
            )

        remaining = _q2(pen.total_payable - pen.settled_amount)
        applied_amt = remaining if raw_amt > remaining else raw_amt

        vch.status = "RECONCILED"
        entry = FineSettlementLedger(
            entry_id=tx.generate_id(FineSettlementLedger),
            penalty_id=pen.penalty_id,
            subject_id=pen.subject_id,
            decision_no=pen.decision_no,
            payment_code=pcode,
            entry_kind="SETTLE",
            amount=applied_amt,
            raw_paid_amount=raw_amt,
            settlement_actor_id=tx.actor.actor_id,
            recorded_at=_monotonic_fine_ledger_now(tx, pen.penalty_id),
        )
        tx.add(entry)
        vch.voucher_note = f"已核销入账（台账流水 {entry.entry_id}，冲销罚款 {applied_amt} 元）"
        pen.settled_amount = _q2(pen.settled_amount + applied_amt)
        if pen.settled_amount == _q2(pen.total_payable):
            pen.status = "SETTLED"
            pen.settled_at = _as_utc(tx.now)
        else:
            pen.status = "PARTIALLY_PAID"

        ent = tx.require(EnterpriseSubject, pen.subject_id)
        _recompute_subject_credit_and_fines(tx, ent)

        tx.emit_service_call(
            NonTaxPaymentApi,
            "record_fine_reconciliation",
            params={
                "penalty_id": pen.penalty_id,
                "decision_no": pen.decision_no,
                "payment_code": pcode,
                "entry_kind": "非税实缴核销",
                "amount": str(applied_amt),
                "idem_key": f"FIN-SETTLE-{pen.penalty_id}-{pcode}",
            },
            idempotency_key=f"FIN-SETTLE-{pen.penalty_id}-{pcode}",
            dead_letter_role="LegalSupervisionRole",
        )
        return FineSettleReceipt(
            entry_id=entry.entry_id,
            penalty_id=pen.penalty_id,
            voucher_id=vch.voucher_id,
            applied_amount=str(applied_amt),
            settled_amount=str(pen.settled_amount),
            outstanding_fine_amount=str(ent.outstanding_fine_amount),
            status=AdministrativePenalty.__state_labels__.get(pen.status, pen.status),
        )

    @op(readonly=False, roles=("FineSettlementRole", "admin"), requires_confirm=True)
    def refund_overpaid_fine(
        self,
        tx: TxContext,
        *,
        penalty_id: Annotated[
            Ref.where(AdministrativePenalty, status="SETTLED"),
            field(description="已全额核销结清且存在超缴差额的处罚案件"),
        ],
        payment_code: Annotated[str, field(description="原非税收入缴款码")],
        refund_amount: Annotated[Decimal, field(description="本次退还超缴差额·元")],
    ) -> FineRefundReceipt:
        """退还非税超缴差额：绑定原缴款码且退付金额严禁超过实缴减应缴差额。"""
        pen = tx.require(AdministrativePenalty, penalty_id)
        if pen.status in ("PENDING_LEGAL_REVIEW", "ISSUED", "RECONCILING", "PARTIALLY_PAID", "REVOKED_CASE"):
            raise InvariantError(
                "仅已全额核销结清且存在超额实缴差额的行政处罚案件可办理超缴退付",
                code="PENALTY_REFUND_STAGE_INVALID",
            )
        if tx.actor.role != "admin" and pen.handler_actor_id and tx.actor.actor_id == pen.handler_actor_id:
            raise InvariantError("行政处罚案件承办人与超缴退付经办人不得为同一自然人", code="FINE_SETTLEMENT_SOD_VIOLATION")
        pcode = payment_code.strip().upper()
        orig_rows = tx.query(FineSettlementLedger, penalty_id=pen.penalty_id, payment_code=pcode, entry_kind="SETTLE")
        if not orig_rows:
            raise InvariantError(f"未找到与处罚决定书 {pen.decision_no} 对应的原缴款码「{pcode}」", code="ORIGINAL_VOUCHER_NOT_FOUND")
        amt = _q2(refund_amount)
        if amt <= _ZERO:
            raise InvariantError("退付金额必须大于零", code="FINE_REFUND_INVALID")
        total_overpaid = _q2(
            sum((max(_ZERO, _q2(r.raw_paid_amount) - _q2(r.amount)) for r in orig_rows), _ZERO)
        )
        already_refunded = _q2(
            sum(
                (
                    _q2(r.amount)
                    for r in tx.query(FineSettlementLedger, penalty_id=pen.penalty_id, payment_code=pcode, entry_kind="REFUND")
                ),
                _ZERO,
            )
        )
        if _q2(already_refunded + amt) > total_overpaid:
            raise InvariantError("退还金额超过原缴款凭证的实缴减应缴超额差额上限", code="FINE_REFUND_OVERFLOW")

        entry = FineSettlementLedger(
            entry_id=tx.generate_id(FineSettlementLedger),
            penalty_id=pen.penalty_id,
            subject_id=pen.subject_id,
            decision_no=pen.decision_no,
            payment_code=pcode,
            entry_kind="REFUND",
            amount=amt,
            raw_paid_amount=amt,
            settlement_actor_id=tx.actor.actor_id,
            recorded_at=_monotonic_fine_ledger_now(tx, pen.penalty_id),
        )
        tx.add(entry)
        pen.overpaid_refund_amount = _q2(pen.overpaid_refund_amount + amt)

        tx.emit_service_call(
            NonTaxPaymentApi,
            "record_fine_reconciliation",
            params={
                "penalty_id": pen.penalty_id,
                "decision_no": pen.decision_no,
                "payment_code": pcode,
                "entry_kind": "超缴差额退付",
                "amount": str(amt),
                "idem_key": f"FIN-REFUND-{entry.entry_id}",
            },
            idempotency_key=f"FIN-REFUND-{entry.entry_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return FineRefundReceipt(
            entry_id=entry.entry_id,
            refund_amount=str(amt),
            overpaid_refund_amount=str(pen.overpaid_refund_amount),
        )

    # ---------- 严重违法失信黑名单与信用修复域 ----------
    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def propose_blacklist(
        self,
        tx: TxContext,
        *,
        subject_id: Annotated[Ref.where(EnterpriseSubject, status="ACTIVE"), field(description="拟列入严重违法失信名单主体")],
        decision_no: Annotated[str, field(description="拟列入严重违法失信决定书号")],
        reason: Annotated[str, field(description="严重违法失信法定事实依据")],
        internal_audit_remark: Annotated[str, field(default="", description="内部审查备注")] = "",
    ) -> BlacklistProposeReceipt:
        """提请列入失信黑名单：自动派发法制审核监督待办，未经法制复核不生效。"""
        ent = tx.require(EnterpriseSubject, subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("仅存续主体可提请列入严重违法失信名单", code="BLACKLIST_SUBJECT_INACTIVE")
        dec = decision_no.strip()
        if not dec or not reason.strip():
            raise InvariantError("列入决定书号与法定依据均为必填项", code="BLACKLIST_INPUT_REQUIRED")
        if any(b.status in ("PENDING_LEGAL_REVIEW", "LISTED", "REPAIR_PENDING") for b in tx.query(BlacklistRecord, subject_id=ent.subject_id)):
            raise InvariantError("该企业已存在在途或已生效的严重违法失信名单记录", code="BLACKLIST_ALREADY_ACTIVE")

        blk = BlacklistRecord(
            blacklist_id=tx.generate_id(BlacklistRecord),
            subject_id=ent.subject_id,
            enterprise_name=ent.enterprise_name,
            decision_no=dec,
            reason=reason.strip(),
            proposed_by_actor_id=tx.actor.actor_id,
            internal_audit_remark=internal_audit_remark.strip(),
        )
        tx.add(blk)
        wi = SamrLegalReviewWorkItem(
            item_id=tx.generate_id(SamrLegalReviewWorkItem),
            subject_id=ent.subject_id,
            review_kind="BLACKLIST",
            target_ref_id=blk.blacklist_id,
            enterprise_name=ent.enterprise_name,
            from_role=tx.actor.role,
            to_target="LegalSupervisionRole",
            reply_role="CreditSupervisionRole",
            operation="失信黑名单法制审核",
            summary=f"【法制审核】提请列入严重违法失信名单 {dec}（{ent.enterprise_name}）",
            payload={
                "失信名单编号": blk.blacklist_id,
                "决定书编号": dec,
                "企业名称": ent.enterprise_name,
                "列入依据": blk.reason,
            },
        )
        tx.add(wi)
        return BlacklistProposeReceipt(
            blacklist_id=blk.blacklist_id,
            review_item_id=wi.item_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"), requires_confirm=True)
    def approve_blacklist_listing(
        self,
        tx: TxContext,
        *,
        blacklist_id: Annotated[Ref.where(BlacklistRecord, status="PENDING_LEGAL_REVIEW"), field(description="待法制审核的失信名单记录")],
        review_note: Annotated[str, field(default="经法制审核符合严重违法失信列入条件，准予列入并公示", description="法制审核意见")] = "经法制审核符合严重违法失信列入条件，准予列入并公示",
    ) -> BlacklistListedReceipt:
        """法制审核列入黑名单：记录列入复核人、联动信用核验失效并推送联合惩戒公示。"""
        blk = tx.require(BlacklistRecord, blacklist_id)
        if blk.status != "PENDING_LEGAL_REVIEW":
            raise InvariantError("仅待法制审核的失信记录可执行列入核准", code="BLACKLIST_NOT_PENDING")
        ent = tx.require(EnterpriseSubject, blk.subject_id)
        blk.status = "LISTED"
        blk.listed_by_actor_id = tx.actor.actor_id
        blk.listed_at = _as_utc(tx.now)
        _recompute_subject_credit_and_fines(tx, ent)
        for wi in tx.query(SamrLegalReviewWorkItem, target_ref_id=blk.blacklist_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip()
                wi.result_payload = {"approved": True, "review_note": wi.resolution}
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "严重违法失信名单列入公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"依据 {blk.decision_no} 列入严重违法失信黑名单：{blk.reason}",
                "amount": str(ent.outstanding_fine_amount),
                "decision_no": blk.decision_no,
                "idem_key": f"PUB-BLK-IN-{blk.blacklist_id}",
            },
            idempotency_key=f"PUB-BLK-IN-{blk.blacklist_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return BlacklistListedReceipt(
            blacklist_id=blk.blacklist_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
            blacklist_status=_BLACKLIST_LABELS.get(ent.blacklist_status, ent.blacklist_status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"))
    def reject_blacklist_listing(
        self,
        tx: TxContext,
        *,
        blacklist_id: Annotated[Ref.where(BlacklistRecord, status="PENDING_LEGAL_REVIEW"), field(description="待法制审核的失信名单记录")],
        reason: Annotated[str, field(description="不予列入黑名单的法制审核理由")],
    ) -> BlacklistStatusReceipt:
        """法制审核不予列入黑名单：驳回不符合法定条件的列入提请。"""
        blk = tx.require(BlacklistRecord, blacklist_id)
        if blk.status != "PENDING_LEGAL_REVIEW":
            raise InvariantError("仅待法制审核的失信记录可执行驳回", code="BLACKLIST_NOT_PENDING")
        if not reason.strip():
            raise InvariantError("不予列入必须填写法制审核理由", code="BLACKLIST_REJECT_REASON_REQUIRED")
        blk.status = "REJECTED"
        for wi in tx.query(SamrLegalReviewWorkItem, target_ref_id=blk.blacklist_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"不予列入：{reason.strip()}"
                wi.result_payload = {"approved": False, "review_note": reason.strip()}
        return BlacklistStatusReceipt(
            blacklist_id=blk.blacklist_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
        )

    @op(readonly=False, roles=("CreditSupervisionRole", "admin"))
    def submit_credit_repair(
        self,
        tx: TxContext,
        *,
        blacklist_id: Annotated[Ref.where(BlacklistRecord, status="LISTED"), field(description="已列入严重违法失信名单记录")],
        violation_rectified: Annotated[bool, field(description="已核实违法事实彻底纠正")],
        remediation_summary: Annotated[str, field(description="信用修复整改核查情况说明")],
        assignee_actor_id: Annotated[str, field(default="", description="指定独立法制复核人（须异于列入复核人）")] = "",
    ) -> CreditRepairSubmitReceipt:
        """受理信用修复初审：强制拦截未清偿罚款或未纠正违法事实，移交异人法制复核。"""
        blk = tx.require(BlacklistRecord, blacklist_id)
        if blk.status != "LISTED":
            raise InvariantError("仅已列入黑名单状态的记录可申请信用修复", code="REPAIR_STAGE_INVALID")
        ent = tx.require(EnterpriseSubject, blk.subject_id)
        if ent.status != "ACTIVE":
            raise InvariantError("已吊销或已注销主体不得办理信用修复", code="REPAIR_SUBJECT_INACTIVE")
        if ent.outstanding_fine_amount > _ZERO:
            raise InvariantError(
                f"主体尚有未清偿行政罚款 {ent.outstanding_fine_amount} 元，严禁受理信用修复",
                code="UNPAID_FINE_BLOCKS_REPAIR",
            )
        if not violation_rectified:
            raise InvariantError("主体尚未纠正违法事实，严禁受理信用修复", code="UNRECTIFIED_VIOLATION_BLOCKS_REPAIR")
        if not remediation_summary.strip():
            raise InvariantError("必须填写信用修复整改核查说明", code="REPAIR_SUMMARY_REQUIRED")
        target_reviewer = assignee_actor_id.strip()
        if target_reviewer and target_reviewer == blk.listed_by_actor_id:
            raise InvariantError("指定信用修复复核人不得与原黑名单列入复核人为同一自然人", code="CREDIT_REPAIR_SAME_REVIEWER")

        blk.violation_rectified = True
        blk.status = "REPAIR_PENDING"
        wi = SamrCreditRepairWorkItem(
            item_id=tx.generate_id(SamrCreditRepairWorkItem),
            blacklist_id=blk.blacklist_id,
            subject_id=ent.subject_id,
            enterprise_name=ent.enterprise_name,
            from_role=tx.actor.role,
            to_target="LegalSupervisionRole",
            reply_role="CreditSupervisionRole",
            assignee_actor_id=target_reviewer or None,
            operation="严重违法失信信用修复复核",
            summary=f"【信用修复复核】企业「{ent.enterprise_name}」严重违法失信信用修复申请",
            payload={
                "失信名单编号": blk.blacklist_id,
                "市场主体编号": ent.subject_id,
                "企业名称": ent.enterprise_name,
                "原列入决定书号": blk.decision_no,
                "整改核查说明": remediation_summary.strip(),
            },
        )
        tx.add(wi)
        return CreditRepairSubmitReceipt(
            blacklist_id=blk.blacklist_id,
            repair_item_id=wi.item_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"), requires_confirm=True)
    def approve_credit_repair(
        self,
        tx: TxContext,
        *,
        blacklist_id: Annotated[Ref.where(BlacklistRecord, status="REPAIR_PENDING"), field(description="待法制复核的信用修复记录")],
        repair_decision_no: Annotated[str, field(description="准予信用修复决定书编号")],
        review_note: Annotated[str, field(default="经独立复核罚款已结清、违法已纠正，准予移出黑名单并恢复信用", description="独立复核意见")] = "经独立复核罚款已结清、违法已纠正，准予移出黑名单并恢复信用",
    ) -> CreditRepairApprovedReceipt:
        """法制复核准予信用修复：严守列入与修复异人复核分离，恢复主体合法信用状态。"""
        blk = tx.require(BlacklistRecord, blacklist_id)
        if blk.status != "REPAIR_PENDING":
            raise InvariantError("仅信用修复复核中的记录可作出准予修复决定", code="REPAIR_NOT_PENDING")
        if tx.actor.role != "admin" and blk.listed_by_actor_id and tx.actor.actor_id == blk.listed_by_actor_id:
            raise InvariantError("信用修复复核人与原黑名单列入复核人不得为同一自然人", code="CREDIT_REPAIR_SAME_REVIEWER")
        dec = repair_decision_no.strip()
        if not dec:
            raise InvariantError("必须填写准予信用修复决定书编号", code="REPAIR_DECISION_REQUIRED")
        ent = tx.require(EnterpriseSubject, blk.subject_id)
        if ent.outstanding_fine_amount > _ZERO or not blk.violation_rectified:
            raise InvariantError("主体存在未结罚款或未纠正违法事实，禁止准予信用修复", code="UNPAID_FINE_BLOCKS_REPAIR")

        blk.status = "REPAIRED"
        blk.repair_decision_no = dec
        blk.repair_reviewer_actor_id = tx.actor.actor_id
        blk.repaired_at = _as_utc(tx.now)
        _recompute_subject_credit_and_fines(tx, ent)
        for wi in tx.query(SamrCreditRepairWorkItem, blacklist_id=blk.blacklist_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip()
                wi.result_payload = {"approved": True, "review_note": wi.resolution}
        tx.emit_service_call(
            ElectronicLicenseApi,
            "publish_credit_notice",
            params={
                "subject_id": ent.subject_id,
                "uscc": ent.uscc,
                "notice_type": "信用修复移出公示",
                "enterprise_name": ent.enterprise_name,
                "status_summary": f"依据 {dec} 准予信用修复并移出严重违法失信名单",
                "amount": "0.00",
                "decision_no": dec,
                "idem_key": f"PUB-BLK-OUT-{blk.blacklist_id}",
            },
            idempotency_key=f"PUB-BLK-OUT-{blk.blacklist_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return CreditRepairApprovedReceipt(
            blacklist_id=blk.blacklist_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
            blacklist_status=_BLACKLIST_LABELS.get(ent.blacklist_status, ent.blacklist_status),
            credit_grade=_CREDIT_GRADE_LABELS.get(ent.credit_grade, ent.credit_grade),
        )

    @op(readonly=False, roles=("LegalSupervisionRole", "admin"))
    def reject_credit_repair(
        self,
        tx: TxContext,
        *,
        blacklist_id: Annotated[Ref.where(BlacklistRecord, status="REPAIR_PENDING"), field(description="待法制复核的信用修复记录")],
        reason: Annotated[str, field(description="驳回信用修复申请的理由")],
    ) -> BlacklistStatusReceipt:
        """驳回信用修复申请：退回维持严重违法失信黑名单状态。"""
        blk = tx.require(BlacklistRecord, blacklist_id)
        if blk.status != "REPAIR_PENDING":
            raise InvariantError("仅信用修复复核中的记录可驳回", code="REPAIR_NOT_PENDING")
        if tx.actor.role != "admin" and blk.listed_by_actor_id and tx.actor.actor_id == blk.listed_by_actor_id:
            raise InvariantError("信用修复复核人与原黑名单列入复核人不得为同一自然人", code="CREDIT_REPAIR_SAME_REVIEWER")
        if not reason.strip():
            raise InvariantError("驳回信用修复必须填写理由", code="REPAIR_REJECT_REASON_REQUIRED")
        blk.status = "LISTED"
        blk.violation_rectified = False
        for wi in tx.query(SamrCreditRepairWorkItem, blacklist_id=blk.blacklist_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"驳回修复：{reason.strip()}"
                wi.result_payload = {"approved": False, "review_note": reason.strip()}
        return BlacklistStatusReceipt(
            blacklist_id=blk.blacklist_id,
            status=BlacklistRecord.__state_labels__.get(blk.status, blk.status),
        )

    # ---------- 内部只读全景监管视图 ----------
    @op(
        readonly=True,
        roles=(
            "RegistrationIntakeRole",
            "RegistrationApprovalRole",
            "CreditSupervisionRole",
            "EnforcementOfficerRole",
            "FineSettlementRole",
            "LegalSupervisionRole",
            "admin",
        ),
    )
    def inspect_enterprise_overview(
        self,
        ctx: ReadContext,
        *,
        subject_id: Annotated[Ref[EnterpriseSubject], field(description="市场主体")],
    ) -> dict[str, Any]:
        """查询市场主体监管全景：汇总登记状态、注册资本、异常黑名单与待清偿罚款。"""
        ent = ctx.require(EnterpriseSubject, subject_id)
        return {
            "企业主体编号": ent.subject_id,
            "企业名称": ent.enterprise_name,
            "统一社会信用代码": ent.uscc,
            "企业类型": ent.enterprise_type,
            "法定代表人姓名": ent.legal_rep_name,
            "注册资本（万元）": str(ent.registered_capital),
            "登记状态": EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
            "电子营业执照状态": _LICENSE_LABELS.get(ent.license_status, ent.license_status),
            "经营异常状态": _ABNORMAL_LABELS.get(ent.abnormal_status, ent.abnormal_status),
            "黑名单状态": _BLACKLIST_LABELS.get(ent.blacklist_status, ent.blacklist_status),
            "信用等级": _CREDIT_GRADE_LABELS.get(ent.credit_grade, ent.credit_grade),
            "待清偿罚款额（元）": str(ent.outstanding_fine_amount),
            "异议核查冻结": "是" if ent.objection_hold else "否",
            "档案版本号": ent.archive_version,
        }

    # ---------- 内部共用校验：注销三路结清硬门禁 ----------
    def _assert_deregistration_clearance(self, tx: TxContext, ent: EnterpriseSubject) -> None:
        if ent.objection_hold:
            raise InvariantError("主体存在未终结登记异议核查，严禁办理注销登记", code="OBJECTION_BLOCKS_DEREGISTER")
        unpaid_penalties = [
            p
            for p in tx.query(AdministrativePenalty, subject_id=ent.subject_id)
            if p.status in ("PENDING_LEGAL_REVIEW", "ISSUED", "RECONCILING", "PARTIALLY_PAID")
        ]
        if ent.outstanding_fine_amount > _ZERO or unpaid_penalties:
            raise InvariantError("主体存在未结清或待对账行政处罚罚款，严禁办理注销登记", code="UNPAID_FINE_BLOCKS_DEREGISTER")
        if ent.abnormal_status == "LISTED" or tx.query(AbnormalDirectoryRecord, subject_id=ent.subject_id, status="LISTED"):
            raise InvariantError("主体尚未移出经营异常名录，严禁办理注销登记", code="ABNORMAL_BLOCKS_DEREGISTER")
        active_bl = [
            b
            for b in tx.query(BlacklistRecord, subject_id=ent.subject_id)
            if b.status in ("PENDING_LEGAL_REVIEW", "LISTED", "REPAIR_PENDING")
        ]
        if ent.blacklist_status == "LISTED" or active_bl:
            raise InvariantError("主体处于严重违法失信名单或修复未决状态，严禁办理注销登记", code="BLACKLIST_BLOCKS_DEREGISTER")


# =====================================================================
# 10. 标准水平协议公开服务（实现 AttestationRegistryProtocol / proto-attestation@1.0.0）
# =====================================================================
@cn_aic_samr.service
class StdAttestationRegistryService(Service, AttestationRegistryProtocol):
    """标准跨组织企业主体资格与信用状态核验公开服务。"""

    @op(readonly=True, description="核验市场主体法定登记存续与失信黑名单状态")
    def verify_standing(
        self,
        tx: ReadContext,
        subject_ref: Annotated[str, field(description="统一社会信用代码或企业主体编号")],
    ) -> SamrAttestationStandingDTO:
        """按 18 位统一社会信用代码或企业主体编号核验公开存续与信用准入状态，严禁泄露脱敏隐私字段。"""
        ref_clean = str(subject_ref or "").strip()
        ent = _find_enterprise_by_ref(tx, ref_clean)
        if ent is None:
            return SamrAttestationStandingDTO(
                subject_ref=ref_clean,
                standing="unregistered",
                active=False,
                issuer_org=DEFAULT_REGISTRY_AUTHORITY,
                details={
                    "登记状态": "未登记",
                    "准入资格说明": "未查询到已登记的市场主体记录",
                },
            )

        if ent.status == "REVOKED":
            standing = "revoked"
            active = False
            access_note = "营业执照已依法吊销（不可逆终态），主体资格终止且无商事准入资格"
        elif ent.status == "DEREGISTERED":
            standing = "deregistered"
            active = False
            access_note = "市场主体已依法注销，主体资格已终止"
        elif ent.blacklist_status == "LISTED":
            standing = "blacklisted"
            active = False
            access_note = "企业主体登记状态仍为存续，但因列入严重违法失信黑名单，法定商事与金融准入资格受限（待缴清罚款并完成信用修复后恢复）"
        elif ent.objection_hold:
            standing = "objection_hold"
            active = True
            access_note = "企业主体正常存续，当前处于登记异议核查期"
        elif ent.abnormal_status == "LISTED":
            standing = "abnormal_listed"
            active = True
            access_note = "企业主体正常存续，当前列入经营异常名录"
        else:
            standing = "good_standing"
            active = True
            access_note = "企业主体正常存续且信用准入资格有效"

        return SamrAttestationStandingDTO(
            subject_ref=ent.uscc,
            standing=standing,
            active=active,
            issuer_org=ent.registry_authority,
            details={
                "市场主体编号": ent.subject_id,
                "企业名称": ent.enterprise_name,
                "统一社会信用代码": ent.uscc,
                "登记状态": EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
                "异常名录状态": _ABNORMAL_LABELS.get(ent.abnormal_status, ent.abnormal_status),
                "黑名单状态": _BLACKLIST_LABELS.get(ent.blacklist_status, ent.blacklist_status),
                "信用等级": _CREDIT_GRADE_LABELS.get(ent.credit_grade, ent.credit_grade),
                "待清偿罚款额": str(ent.outstanding_fine_amount),
                "登记机关": ent.registry_authority,
                "异议核查状态": "异议核查中" if ent.objection_hold else "正常",
                "准入资格说明": access_note,
            },
        )


# =====================================================================
# 11. 对外公开企业信用信息公示查询门户（public=True，严格字段白名单防侧信道）
# =====================================================================
@cn_aic_samr.service
class PublicCreditPortal(Service):
    """对外公开企业信用信息公示与非税罚款自助缴款门户：仅返回法定公开档案字段，零隐私泄露。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_public_enterprises(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询公开登记市场主体名录：返回法定公开信用摘要，不含任何隐私与内部审核意见。"""
        out: list[dict[str, Any]] = []
        for ent in ctx.query(EnterpriseSubject):
            if ent.abnormal_status == "LISTED" and ent.blacklist_status == "LISTED":
                supervision = "经营异常且严重失信"
            elif ent.blacklist_status == "LISTED":
                supervision = "严重违法失信黑名单"
            elif ent.abnormal_status == "LISTED":
                supervision = "已列入经营异常名录"
            elif ent.blacklist_status == "REPAIRED":
                supervision = "已完成信用修复"
            else:
                supervision = "正常"
            out.append(
                {
                    "主体编号": ent.subject_id,
                    "企业名称": ent.enterprise_name,
                    "统一社会信用代码": ent.uscc,
                    "法定代表人": ent.legal_rep_name,
                    "注册资本·万元": str(ent.registered_capital),
                    "登记状态": EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
                    "信用监管状态": supervision,
                    "信用等级": _CREDIT_GRADE_LABELS.get(ent.credit_grade, ent.credit_grade),
                    "待清偿罚款·元": str(ent.outstanding_fine_amount),
                    "登记机关": ent.registry_authority,
                }
            )
        return out

    @op(readonly=True)
    def query_enterprise_credit(
        self,
        ctx: ReadContext,
        *,
        subject_ref: Annotated[str, field(description="统一社会信用代码或企业主体编号")],
    ) -> dict[str, Any]:
        """查询企业法定公开信用档案：按字段白名单返回登记、年报、异常、黑名单与生效处罚公示。"""
        ent = _find_enterprise_by_ref(ctx, subject_ref)
        if ent is None:
            return {
                "查询状态": "未查询到已登记市场主体",
                "是否存在": False,
            }
        reports = [
            {
                "年报编号": r.report_id,
                "报告年度": f"{r.report_year}年",
                "报送方式": "逾期补报" if r.is_overdue_remediation else "按期报送",
                "状态": AnnualReport.__state_labels__.get(r.status, r.status),
            }
            for r in ctx.query(AnnualReport, subject_id=ent.subject_id)
        ]
        abnormals = [
            {
                "决定书号": a.decision_no,
                "列入事由": a.reason_detail,
                "状态": AbnormalDirectoryRecord.__state_labels__.get(a.status, a.status),
            }
            for a in ctx.query(AbnormalDirectoryRecord, subject_id=ent.subject_id)
        ]
        blacklists = [
            {
                "决定书号": b.decision_no,
                "列入依据": b.reason,
                "状态": BlacklistRecord.__state_labels__.get(b.status, b.status),
                "修复决定书号": b.repair_decision_no,
            }
            for b in ctx.query(BlacklistRecord, subject_id=ent.subject_id)
            if b.status in ("LISTED", "REPAIR_PENDING", "REPAIRED")
        ]
        penalties = [
            {
                "处罚决定书编号": p.decision_no,
                "违法事实": p.violation_fact,
                "应缴罚款总额·元": str(p.total_payable),
                "已核销金额·元": str(p.settled_amount),
                "状态": AdministrativePenalty.__state_labels__.get(p.status, p.status),
            }
            for p in ctx.query(AdministrativePenalty, subject_id=ent.subject_id)
            if p.status in ("ISSUED", "RECONCILING", "PARTIALLY_PAID", "SETTLED")
        ]
        return {
            "查询状态": "已登记",
            "是否存在": True,
            "市场主体编号": ent.subject_id,
            "企业名称": ent.enterprise_name,
            "统一社会信用代码": ent.uscc,
            "企业类型": ent.enterprise_type,
            "法定代表人姓名": ent.legal_rep_name,
            "注册资本·万元": str(ent.registered_capital),
            "经营范围": ent.business_scope,
            "登记机关": ent.registry_authority,
            "登记状态": EnterpriseSubject.__state_labels__.get(ent.status, ent.status),
            "电子营业执照状态": _LICENSE_LABELS.get(ent.license_status, ent.license_status),
            "异常名录状态": _ABNORMAL_LABELS.get(ent.abnormal_status, ent.abnormal_status),
            "黑名单状态": _BLACKLIST_LABELS.get(ent.blacklist_status, ent.blacklist_status),
            "信用等级": _CREDIT_GRADE_LABELS.get(ent.credit_grade, ent.credit_grade),
            "待清偿罚款额·元": str(ent.outstanding_fine_amount),
            "异议核查状态": "异议核查中" if ent.objection_hold else "无异议",
            "年度报告公示": reports,
            "经营异常名录": abnormals,
            "严重违法失信名单": blacklists,
            "行政处罚公示": penalties,
        }

    @op(readonly=False)
    def pay_administrative_fine(
        self,
        tx: TxContext,
        *,
        decision_no: Annotated[str, field(description="行政处罚决定书编号")],
        paid_amount: Annotated[Decimal, field(description="本次缴款金额·元")],
        payment_code: Annotated[str, field(default="", description="指定非税缴款码（留空自动生成）")] = "",
        payer_account: Annotated[str, field(default="", description="缴款人或企业账户名称")] = "",
        bank_channel: Annotated[
            Literal["财政非税国库直连渠道", "代收银行清算在途"],
            field(default="财政非税国库直连渠道", description="非税代收缴款渠道"),
        ] = "财政非税国库直连渠道",
    ) -> NonTaxPaymentReceiptDTO:
        """财政非税行政罚款电子缴款：由当事人按处罚决定书编号向国库缴款并生成唯一非税对账凭证。"""
        dec = decision_no.strip()
        if not dec:
            raise InvariantError("必须填写行政处罚决定书编号", code="PENALTY_DECISION_REQUIRED")
        pens = tx.query(AdministrativePenalty, decision_no=dec)
        if not pens:
            raise InvariantError(f"未查得行政处罚决定书「{dec}」，请核对决定书编号", code="PENALTY_DECISION_NOT_FOUND")
        pen = pens[0]
        if pen.status not in ("ISSUED", "RECONCILING", "PARTIALLY_PAID"):
            raise InvariantError("该行政处罚决定书当前非待缴款状态，无法办理非税缴款", code="PENALTY_NOT_PAYABLE")

        amt = _q2(paid_amount)
        if amt <= _ZERO:
            raise InvariantError("本次缴款金额必须大于零", code="FINE_LEDGER_AMOUNT_INVALID")

        channel = bank_channel.strip() or "财政非税国库直连渠道"
        if channel not in ("财政非税国库直连渠道", "代收银行清算在途"):
            raise InvariantError("不支持的非税代收渠道", code="BANK_CHANNEL_INVALID")
        is_confirmed = channel == "财政非税国库直连渠道"
        ext_status = "已缴讫" if is_confirmed else "银行已扣划待对账"
        now = _as_utc(tx.now)

        clean_code = payment_code.strip().upper()
        if clean_code:
            existing_vchs = tx.query(NonTaxPaymentVoucher, payment_code=clean_code)
            if existing_vchs:
                existing = existing_vchs[0]
                if existing.decision_no != dec or existing.penalty_id != pen.penalty_id:
                    raise InvariantError(
                        f"非税收入缴款码「{clean_code}」已绑定其他处罚决定书，禁止跨案复用",
                        code="CROSS_CASE_PAYMENT_CODE",
                    )
                if existing.status == "PENDING_CLEARING" and is_confirmed:
                    if _q2(existing.paid_amount) != amt:
                        raise InvariantError(
                            f"国库到账确认金额（{amt}元）与原银行扣划金额（{existing.paid_amount}元）不一致",
                            code="NONTAX_AMOUNT_MISMATCH",
                        )
                    existing.status = "PAID_CONFIRMED"
                    existing.bank_channel = channel
                    existing.voucher_note = "国库清算入账完成，已缴讫待核销；请由非税罚款核销岗在对应行政处罚决定书详情页核销入账。"
                    existing.paid_at = now
                    tx.emit_service_call(
                        NonTaxPaymentApi,
                        "register_payment_voucher",
                        params={
                            "voucher_id": existing.voucher_id,
                            "decision_no": dec,
                            "payment_code": clean_code,
                            "paid_amount": str(amt),
                            "voucher_status": "已缴讫",
                            "bank_channel": channel,
                            "idem_key": f"VCH-CONF-{existing.voucher_id}",
                        },
                        idempotency_key=f"VCH-CONF-{existing.voucher_id}",
                        dead_letter_role="LegalSupervisionRole",
                    )
                    return NonTaxPaymentReceiptDTO(
                        voucher_id=existing.voucher_id,
                        decision_no=dec,
                        payment_code=clean_code,
                        paid_amount=str(amt),
                        voucher_status="已缴讫",
                        bank_channel=channel,
                    )
                raise InvariantError(f"非税收入缴款码「{clean_code}」已存在，请勿重复缴款", code="DUPLICATE_PAYMENT_CODE")

        vch_id = tx.generate_id(NonTaxPaymentVoucher)
        final_code = clean_code or f"NTX-2026-{vch_id.removeprefix('VCH-')}"
        vch = NonTaxPaymentVoucher(
            voucher_id=vch_id,
            penalty_id=pen.penalty_id,
            decision_no=dec,
            payment_code=final_code,
            paid_amount=amt,
            bank_channel=channel,
            payer_account=payer_account.strip() or "当事企业缴款账户",
            voucher_note=(
                "国库直连实缴入库已缴讫，可由非税罚款核销岗在处罚详情页核销入账。"
                if is_confirmed
                else "银行已扣划在途，暂不可核销；请先在处罚详情页执行「登记非税待对账挂起」，待国库清算完成后经「对外公开服务台 -> 财政非税行政罚款电子缴款」凭原决定书编号、同一缴款码及原金额选择「财政非税国库直连渠道」确认已缴讫，再返回本岗核销。"
            ),
            paid_at=now,
            status="PAID_CONFIRMED" if is_confirmed else "PENDING_CLEARING",
        )
        tx.add(vch)
        tx.emit_service_call(
            NonTaxPaymentApi,
            "register_payment_voucher",
            params={
                "voucher_id": vch.voucher_id,
                "decision_no": dec,
                "payment_code": final_code,
                "paid_amount": str(amt),
                "voucher_status": ext_status,
                "bank_channel": channel,
                "idem_key": f"VCH-REG-{vch.voucher_id}",
            },
            idempotency_key=f"VCH-REG-{vch.voucher_id}",
            dead_letter_role="LegalSupervisionRole",
        )
        return NonTaxPaymentReceiptDTO(
            voucher_id=vch.voucher_id,
            decision_no=dec,
            payment_code=final_code,
            paid_amount=str(amt),
            voucher_status=ext_status,
            bank_channel=channel,
        )


__all__ = [
    "DEFAULT_REGISTRY_AUTHORITY",
    "USCC_ALPHABET",
    "USCC_WEIGHTS",
    "USCC_VALID_DEPT_CODES",
    "compute_uscc_check_digit",
    "validate_cn_uscc",
    "require_valid_cn_uscc",
    "generate_cn_uscc",
    "cn_aic_samr",
    "NonTaxVoucherResult",
    "NonTaxPaymentReceiptDTO",
    "SamrAttestationStandingDTO",
    "ShareholderContributionInput",
    "IdentityVerifyReceipt",
    "LegalReviewReceipt",
    "CreditRepairReviewReceipt",
    "ElectronicLicenseApi",
    "NonTaxPaymentApi",
    "LegalRepTerminal",
    "EnterpriseApplicantTerminal",
    "EnterpriseSubject",
    "RegistrationApplication",
    "ShareholderRecord",
    "RegistrationArchive",
    "AnnualReport",
    "AbnormalDirectoryRecord",
    "BlacklistRecord",
    "AdministrativePenalty",
    "NonTaxPaymentVoucher",
    "FineSettlementLedger",
    "SamrIdentityVerifyWorkItem",
    "SamrLegalReviewWorkItem",
    "SamrCreditRepairWorkItem",
    "RegistrationIntakeRole",
    "RegistrationApprovalRole",
    "CreditSupervisionRole",
    "EnforcementOfficerRole",
    "FineSettlementRole",
    "LegalSupervisionRole",
    "SamrRegistryService",
    "StdAttestationRegistryService",
    "PublicCreditPortal",
]
