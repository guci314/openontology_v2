"""政府财政专项资金申报、评审与国库拨付治理（纯业务领域模型 · Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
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

DEFAULT_AGENCY_ORG = "市财政专项资金管理中心"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _pack_sealed_envelope(proj_id: str, submitter_org: str, quote: Decimal) -> str:
    return f"SEALED::{proj_id}::{submitter_org}::{_q2(quote):.2f}"


def _hash_opening_token(proj_id: str, token: str) -> str:
    return hashlib.sha256(f"{proj_id}::{token}".encode("utf-8")).hexdigest()


def _next_version_no(current: str) -> str:
    num_str = str(current or "V1").removeprefix("V")
    cur_num = int(num_str) if num_str.isdigit() else 1
    return f"V{cur_num + 1}"


def _unpack_sealed_envelope(payload: str | None) -> tuple[str, str, Decimal]:
    if not payload or not payload.startswith("SEALED::"):
        raise InvariantError("密封申报信封已解封或数据缺失", code="SEALED_ENVELOPE_EMPTY")
    parts = payload.split("::", 3)
    if len(parts) != 4:
        raise InvariantError("密封申报信封格式损坏", code="SEALED_ENVELOPE_CORRUPT")
    return parts[1], parts[2], _q2(Decimal(parts[3]))


fiscal_grant = Ontology(
    "fiscal_grant",
    description="政府财政专项资金评审与国库拨付管理",
)


# =====================================================================
# 0. 结构化只读查询值对象（确保界面结果表格纯中文列名）
# =====================================================================
class DrawnExpertItem(Value):
    """抽取到的独立评审专家名册条目。"""

    expert_code: str = field(description="专家编号")
    expert_name: str = field(description="专家姓名")
    specialty: str = field(description="专业领域")
    expert_actor_id: str = field(default="", description="专家实名终端账号")


class ExpertDrawResult(Value):
    """独立评审专家抽取结果。"""

    specialty: str = field(description="评审专业类别")
    requested_count: int = field(description="拟抽取人数")
    experts: list[DrawnExpertItem] = field(default_factory=list, description="抽取专家名册")


# =====================================================================
# 1. 外部确定性系统接口（由系统接线层绑定，领域层保持纯声明）
# =====================================================================
class TreasuryPaymentApi(ServiceInterface):
    """国库集中支付系统接口：发送国库拨付指令并登记违规资金追缴入库。"""

    @op(readonly=False, description="发送国库集中支付指令")
    def send_payment(
        self,
        payment_id: Annotated[str, field(description="支付指令编号")],
        proj_id: Annotated[str, field(description="财政项目编号")],
        payee: Annotated[str, field(description="收款单位名称")],
        payee_account: Annotated[str, field(description="收款财政专户")],
        amount: Annotated[Decimal, field(description="本次支付金额（元）")],
        batch_no: Annotated[str, field(description="支付批次号")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记违规资金追缴入库")
    def record_recovery(
        self,
        case_id: Annotated[str, field(description="追缴案件编号")],
        proj_id: Annotated[str, field(description="财政项目编号")],
        decision_no: Annotated[str, field(description="审计或处罚决定书编号")],
        bank_receipt_no: Annotated[str, field(description="银行退缴回单号")],
        amount: Annotated[Decimal, field(description="追缴入库金额（元）")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...


class ExpertPoolApi(ServiceInterface):
    """专家库管理系统接口：按专业类别与法定人数抽取独立评审专家。"""

    @op(readonly=True, description="抽取独立评审专家")
    def draw_experts(
        self,
        specialty: Annotated[str, field(description="评审专业类别")],
        count: Annotated[int, field(description="拟抽取人数")],
    ) -> ExpertDrawResult: ...


class GovPortalApi(ServiceInterface):
    """政府门户公示平台接口：公开发布专项资金批复、结项与追缴公示。"""

    @op(readonly=False, description="发布政府门户财政公示")
    def publish_notice(
        self,
        proj_id: Annotated[str, field(description="财政项目编号")],
        kind: Annotated[str, field(description="公示类别")],
        title: Annotated[str, field(description="项目名称")],
        applicant_org: Annotated[str, field(description="申报单位")],
        amount: Annotated[Decimal, field(description="公示金额（元）")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（机构收件箱与零信任对手方）
# =====================================================================
class ExpertTerminal(AgentInterface):
    """评审专家终端：接收实名回避声明待办并提交利害关系自查回执。"""

    @skill()
    def declare_recusal(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """评审专家本人签报实名回避声明。"""
        ...


class ApplicantTerminal(AgentInterface):
    """申报单位经办人终端：仅接收受理、批复、拨付与追缴结果通知，物理隔离内部财政账套。"""

    @skill()
    def notify_grant_event(self, proj_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部申报单位发送专项资金受理、批复或拨付通知。"""
        ...


fiscal_grant.use(TreasuryPaymentApi)
fiscal_grant.use(ExpertPoolApi)
fiscal_grant.use(GovPortalApi)
fiscal_grant.use(ExpertTerminal, trust="organ")
fiscal_grant.use(ApplicantTerminal, trust="counterparty")


# =====================================================================
# 3. 结构化回执值对象（用于收件箱协作表单）
# =====================================================================
class RecusalDeclarationReceipt(Value):
    """评审专家实名回避声明回执。"""

    declared_clear: bool = field(default=True, description="本人确认与申报单位无利害关系")
    relation_hit: bool = field(default=False, description="是否命中亲属、任职、控股等应回避情形")
    relation_note: str = field(default="经自查与申报单位无应回避利害关系", description="回避自查说明")


class PaymentReviewReceipt(Value):
    """国库支付复核办理回执。"""

    approved: bool = field(default=True, description="复核是否同意拨付")
    bank_receipt_no: str = field(default="", description="核对通过的预算凭证或回单编号")
    review_note: str = field(default="已核对批复预算、发票凭证与收款专户，符合国库拨付条件", description="复核意见说明")


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 台账 / 协作待办）
# =====================================================================
@fiscal_grant.entity(kind="master")
class GrantPolicy(Entity):
    """财政专项资金政策参数：锁定评审专家法定下限、单笔拨付上限与配套比例红线。"""

    policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="政策编号")
    name: str = field(description="政策名称")
    min_experts: int = field(default=5, description="专家法定人数下限·不少于5人单数")
    max_single_payment: Decimal = field(default=Decimal("5000000.00"), description="单笔拨付上限·元")
    matching_ratio: Decimal = field(default=Decimal("0.3000"), description="配套占总投资比例·如0.30")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "EFFECTIVE", "RETIRED"),
        choice_labels={"DRAFT": "草稿", "EFFECTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    retired_at: datetime | None = field(default=None, nullable=True, description="废止时间")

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


@fiscal_grant.entity(kind="master")
class TenderProject(Entity):
    """财政专项资金立项项目主档：承载从申报受理、专家评审、批复公示到分期拨付结项全周期。"""

    proj_id: str = field(primary_key=True, auto_generate=True, id_prefix="PRJ-", description="项目编号")
    policy_id: Ref[GrantPolicy] = field(index=True, description="适用专项政策")
    applicant_org: str = field(description="申报单位名称")
    payee_account: str = field(default="", description="收款财政专户")
    title: str = field(description="项目名称")
    requested_amount: Decimal = field(default=_ZERO, description="申请财政资金（元）")
    matching_amount: Decimal = field(default=_ZERO, description="单位自筹或地方配套资金（元）")
    approved_amount: Decimal = field(default=_ZERO, description="批复财政总额（元）")
    paid_amount: Decimal = field(default=_ZERO, description="累计已拨付金额（元）")
    frozen_amount: Decimal = field(default=_ZERO, description="当前绩效冻结金额（元）")
    version_no: str = field(default="V1", description="额度版本号")
    carryover_year: str = field(default="", description="跨期结转年度说明")
    opening_auth_status: str = field(
        default="UNAUTHORIZED",
        choices=("UNAUTHORIZED", "AUTHORIZED", "CONSUMED"),
        choice_labels={
            "UNAUTHORIZED": "未获监标授权",
            "AUTHORIZED": "已获双人监标授权",
            "CONSUMED": "已完成双人解封",
        },
        description="暗标双人监标授权状态",
    )
    opening_authorized_by: str = field(default="", description="合规监标授权人")
    opening_auth_hash: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="双人监标开标口令摘要（强制脱敏）",
    )
    suspended_from_status: str | None = field(
        default=None,
        nullable=True,
        choice_labels={
            "APPROVED": "已批复",
            "PUBLISHED": "已公示",
            "PAYING": "拨付中",
            "FROZEN": "绩效冻结",
        },
        description="暂停前项目阶段",
    )
    suspend_reason: str = field(default="", description="异议或合规暂停说明")
    published_at: datetime | None = field(default=None, nullable=True, description="批复公示时间")
    status: str = field(
        default="SUBMITTED",
        choices=(
            "SUBMITTED",
            "ACCEPTED",
            "REVIEWING",
            "APPROVED",
            "PUBLISHED",
            "SUSPENDED",
            "FROZEN",
            "PAYING",
            "CLOSED",
            "REJECTED",
            "CANCELLED",
        ),
        choice_labels={
            "SUBMITTED": "已提交",
            "ACCEPTED": "已受理",
            "REVIEWING": "评审中",
            "APPROVED": "已批复",
            "PUBLISHED": "已公示",
            "SUSPENDED": "异议或合规暂停",
            "FROZEN": "绩效冻结",
            "PAYING": "拨付中",
            "CLOSED": "已结项",
            "REJECTED": "不予受理",
            "CANCELLED": "已流标取消",
        },
        description="项目状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SUBMITTED": ("ACCEPTED", "REJECTED"),
        "ACCEPTED": ("REVIEWING", "CANCELLED"),
        "REVIEWING": ("APPROVED", "CANCELLED"),
        "APPROVED": ("PUBLISHED", "SUSPENDED", "CANCELLED"),
        "PUBLISHED": ("PAYING", "SUSPENDED", "FROZEN", "CANCELLED"),
        "SUSPENDED": ("APPROVED", "PUBLISHED", "PAYING", "CANCELLED"),
        "FROZEN": ("PUBLISHED", "PAYING", "SUSPENDED", "CANCELLED"),
        "PAYING": ("FROZEN", "SUSPENDED", "CLOSED"),
        "CLOSED": (),
        "REJECTED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SUBMITTED": "已提交",
        "ACCEPTED": "已受理",
        "REVIEWING": "评审中",
        "APPROVED": "已批复",
        "PUBLISHED": "已公示",
        "SUSPENDED": "异议或合规暂停",
        "FROZEN": "绩效冻结",
        "PAYING": "拨付中",
        "CLOSED": "已结项",
        "REJECTED": "不予受理",
        "CANCELLED": "已流标取消",
    }


@fiscal_grant.entity(kind="document")
class SealedBid(Entity):
    """密封申报暗标信封：解封前按机构行级隔离且密文强制脱敏，解封后销毁密文。"""

    bid_id: str = field(primary_key=True, auto_generate=True, id_prefix="SB-", description="密封件编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    agency_org: str = field(default=DEFAULT_AGENCY_ORG, rls_tag=True, description="财政管理机构")
    sealed_payload: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="加密密封申报载荷（解封前强制脱敏隐藏）",
    )
    status: str = field(
        default="SEALED",
        choices=("SEALED", "OPENED", "SHREDDED"),
        choice_labels={"SEALED": "已密封", "OPENED": "已解封", "SHREDDED": "已销毁"},
        description="密封状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SEALED": ("OPENED", "SHREDDED"),
        "OPENED": ("SHREDDED",),
        "SHREDDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SEALED": "已密封",
        "OPENED": "已解封",
        "SHREDDED": "已销毁",
    }


@fiscal_grant.entity(kind="document")
class OpenedBid(Entity):
    """开标后公开申报方案记录：仅在双人令牌原子解封后生成。"""

    opened_id: str = field(primary_key=True, auto_generate=True, id_prefix="OB-", description="开标记录编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    sealed_bid_id: Ref[SealedBid] = field(index=True, description="来源密封件")
    submitter_org: str = field(description="申报或承建单位")
    quote_amount: Decimal = field(default=_ZERO, description="申报预算报价（元）")
    opened_at: datetime | None = field(default=None, nullable=True, description="原子解封时间")


@fiscal_grant.entity(kind="document")
class ExpertAssignment(Entity):
    """评审专家抽取与在岗名册：记录专家邀请、确认、拒单、利害回避与替补改派全轨迹。"""

    assignment_id: str = field(primary_key=True, auto_generate=True, id_prefix="EA-", description="专家抽取编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    expert_id: str = field(description="评审专家编号或姓名")
    expert_actor_id: str = field(default="", index=True, description="专家实名终端账号")
    specialty: str = field(default="财政资金评审", description="专家专业领域")
    note: str = field(default="", description="抽取或回避留痕说明")
    status: str = field(
        default="INVITED",
        choices=("INVITED", "ACCEPTED", "DECLINED", "RECUSED", "REASSIGNED"),
        choice_labels={
            "INVITED": "已邀请",
            "ACCEPTED": "已确认参评",
            "DECLINED": "已拒单",
            "RECUSED": "利害回避退席",
            "REASSIGNED": "已替补改派",
        },
        description="在岗状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "INVITED": ("ACCEPTED", "DECLINED"),
        "ACCEPTED": ("RECUSED", "REASSIGNED"),
        "DECLINED": ("REASSIGNED",),
        "RECUSED": ("REASSIGNED",),
        "REASSIGNED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "INVITED": "已邀请",
        "ACCEPTED": "已确认参评",
        "DECLINED": "已拒单",
        "RECUSED": "利害回避退席",
        "REASSIGNED": "已替补改派",
    }


@fiscal_grant.entity(kind="document")
class ExpertScore(Entity):
    """专家评审评分记录：入账前强制核验在岗名册与已办结无利害回避声明。"""

    score_id: str = field(primary_key=True, auto_generate=True, id_prefix="SC-", description="评分编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    expert_id: str = field(description="评审专家编号或姓名")
    score: Decimal = field(default=_ZERO, description="评审得分（0-100分）")
    comment: str = field(default="", description="专家评审意见")
    recused: bool = field(default=False, description="是否触发回避")
    valid: bool = field(default=True, description="是否计入有效票")
    status: str = field(
        default="SUBMITTED",
        choices=("SUBMITTED", "VOIDED"),
        choice_labels={"SUBMITTED": "有效已提交", "VOIDED": "已作废"},
        description="评分状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SUBMITTED": ("VOIDED",),
        "VOIDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SUBMITTED": "有效已提交",
        "VOIDED": "已作废",
    }


@fiscal_grant.entity(kind="document")
class PaymentInstruction(Entity):
    """国库支付指令单：承载制单与复核分离审批，复核通过后方外发国库集中支付系统。"""

    payment_id: str = field(primary_key=True, auto_generate=True, id_prefix="PAY-", description="支付指令编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    payee: str = field(description="收款单位名称")
    payee_account: str = field(description="收款财政专户")
    amount: Decimal = field(default=_ZERO, description="本次拨付金额（元）")
    batch_no: str = field(description="支付批次号")
    invoice_no: str = field(description="合同发票或验收凭证号")
    maker_actor_id: str = field(default="", description="制单经办人账号")
    reviewer_actor_id: str = field(default="", description="复核审批人账号")
    reject_reason: str = field(default="", description="退回理由")
    created_at: datetime | None = field(default=None, nullable=True, description="制单时间")
    confirmed_at: datetime | None = field(default=None, nullable=True, description="复核确认时间")
    status: str = field(
        default="PENDING_REVIEW",
        choices=("PENDING_REVIEW", "CONFIRMED", "REJECTED"),
        choice_labels={"PENDING_REVIEW": "待复核", "CONFIRMED": "已复核拨付", "REJECTED": "已退回"},
        description="指令状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_REVIEW": ("CONFIRMED", "REJECTED"),
        "CONFIRMED": (),
        "REJECTED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_REVIEW": "待复核",
        "CONFIRMED": "已复核拨付",
        "REJECTED": "已退回",
    }


@fiscal_grant.entity(kind="ledger")
class BudgetLedger(Entity):
    """预算额度与国库拨付台账：只增不改，按项目单调递增版本号守护资金守恒。"""

    ledger_id: str = field(primary_key=True, auto_generate=True, id_prefix="LG-", description="台账编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    entry_type: str = field(
        choices=("ALLOC", "PAY", "FREEZE", "UNFREEZE", "RECOVER", "RELEASE"),
        choice_labels={
            "ALLOC": "预算批复",
            "PAY": "国库拨付",
            "FREEZE": "绩效冻结",
            "UNFREEZE": "绩效解冻",
            "RECOVER": "违规追缴",
            "RELEASE": "流标释放",
        },
        description="台账业务类型",
    )
    amount: Decimal = field(default=_ZERO, description="变动金额（元）")
    version_no: str = field(default="V1", description="额度版本号")
    ref_no: str = field(default="", description="关联凭证编号")
    note: str = field(default="", description="记账摘要")
    created_at: datetime | None = field(default=None, nullable=True, description="记账时间")


@fiscal_grant.entity(kind="document")
class RecoveryCase(Entity):
    """违规资金追缴案件：绑定唯一审计或处罚决定书，未追缴完结前阻断项目新增拨付。"""

    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="RCV-", description="追缴案件编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    decision_no: str = field(description="审计或财政处罚决定书编号")
    target_amount: Decimal = field(default=_ZERO, description="应追缴总金额（元）")
    recovered_amount: Decimal = field(default=_ZERO, description="累计已追缴金额（元）")
    bank_receipt_no: str = field(default="", description="最近一笔银行退缴回单号")
    reason: str = field(default="", description="违规事实与追缴依据")
    status: str = field(
        default="RECOVERING",
        choices=("RECOVERING", "RECOVERED"),
        choice_labels={"RECOVERING": "追缴执行中", "RECOVERED": "已全额追缴回库"},
        description="追缴状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "RECOVERING": ("RECOVERED",),
        "RECOVERED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "RECOVERING": "追缴执行中",
        "RECOVERED": "已全额追缴回库",
    }


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@fiscal_grant.entity
class ExpertRecusalWorkItem(WorkItem):
    """专家实名回避声明待办：定向投递至评审专家本人终端收件箱，核销无利害关系后解锁打分。"""

    __result_model__ = RecusalDeclarationReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="REC-", description="回避声明工单号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    expert_name: str = field(default="", description="评审专家")
    project_title: str = field(default="", description="所属项目名称")
    expert_id: str = field(description="评审专家编号或姓名")
    declared_clear: bool = field(default=False, description="已核验无利害关系")
    relation_hit: bool = field(default=False, description="命中应回避利害关系")
    relation_note: str = field(default="", description="回避核查结论")


@fiscal_grant.entity
class PaymentReviewWorkItem(WorkItem):
    """国库支付复核待办：制单提交后自动交接至国库支付复核岗，复核或退回后自动销项。"""

    __result_model__ = PaymentReviewReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="PRW-", description="支付复核工单号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属项目")
    payment_id: Ref[PaymentInstruction] = field(index=True, description="关联支付指令")
    project_title: str = field(default="", description="所属项目名称")
    payee_name: str = field(default="", description="收款单位名称")
    amount: Decimal = field(default=_ZERO, description="待复核金额（元）")


# =====================================================================
# 6. 领域共用辅助校验函数
# =====================================================================
def _conflicted_expert_ids(ctx: ReadContext, proj_id: str) -> set[str]:
    conflicted: set[str] = set()
    for w in ctx.query(ExpertRecusalWorkItem, proj_id=proj_id):
        res = w.result_payload if isinstance(w.result_payload, dict) else {}
        if w.status == "REJECTED" or w.relation_hit or bool(res.get("relation_hit", False)):
            conflicted.add(w.expert_id)
        elif w.status == "COMPLETED" and not (w.declared_clear or bool(res.get("declared_clear", False))):
            conflicted.add(w.expert_id)
    for ea in ctx.query(ExpertAssignment, proj_id=proj_id, status="RECUSED"):
        conflicted.add(ea.expert_id)
    return conflicted


def _cleared_expert_ids(ctx: ReadContext, proj_id: str) -> set[str]:
    conflicted = _conflicted_expert_ids(ctx, proj_id)
    cleared: set[str] = set()
    for w in ctx.query(ExpertRecusalWorkItem, proj_id=proj_id):
        if w.expert_id in conflicted:
            continue
        if w.status == "COMPLETED" and w.declared_clear and not w.relation_hit:
            cleared.add(w.expert_id)
    return cleared


def _monotonic_ledger_now(tx: TxContext, proj_id: str) -> datetime:
    cur = _as_utc(tx.now)
    prev_times = [
        _as_utc(lg.created_at)
        for lg in tx.query(BudgetLedger, proj_id=proj_id)
        if lg.created_at is not None
    ]
    return max([cur, *prev_times]) if prev_times else cur


def _validate_expert_actor_binding(
    tx: TxContext,
    proj_id: str,
    expert_id: str,
    expert_actor_id: str,
) -> str:
    actor = expert_actor_id.strip()
    if not actor:
        raise InvariantError("必须绑定评审专家本人实名终端账号，严禁无实名账号登记专家", code="EXPERT_ACTOR_REQUIRED")
    if not actor.startswith("organ:expert_"):
        raise InvariantError(
            "所选账号非外部评审专家实名终端账号，严禁由内部财政岗位人员或非实名账号充当独立评审专家",
            code="EXPERT_ACTOR_NOT_EXTERNAL",
        )
    same_proj_active = [
        ea
        for ea in tx.query(ExpertAssignment, proj_id=proj_id)
        if ea.status in ("INVITED", "ACCEPTED")
    ]
    if any(ea.expert_id == expert_id for ea in same_proj_active):
        raise InvariantError(f"专家「{expert_id}」已在本项目有效邀请或在岗名单中", code="DUPLICATE_EXPERT_INVITE")
    if any(ea.expert_actor_id == actor for ea in same_proj_active):
        raise InvariantError(
            "该评审专家实名终端账号已在本项目有效名册中，严禁同一账号冒充多名专家凑足法定人数",
            code="DUPLICATE_EXPERT_ACTOR",
        )
    for ea in tx.query(ExpertAssignment):
        if ea.expert_actor_id == actor and ea.expert_id != expert_id:
            raise InvariantError(
                f"所选实名终端账号已归属专家「{ea.expert_id}」，严禁冒用并绑定给「{expert_id}」",
                code="EXPERT_IDENTITY_CONFLICT",
            )
        if ea.expert_id == expert_id and ea.expert_actor_id and ea.expert_actor_id != actor:
            raise InvariantError(
                f"专家「{expert_id}」已实名绑定固定终端账号，严禁更换为其他专家终端账号",
                code="EXPERT_IDENTITY_CONFLICT",
            )
    return actor


def _pending_payment_total(ctx: ReadContext, proj_id: str) -> Decimal:
    return _q2(
        sum(
            (_q2(pi.amount) for pi in ctx.query(PaymentInstruction, proj_id=proj_id, status="PENDING_REVIEW")),
            _ZERO,
        )
    )


def _check_matching_ratio(fiscal_amount: Decimal, matching_amount: Decimal, policy: GrantPolicy) -> None:
    total = _q2(fiscal_amount + matching_amount)
    required = total * policy.matching_ratio
    if total <= _ZERO or matching_amount < required:
        actual_pct = (matching_amount / total * Decimal("100")) if total > _ZERO else _ZERO
        req_pct = policy.matching_ratio * Decimal("100")
        raise InvariantError(
            f"项目配套资金比例为 {actual_pct:.2f}%，低于政策法定最低配套比例 {req_pct:.2f}%",
            code="MATCHING_RATIO_INSUFFICIENT",
        )


def _validate_review_quorum(ctx: ReadContext, proj: TenderProject, policy: GrantPolicy) -> None:
    conflicted = _conflicted_expert_ids(ctx, proj.proj_id)
    active_experts = {
        ea.expert_id
        for ea in ctx.query(ExpertAssignment, proj_id=proj.proj_id, status="ACCEPTED")
        if ea.expert_id not in conflicted
    }
    if len(active_experts) < policy.min_experts:
        raise InvariantError(
            f"项目 {proj.proj_id} 有效在岗评审专家仅 {len(active_experts)} 人，低于政策法定下限 {policy.min_experts} 人",
            code="EXPERT_INSUFFICIENT",
        )
    cleared_experts = active_experts & _cleared_expert_ids(ctx, proj.proj_id)
    if len(cleared_experts) < policy.min_experts:
        raise InvariantError(
            f"项目 {proj.proj_id} 已完成实名无利害回避核销的在岗专家仅 {len(cleared_experts)} 人，低于政策法定下限 {policy.min_experts} 人，禁止批复或公示",
            code="RECUSAL_QUORUM_INSUFFICIENT",
        )
    scored_experts = {
        sc.expert_id
        for sc in ctx.query(ExpertScore, proj_id=proj.proj_id, status="SUBMITTED")
        if sc.valid and not sc.recused and sc.expert_id in cleared_experts
    }
    if len(scored_experts) < policy.min_experts:
        raise InvariantError(
            f"项目 {proj.proj_id} 已出具独立有效评分的已核销在岗专家仅 {len(scored_experts)} 人，低于政策法定下限 {policy.min_experts} 人，禁止批复或公示",
            code="SCORE_QUORUM_INSUFFICIENT",
        )


# =====================================================================
# 7. 全局业务红线（@invariant）
# =====================================================================
@fiscal_grant.invariant
def inv_policy_statutory_floor(ctx: ReadContext) -> None:
    """政策法定门槛守恒：评审专家不少于5人且为单数，单笔上限大于零，配套比例合法。"""
    for pol in ctx.query(GrantPolicy):
        if pol.min_experts < 5:
            raise InvariantError("评审专家法定人数下限不得少于 5 人", code="POLICY_MIN_EXPERTS_FLOOR")
        if pol.min_experts % 2 == 0:
            raise InvariantError("评审专家法定人数下限必须为单数（5/7/9人等）", code="POLICY_EXPERTS_PARITY")
        if pol.max_single_payment <= _ZERO:
            raise InvariantError("单笔拨付上限必须大于零", code="POLICY_MAX_PAYMENT_INVALID")
        if pol.matching_ratio <= _ZERO or pol.matching_ratio >= Decimal("1.0000"):
            raise InvariantError("法定配套资金比例必须位于 0 与 1 之间", code="POLICY_MATCHING_RATIO_INVALID")


@fiscal_grant.invariant
def inv_budget_conservation(ctx: ReadContext) -> None:
    """预算额度守恒：已支付、冻结与在途待复核金额合计不得超过批复总额，台账金额必须为正且时序单调递增。"""
    for proj in ctx.query(TenderProject):
        if proj.approved_amount < _ZERO or proj.paid_amount < _ZERO or proj.frozen_amount < _ZERO:
            raise InvariantError(f"项目 {proj.proj_id} 预算或支付金额出现负数", code="BUDGET_NEGATIVE")
        pending = _pending_payment_total(ctx, proj.proj_id)
        if proj.paid_amount + proj.frozen_amount + pending > proj.approved_amount:
            raise InvariantError(
                f"项目 {proj.proj_id} 已拨付、冻结及待复核支付合计超过批复总额",
                code="BUDGET_OVERFLOW",
            )
    by_proj_ts: dict[str, list[tuple[int, datetime, str]]] = {}
    for lg in ctx.query(BudgetLedger):
        if lg.amount <= _ZERO:
            raise InvariantError(f"预算台账 {lg.ledger_id} 金额必须大于零", code="LEDGER_AMOUNT_INVALID")
        if lg.created_at is not None:
            ver_s = str(lg.version_no or "").removeprefix("V")
            if ver_s.isdigit():
                by_proj_ts.setdefault(lg.proj_id, []).append((int(ver_s), _as_utc(lg.created_at), lg.ledger_id))
    for proj_id, entries in by_proj_ts.items():
        entries.sort(key=lambda item: item[0])
        for idx in range(1, len(entries)):
            prev_ver, prev_dt, prev_id = entries[idx - 1]
            cur_ver, cur_dt, cur_id = entries[idx]
            if cur_dt < prev_dt:
                raise InvariantError(
                    f"项目 {proj_id} 台账 {cur_id}(V{cur_ver}) 记账时间早于前置台账 {prev_id}(V{prev_ver})，违背账簿时间单调递增原则",
                    code="LEDGER_TIMESTAMP_REGRESSION",
                )


@fiscal_grant.invariant
def inv_expert_minimum(ctx: ReadContext) -> None:
    """评审法定人数与有效评分守恒：处于批复或公示状态的项目必须满足专家下限且具有效评分。"""
    for proj in ctx.query(TenderProject):
        if proj.status in ("APPROVED", "PUBLISHED"):
            pol = ctx.get(GrantPolicy, proj.policy_id)
            if pol is None:
                continue
            _validate_review_quorum(ctx, proj, pol)


@fiscal_grant.invariant
def inv_matching_ratio_statutory(ctx: ReadContext) -> None:
    """法定配套资金比例红线：已受理及后续全阶段项目均须满足政策规定的配套资金比例。"""
    enforced_states = ("ACCEPTED", "REVIEWING", "APPROVED", "PUBLISHED", "PAYING", "FROZEN", "CLOSED")
    for proj in ctx.query(TenderProject):
        if proj.status in enforced_states:
            pol = ctx.get(GrantPolicy, proj.policy_id)
            if pol is None:
                continue
            base_fiscal = proj.approved_amount if proj.approved_amount > _ZERO else proj.requested_amount
            _check_matching_ratio(base_fiscal, proj.matching_amount, pol)


@fiscal_grant.invariant
def inv_payment_within_single_limit(ctx: ReadContext) -> None:
    """单笔支付上限红线：任何有效国库支付指令不得超过所属政策的法定单笔拨付上限。"""
    for pi in ctx.query(PaymentInstruction):
        if pi.status == "REJECTED":
            continue
        proj = ctx.get(TenderProject, pi.proj_id)
        if proj is None:
            continue
        pol = ctx.get(GrantPolicy, proj.policy_id)
        if pol is None:
            continue
        if pi.amount <= _ZERO or pi.amount > pol.max_single_payment:
            raise InvariantError(
                f"支付指令 {pi.payment_id} 金额 {pi.amount} 超过政策单笔拨付上限 {pol.max_single_payment}",
                code="SINGLE_LIMIT_EXCEEDED",
            )


# =====================================================================
# 8. 内部业务岗位（一线经办与二道防线合规严格职责分离）
# =====================================================================
@fiscal_grant.role
class PolicyAdminRole(Role):
    """财政业务处室政策制定岗：负责起草、调整草稿参数、发布生效与废止专项政策。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.create_policy",
        "GrantService.update_threshold",
        "GrantService.publish_policy",
        "GrantService.retire_policy",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole",)

    @sop(trigger="政策配置与发布操作指引")
    def guide(self) -> str:
        """1）创建政策草稿并设定法定专家人数下限、单笔拨付上限与配套比例；2）仅草稿期允许修订参数；3）发布生效后参数永久锁定防溯及既往，到期仅可废止。本岗位不得干预项目受理、评分或拨付。"""
        return "按序起草、核定并发布专项资金政策，严守生效后参数不可篡改红线。"


@fiscal_grant.role
class AcceptanceRole(Role):
    """财政受理初审岗：负责登记立项申请、校验政策法定配套比例并作出受理或退回决定。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.create_project",
        "GrantService.accept_project",
        "GrantService.reject_project",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ReviewOrganizerRole",)

    @sop(trigger="立项受理初审操作指引")
    def guide(self) -> str:
        """1）依据已生效政策登记申报单位立项申请、申请财政金额、配套资金与收款专户；2）初审时系统自动强制校验法定配套比例，合规即受理，不合规退回不予受理。"""
        return "严格依据生效政策受理项目并核验法定配套比例。"


@fiscal_grant.role
class ReviewOrganizerRole(Role):
    """评审组织与计票岗：负责密封申报件管理、双人会签开标、专家实名抽取、发起回避待办与合规记分。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.seal_bid",
        "GrantService.open_bids",
        "GrantService.shred_bid",
        "GrantService.invite_expert",
        "GrantService.accept_expert_invitation",
        "GrantService.decline_expert_invitation",
        "GrantService.reassign_expert",
        "GrantService.create_recusal_workitem",
        "GrantService.record_score",
        "GrantService.cancel_review",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole", "ApprovalRole", "ExpertPoolApi")

    @sop(trigger="专家评审组织与计票操作指引")
    def guide(self) -> str:
        """1）已受理项目先封装暗标信封，待合规与审计监督岗签发双人监标开标授权后，凭一致监标口令原子解封进入评审中；2）抽取并确认不少于政策法定单数下限的评审专家，绑定本人实名终端账号并定向派发回避声明（严禁跨人代签）；3）全部法定人数专家均须完成无利害核销并分别录入独立评分，严禁自审自批或擅自作废评分。"""
        return "规范组织暗标双人解封、专家实名抽取、本人回避派单与全员合规记分。"


@fiscal_grant.role
class ApprovalRole(Role):
    """批复与公示管理岗：负责核验评审法定人数与全员有效评分后批复预算、发布公示、异议暂停及结项归档。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.approve_project",
        "GrantService.publish_project",
        "GrantService.suspend_project",
        "GrantService.resume_project",
        "GrantService.close_project",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole", "TreasuryMakerRole")

    @sop(trigger="批复公示与结项归档操作指引")
    def guide(self) -> str:
        """1）核验法定单数在岗专家全员完成无利害回避核销并出具独立有效评分、配套比例合规后批复财政总额；2）对外发布批复公示；3）收到异议时暂停项目阻断拨付，核查结案后再恢复；4）确认无待复核支付、无冻结余额及无未结追缴后办理结项归档并发布结项公示。"""
        return "依法定门槛审批预算、对外公示并在拨付完毕后办理结项归档。"


@fiscal_grant.role
class TreasuryMakerRole(Role):
    """国库支付制单岗：负责核对批复额度、单笔上限、发票唯一性与收款专户后起草支付指令。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.submit_payment",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("TreasuryReviewerRole",)

    @sop(trigger="国库支付制单操作指引")
    def guide(self) -> str:
        """1）仅对已公示或拨付中且无未结追缴案件的项目提交支付指令；2）严守单笔支付上限、总额守恒、收款专户一致与发票防重红线；3）提交后自动生成复核待办交由国库复核岗审批，严禁自审自付。"""
        return "严格校验额度、单笔上限、专户与发票唯一性后制单送审。"


@fiscal_grant.role
class TreasuryReviewerRole(Role):
    """国库支付复核岗：独立复核支付指令，确认后外发国库支付或退回指令，严守支付与结项职责分离。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.confirm_payment",
        "GrantService.reject_payment",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ApprovalRole", "ComplianceRole")

    @sop(trigger="国库支付复核操作指引")
    def guide(self) -> str:
        """1）收到待办清单中的支付复核待办后，核对批复预算、发票号与收款专户；2）调用确认支付正式扣减额度并推送国库集中支付系统，或调用退回指令驳回（系统自动销项对应待办）；3）本岗位严守资金复核职责，项目结项归档交由批复与公示管理岗独立办理。"""
        return "独立履行制单复核分离职责，严守国库资金出账最后一公里。"


@fiscal_grant.role
class PerformanceRole(Role):
    """绩效核查岗：依据中期绩效核查报告冻结项目剩余额度，整改核查达标后按合规支出部分或全额解冻。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.freeze_budget",
        "GrantService.unfreeze_budget",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole", "TreasuryMakerRole")

    @sop(trigger="绩效核查冻结解锁操作指引")
    def guide(self) -> str:
        """1）依据绩效核查报告编号冻结相应预算额度，暂停后续拨付；2）跨期或整改达标后凭核查报告与整改验收结论按实解冻对应额度，未解冻余额继续保留不自动拨付。"""
        return "凭绩效报告执行冻结与按实解冻，保障财政资金使用效益。"


@fiscal_grant.role
class RecoveryRole(Role):
    """追缴执行岗：依据审计或财政处罚决定书立案追缴违规资金，并凭唯一银行回单登记回库。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.open_recovery_case",
        "GrantService.recover_funds",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole",)

    @sop(trigger="违规资金追缴操作指引")
    def guide(self) -> str:
        """1）依据唯一审计或处罚决定书编号立案追缴，立案后自动阻断该项目新增支付；2）资金退缴国库后凭唯一银行回单号登记回补额度并推送追缴公示，不得重复追缴或直接修改批复总额。"""
        return "凭唯一处罚决定书与银行回单规范执行违规资金追缴回库。"


@fiscal_grant.role
class ComplianceRole(Role):
    """合规与审计监督岗：独立履行二道防线职责，负责双人监标开标授权、核销回避回执、查处利害关系违规与作废违规评分。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "GrantService.authorize_bid_opening",
        "GrantService.apply_recusal_receipt",
        "GrantService.disqualify_expert_conflict",
        "GrantService.void_score",
        "GrantService.suspend_project",
        "GrantService.resume_project",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("RecoveryRole", "PerformanceRole")

    @sop(trigger="二道防线合规与审计监督操作指引")
    def guide(self) -> str:
        """与政策制定、受理初审、评审记分、预算批复及国库制单复核严格职责分离：1）作为独立监标人对已封装暗标项目签发双人监标开标口令授权；2）独立核销专家本人终端签报的回避声明回执；3）发现隐藏利害关系时立即剥夺专家资格、作废违规评分并触发合规暂停。严禁兼办任何一线经办、评分、批复或资金出账操作。"""
        return "独立履行二道防线监标授权、合规核验、利害回避查处与风险阻断职责。"


# =====================================================================
# 9. 核心业务服务（全中文表单参数 + Ref.where 智能选择器）
# =====================================================================
@fiscal_grant.service
class GrantService(Service):
    """财政专项资金全生命周期受控业务服务。"""

    # ---------- 政策域 ----------
    @op(readonly=False, roles=("PolicyAdminRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        name: Annotated[str, field(default="市级财政专项资金管理政策", description="政策名称")] = "市级财政专项资金管理政策",
        min_experts: Annotated[int, field(default=5, description="专家法定人数下限·不少于5人单数")] = 5,
        max_single_payment: Annotated[Decimal, field(default=Decimal("5000000.00"), description="单笔拨付上限·元")] = Decimal("5000000.00"),
        matching_ratio: Annotated[Decimal, field(default=Decimal("0.3000"), description="配套占总投资比例·如0.30")] = Decimal("0.3000"),
    ) -> dict[str, Any]:
        """创建政策草稿：初始化专项资金法定门槛参数。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("政策名称不能为空", code="POLICY_NAME_REQUIRED")
        pol = GrantPolicy(
            policy_id=tx.generate_id(GrantPolicy),
            name=clean_name,
            min_experts=min_experts,
            max_single_payment=_q2(max_single_payment),
            matching_ratio=_q4(matching_ratio),
        )
        tx.add(pol)
        return {"policy_id": pol.policy_id, "name": pol.name, "status": pol.status}

    @op(readonly=False, roles=("PolicyAdminRole", "admin"))
    def update_threshold(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(GrantPolicy, status="DRAFT"), field(description="草稿状态的专项政策")],
        min_experts: Annotated[int, field(description="专家法定人数下限·不少于5人单数")],
        max_single_payment: Annotated[Decimal, field(description="单笔拨付上限·元")],
        matching_ratio: Annotated[Decimal | None, field(default=None, description="配套占总投资比例·留空不变")] = None,
    ) -> dict[str, Any]:
        """调整政策草稿门槛：仅草稿态允许修改，生效或废止后严格锁定。"""
        pol = tx.require(GrantPolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("政策生效或废止后法定门槛已锁定，严禁篡改", code="POLICY_THRESHOLD_LOCKED")
        pol.min_experts = min_experts
        pol.max_single_payment = _q2(max_single_payment)
        if matching_ratio is not None:
            pol.matching_ratio = _q4(matching_ratio)
        return {
            "policy_id": pol.policy_id,
            "min_experts": pol.min_experts,
            "max_single_payment": str(pol.max_single_payment),
            "matching_ratio": str(pol.matching_ratio),
        }

    @op(readonly=False, roles=("PolicyAdminRole", "admin"))
    def publish_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(GrantPolicy, status="DRAFT"), field(description="待发布的草稿政策")],
    ) -> dict[str, Any]:
        """发布政策生效：锁定全部法定门槛参数供新项目适用。"""
        pol = tx.require(GrantPolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("仅草稿状态的政策可发布生效", code="POLICY_NOT_DRAFT")
        pol.status = "EFFECTIVE"
        pol.effective_from = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    @op(readonly=False, roles=("PolicyAdminRole", "admin"), requires_confirm=True)
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(GrantPolicy, status="EFFECTIVE"), field(description="待废止的生效政策")],
    ) -> dict[str, Any]:
        """废止政策：停止新项目继续引用该政策版本。"""
        pol = tx.require(GrantPolicy, policy_id)
        if pol.status != "EFFECTIVE":
            raise InvariantError("仅生效中的政策可执行废止", code="POLICY_NOT_EFFECTIVE")
        pol.status = "RETIRED"
        pol.retired_at = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    # ---------- 申报与受理域 ----------
    @op(readonly=False, roles=("AcceptanceRole", "admin"))
    def create_project(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(GrantPolicy, status="EFFECTIVE"), field(description="适用的生效专项政策")],
        applicant_org: Annotated[str, field(description="申报单位名称")],
        title: Annotated[str, field(description="申报项目名称")],
        requested_amount: Annotated[Decimal, field(description="申请财政专项资金（元）")],
        matching_amount: Annotated[Decimal, field(description="单位自筹或地方配套资金（元）")],
        payee_account: Annotated[str, field(default="", description="收款财政专户（留空默认按申报单位生成）")] = "",
    ) -> dict[str, Any]:
        """登记立项申报：关联生效政策并记录申请金额、配套资金与收款专户。"""
        pol = tx.require(GrantPolicy, policy_id)
        if pol.status != "EFFECTIVE":
            raise InvariantError("所选政策未生效或已废止，无法用于立项申报", code="POLICY_NOT_EFFECTIVE")
        org = applicant_org.strip()
        clean_title = title.strip()
        if not org or not clean_title:
            raise InvariantError("申报单位与项目名称均为必填项", code="PROJECT_INPUT_REQUIRED")
        req_amt = _q2(requested_amount)
        match_amt = _q2(matching_amount)
        if req_amt <= _ZERO:
            raise InvariantError("申请财政专项资金必须大于零", code="REQUESTED_AMOUNT_INVALID")
        if match_amt < _ZERO:
            raise InvariantError("配套资金金额不得为负数", code="MATCHING_AMOUNT_INVALID")
        acct = payee_account.strip() or f"{org}-财政专户"
        proj = TenderProject(
            proj_id=tx.generate_id(TenderProject),
            policy_id=pol.policy_id,
            applicant_org=org,
            payee_account=acct,
            title=clean_title,
            requested_amount=req_amt,
            matching_amount=match_amt,
        )
        tx.add(proj)
        return {"proj_id": proj.proj_id, "status": proj.status, "payee_account": proj.payee_account}

    @op(readonly=False, roles=("AcceptanceRole", "admin"))
    def accept_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="SUBMITTED"), field(description="待受理立项项目")],
    ) -> dict[str, Any]:
        """受理立项申请：强制校验政策法定配套资金比例后进入已受理状态。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "SUBMITTED":
            raise InvariantError("仅已提交状态的项目可执行受理初审", code="ACCEPT_STAGE_INVALID")
        pol = tx.require(GrantPolicy, proj.policy_id)
        _check_matching_ratio(proj.requested_amount, proj.matching_amount, pol)
        proj.status = "ACCEPTED"
        return {"proj_id": proj.proj_id, "status": proj.status}

    @op(readonly=False, roles=("AcceptanceRole", "admin"))
    def reject_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="SUBMITTED"), field(description="待受理立项项目")],
        reason: Annotated[str, field(default="申报材料或配套资金不符合政策要求", description="不予受理原因")] = "申报材料或配套资金不符合政策要求",
    ) -> dict[str, Any]:
        """不予受理退回：驳回不符合申报条件的立项申请。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "SUBMITTED":
            raise InvariantError("仅已提交状态的项目可作出不予受理决定", code="REJECT_STAGE_INVALID")
        if not reason.strip():
            raise InvariantError("不予受理必须填写明确理由", code="REJECT_REASON_REQUIRED")
        proj.suspend_reason = reason.strip()
        proj.status = "REJECTED"
        return {"proj_id": proj.proj_id, "status": proj.status}

    # ---------- 暗标密投与专家评审域 ----------
    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def seal_bid(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="ACCEPTED"), field(description="已受理待评审项目")],
        submitter_org: Annotated[str, field(description="申报或承建单位名称")],
        quote_amount: Annotated[Decimal, field(description="密封方案报价金额（元）")],
    ) -> dict[str, Any]:
        """封装暗标密封件：按机构隔离并脱敏保存申报方案与报价。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "ACCEPTED":
            raise InvariantError("仅已受理阶段允许封装暗标申报信封", code="SEAL_STAGE_INVALID")
        org = submitter_org.strip()
        if not org or "::" in org:
            raise InvariantError("单位名称不能为空且不得包含保留分隔符", code="SUBMITTER_ORG_INVALID")
        amt = _q2(quote_amount)
        if amt <= _ZERO:
            raise InvariantError("报价金额必须大于零", code="QUOTE_AMOUNT_INVALID")
        active_bids = tx.query(SealedBid, proj_id=proj.proj_id, status="SEALED")
        if any(_unpack_sealed_envelope(b.sealed_payload)[1] == org for b in active_bids):
            raise InvariantError(f"单位「{org}」已提交有效密封件，禁止重复封装", code="DUPLICATE_SEALED_BID")
        agency = str(tx.actor.rls_tags.get("agency_org") or DEFAULT_AGENCY_ORG)
        bid = SealedBid(
            bid_id=tx.generate_id(SealedBid),
            proj_id=proj.proj_id,
            agency_org=agency,
            sealed_payload=_pack_sealed_envelope(proj.proj_id, org, amt),
        )
        tx.add(bid)
        return {"bid_id": bid.bid_id, "status": bid.status}

    @op(readonly=False, roles=("ComplianceRole", "admin"), requires_confirm=True)
    def authorize_bid_opening(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="ACCEPTED"), field(description="已受理待开标的财政项目")],
        supervisor_token: Annotated[str, field(description="监标人设定的双人开标口令·不少于8位")],
    ) -> dict[str, Any]:
        """签发双人监标开标授权：由二道防线合规岗独立核发一次性开标口令摘要。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "ACCEPTED":
            raise InvariantError("仅已受理阶段的项目可签发双人监标开标授权", code="OPEN_AUTH_STAGE_INVALID")
        sealed_bids = tx.query(SealedBid, proj_id=proj.proj_id, status="SEALED")
        if not sealed_bids:
            raise InvariantError("该项目尚无已密封申报信封，请先完成暗标封装后再签发监标授权", code="NO_SEALED_BIDS")
        tok = supervisor_token.strip()
        if len(tok) < 8:
            raise InvariantError("监标开标口令长度不得少于 8 位，严禁使用空口令或弱口令", code="SUPERVISOR_TOKEN_WEAK")
        proj.opening_auth_hash = _hash_opening_token(proj.proj_id, tok)
        proj.opening_authorized_by = tx.actor.actor_id
        proj.opening_auth_status = "AUTHORIZED"
        return {
            "proj_id": proj.proj_id,
            "opening_auth_status": "已获双人监标授权",
            "有效密封件数": len(sealed_bids),
        }

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def open_bids(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="ACCEPTED"), field(description="待解封开标的已受理项目")],
        dual_token: Annotated[str, field(description="双人会签监标开标口令")],
    ) -> dict[str, Any]:
        """原子解封暗标：核验合规监标授权口令一致后生成公开开标记录、销毁密文并转入评审中。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "ACCEPTED":
            raise InvariantError("仅已受理状态的项目可执行原子解封进入评审", code="OPEN_STAGE_INVALID")
        tok = dual_token.strip()
        if not tok:
            raise InvariantError("缺少双人会签监标开标口令，禁止解封暗标", code="DUAL_TOKEN_REQUIRED")
        if proj.opening_auth_status != "AUTHORIZED" or not proj.opening_auth_hash:
            raise InvariantError(
                "该项目尚未经合规与审计监督岗签发双人监标开标授权，严禁评审组织岗单人私自解封暗标",
                code="DUAL_AUTH_NOT_GRANTED",
            )
        if tx.actor.role != "admin" and proj.opening_authorized_by == tx.actor.actor_id:
            raise InvariantError(
                "合规监标授权人与暗标解封操作人不得为同一人，必须严格落实双人现场会签",
                code="DUAL_OPEN_SAME_ACTOR",
            )
        expected_hash = _hash_opening_token(proj.proj_id, tok)
        if not hmac.compare_digest(proj.opening_auth_hash, expected_hash):
            raise InvariantError(
                "双人会签监标开标口令核验失败，与合规监标岗签发的有效口令不一致，严禁解封暗标",
                code="DUAL_TOKEN_INVALID",
            )
        sealed_bids = tx.query(SealedBid, proj_id=proj.proj_id, status="SEALED")
        if not sealed_bids:
            raise InvariantError("该项目尚无已密封申报信封，无法执行开标解封", code="NO_SEALED_BIDS")
        opened_ids: list[str] = []
        for bid in sealed_bids:
            _, org, quote = _unpack_sealed_envelope(bid.sealed_payload)
            ob = OpenedBid(
                opened_id=tx.generate_id(OpenedBid),
                proj_id=proj.proj_id,
                sealed_bid_id=bid.bid_id,
                submitter_org=org,
                quote_amount=quote,
                opened_at=_as_utc(tx.now),
            )
            tx.add(ob)
            bid.status = "OPENED"
            bid.sealed_payload = None
            opened_ids.append(ob.opened_id)
        proj.opening_auth_hash = None
        proj.opening_auth_status = "CONSUMED"
        proj.status = "REVIEWING"
        return {"proj_id": proj.proj_id, "已解封开标记录": opened_ids, "status": proj.status}

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"), requires_confirm=True)
    def shred_bid(
        self,
        tx: TxContext,
        *,
        bid_id: Annotated[Ref[SealedBid], field(description="待销毁的密封件")],
    ) -> dict[str, Any]:
        """销毁密封件：永久清除密文并标记为已销毁。"""
        bid = tx.require(SealedBid, bid_id)
        if bid.status == "SHREDDED":
            raise InvariantError("该密封件已处于销毁终态", code="SHRED_ALREADY_DONE")
        bid.sealed_payload = None
        bid.status = "SHREDDED"
        return {"bid_id": bid.bid_id, "status": bid.status}

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def invite_expert(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="所属财政项目")],
        expert_id: Annotated[str, field(description="评审专家编号或姓名")],
        expert_actor_id: Annotated[str, field(description="专家本人实名终端账号")],
        specialty: Annotated[str, field(default="财政资金评审", description="专家专业领域")] = "财政资金评审",
    ) -> dict[str, Any]:
        """抽取并邀请评审专家：绑定专家本人实名终端账号并登记在岗名册。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("ACCEPTED", "REVIEWING", "SUSPENDED"):
            raise InvariantError("仅已受理、评审中或暂停补抽阶段允许邀请专家", code="INVITE_STAGE_INVALID")
        exp = expert_id.strip()
        if not exp:
            raise InvariantError("评审专家编号或姓名不能为空", code="EXPERT_ID_REQUIRED")
        bound_actor = _validate_expert_actor_binding(tx, proj.proj_id, exp, expert_actor_id)
        ea = ExpertAssignment(
            assignment_id=tx.generate_id(ExpertAssignment),
            proj_id=proj.proj_id,
            expert_id=exp,
            expert_actor_id=bound_actor,
            specialty=specialty.strip() or "财政资金评审",
            note="从专家库实名抽取邀请",
        )
        tx.add(ea)
        return {
            "assignment_id": ea.assignment_id,
            "expert_id": ea.expert_id,
            "expert_actor_id": ea.expert_actor_id,
            "status": ea.status,
        }

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def accept_expert_invitation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="INVITED"), field(description="已邀请的专家抽取记录")],
    ) -> dict[str, Any]:
        """确认专家参评：将已邀请专家登记为已确认参评在岗状态。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "INVITED":
            raise InvariantError("仅已邀请状态的专家记录可登记确认参评", code="ACCEPT_NOT_INVITED")
        ea.status = "ACCEPTED"
        ea.note = "专家已确认参评"
        return {"assignment_id": ea.assignment_id, "status": ea.status}

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def decline_expert_invitation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="INVITED"), field(description="已邀请的专家抽取记录")],
        reason: Annotated[str, field(description="专家拒单说明")],
    ) -> dict[str, Any]:
        """登记专家拒单：留痕拒单理由以备补抽替补。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "INVITED":
            raise InvariantError("仅已邀请状态的专家记录可登记拒单", code="DECLINE_NOT_INVITED")
        if not reason.strip():
            raise InvariantError("专家拒单必须填写理由", code="DECLINE_REASON_REQUIRED")
        ea.status = "DECLINED"
        ea.note = f"拒单：{reason.strip()}"
        return {"assignment_id": ea.assignment_id, "status": ea.status}

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def reassign_expert(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[ExpertAssignment], field(description="需改派的原专家记录")],
        new_expert_id: Annotated[str, field(description="替补评审专家编号或姓名")],
        new_expert_actor_id: Annotated[str, field(description="替补专家本人实名终端账号")],
        reason: Annotated[str, field(description="替补改派原因")],
    ) -> dict[str, Any]:
        """替补改派专家：保留原记录留痕、作废原专家在途评分并向替补专家发出实名新邀请。"""
        old = tx.require(ExpertAssignment, assignment_id)
        proj = tx.require(TenderProject, old.proj_id)
        if proj.status not in ("ACCEPTED", "REVIEWING", "SUSPENDED"):
            raise InvariantError("当前项目阶段不支持改派评审专家", code="REASSIGN_STAGE_INVALID")
        if old.status not in ("ACCEPTED", "DECLINED", "RECUSED"):
            raise InvariantError("仅已确认、已拒单或利害回避记录可替补改派", code="REASSIGN_STATE_INVALID")
        new_exp = new_expert_id.strip()
        if not new_exp or new_exp == old.expert_id:
            raise InvariantError("替补专家不能为空且不得与原专家相同", code="REASSIGN_EXPERT_INVALID")
        if not reason.strip():
            raise InvariantError("替补改派必须填写留痕原因", code="REASSIGN_REASON_REQUIRED")
        bound_actor = _validate_expert_actor_binding(tx, old.proj_id, new_exp, new_expert_actor_id)
        if old.expert_actor_id and bound_actor == old.expert_actor_id:
            raise InvariantError("替补专家实名终端账号不得与原专家相同", code="REASSIGN_EXPERT_INVALID")
        old.status = "REASSIGNED"
        old.note = f"{old.note}；已改派给「{new_exp}」：{reason.strip()}".strip("；")
        for sc in tx.query(ExpertScore, proj_id=old.proj_id, expert_id=old.expert_id, status="SUBMITTED"):
            sc.status = "VOIDED"
            sc.valid = False
        sub = ExpertAssignment(
            assignment_id=tx.generate_id(ExpertAssignment),
            proj_id=old.proj_id,
            expert_id=new_exp,
            expert_actor_id=bound_actor,
            specialty=old.specialty,
            note=f"替补「{old.expert_id}」：{reason.strip()}",
        )
        tx.add(sub)
        return {
            "原专家抽取编号": old.assignment_id,
            "替补专家抽取编号": sub.assignment_id,
            "替补评审专家": sub.expert_id,
            "替补专家实名账号": sub.expert_actor_id,
            "status": sub.status,
        }

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def create_recusal_workitem(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="ACCEPTED"), field(description="已确认参评的专家抽取记录")],
        assignee_actor_id: Annotated[str, field(description="专家本人实名终端账号")],
    ) -> dict[str, Any]:
        """派发实名回避声明待办：校验本人实名账号一致后定向投递至专家终端收件箱。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "ACCEPTED":
            raise InvariantError("仅已确认参评的在岗专家方可发起回避声明", code="EXPERT_NOT_ACCEPTED")
        proj = tx.require(TenderProject, ea.proj_id)
        if proj.status not in ("ACCEPTED", "REVIEWING", "SUSPENDED"):
            raise InvariantError("当前项目阶段不支持发起回避声明", code="RECUSAL_STAGE_INVALID")
        assignee = assignee_actor_id.strip()
        if not assignee:
            raise InvariantError("必须指定评审专家本人终端账号，禁止无主广播派发", code="EXPERT_ASSIGNEE_REQUIRED")
        if ea.expert_actor_id and assignee != ea.expert_actor_id:
            raise InvariantError(
                f"实名回避声明必须定向派发给专家「{ea.expert_id}」本人实名终端账号，严禁跨人指派给其他专家代签",
                code="EXPERT_ACTOR_MISMATCH",
            )
        existing = [
            w
            for w in tx.query(ExpertRecusalWorkItem, proj_id=proj.proj_id, expert_id=ea.expert_id)
            if w.status in ("OPEN", "IN_PROGRESS", "COMPLETED")
        ]
        if existing:
            raise InvariantError(f"专家「{ea.expert_id}」已存在有效回避声明待办，请勿重复派发", code="DUPLICATE_RECUSAL_WORKITEM")
        wi = ExpertRecusalWorkItem(
            item_id=tx.generate_id(ExpertRecusalWorkItem),
            proj_id=proj.proj_id,
            expert_name=ea.expert_id,
            project_title=proj.title,
            expert_id=ea.expert_id,
            from_role=tx.actor.role,
            to_target="ExpertTerminal",
            reply_role="ComplianceRole",
            assignee_actor_id=assignee,
            operation="declare_recusal",
            summary=f"【回避声明】项目「{proj.title}」({proj.proj_id}) · 请专家「{ea.expert_id}」本人签报利害关系声明",
            payload={
                "项目编号": proj.proj_id,
                "项目名称": proj.title,
                "申报单位": proj.applicant_org,
                "评审专家": ea.expert_id,
                "专业领域": ea.specialty,
            },
        )
        tx.add(wi)
        return {"item_id": wi.item_id, "评审专家": ea.expert_id, "指派终端": "评审专家终端"}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def apply_recusal_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[ExpertRecusalWorkItem], field(description="已办结的专家回避声明待办")],
    ) -> dict[str, Any]:
        """核销回避声明回执：由二道防线合规岗核验本人签报后写回结论，命中利害关系自动退席。"""
        wi = tx.require(ExpertRecusalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("专家回避声明尚未办结，无法核销回执", code="RECUSAL_NOT_COMPLETED")
        matched_eas = tx.query(ExpertAssignment, proj_id=wi.proj_id, expert_id=wi.expert_id)
        expected_actor = next((ea.expert_actor_id for ea in matched_eas if ea.expert_actor_id), "") or wi.assignee_actor_id
        if wi.claimed_by and expected_actor and wi.claimed_by != expected_actor:
            raise InvariantError(
                f"回避声明实际签报人与专家「{wi.expert_id}」本人实名终端账号不一致，严禁核销跨人代签回执",
                code="EXPERT_SIGNER_MISMATCH",
            )
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        hit = wi.status == "REJECTED" or bool(res.get("relation_hit", False)) or not bool(res.get("declared_clear", True))
        if hit:
            wi.declared_clear = False
            wi.relation_hit = True
            wi.relation_note = str(wi.resolution or res.get("relation_note") or "专家声明存在利害关系或拒签回避声明，已剥夺评审资格")
            for ea in tx.query(ExpertAssignment, proj_id=wi.proj_id, expert_id=wi.expert_id, status="ACCEPTED"):
                ea.status = "RECUSED"
                ea.note = f"【利害回避退席】{wi.relation_note}"
            for sc in tx.query(ExpertScore, proj_id=wi.proj_id, expert_id=wi.expert_id, status="SUBMITTED"):
                sc.recused = True
                sc.valid = False
                sc.status = "VOIDED"
            self._auto_suspend_if_quorum_broken(tx, wi.proj_id, f"专家「{wi.expert_id}」触发利害回避导致评审人数不足或有效评分不足")
        else:
            wi.declared_clear = True
            wi.relation_hit = False
            wi.relation_note = str(res.get("relation_note") or wi.resolution or "经本人签报确认无利害关系")
        return {
            "item_id": wi.item_id,
            "declared_clear": wi.declared_clear,
            "relation_hit": wi.relation_hit,
            "relation_note": wi.relation_note,
        }

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"))
    def record_score(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="评审中或暂停补抽项目")],
        expert_id: Annotated[str, field(description="参评评审专家编号或姓名")],
        score: Annotated[Decimal, field(description="评审得分·0至100分")],
        comment: Annotated[str, field(default="项目方案可行，预算编制合理", description="专家评审意见")] = "项目方案可行，预算编制合理",
    ) -> dict[str, Any]:
        """登记专家评审得分：强制核验评审状态、在岗名册与已合规核销的无利害回避声明。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("REVIEWING", "SUSPENDED"):
            raise InvariantError("仅评审中或暂停补抽阶段的项目允许录入专家评分", code="SCORE_STAGE_INVALID")
        sc_val = _q2(score)
        if sc_val < _ZERO or sc_val > Decimal("100.00"):
            raise InvariantError("专家评审得分必须在 0 至 100 分之间", code="SCORE_OUT_OF_RANGE")
        exp = expert_id.strip()
        accepted_ea = tx.query(ExpertAssignment, proj_id=proj.proj_id, expert_id=exp, status="ACCEPTED")
        if not accepted_ea:
            raise InvariantError(f"专家「{exp}」不在本项目已确认参评在岗名册中，严禁录入评分", code="EXPERT_NOT_ACCEPTED")
        if exp in _conflicted_expert_ids(tx, proj.proj_id):
            raise InvariantError(f"专家「{exp}」存在应回避利害关系，已剥夺评标资格", code="EXPERT_RECUSAL_CONFLICT")
        if exp not in _cleared_expert_ids(tx, proj.proj_id):
            raise InvariantError(f"专家「{exp}」尚未完成本人实名回避声明并经合规核销，严禁录入评分", code="RECUSAL_WORKITEM_REQUIRED")
        existing = tx.query(ExpertScore, proj_id=proj.proj_id, expert_id=exp, status="SUBMITTED")
        if existing:
            raise InvariantError(f"专家「{exp}」已提交有效评分，不可重复记分", code="DUPLICATE_EXPERT_SCORE")
        sc = ExpertScore(
            score_id=tx.generate_id(ExpertScore),
            proj_id=proj.proj_id,
            expert_id=exp,
            score=sc_val,
            comment=comment.strip(),
            recused=False,
            valid=True,
        )
        tx.add(sc)
        return {"score_id": sc.score_id, "expert_id": sc.expert_id, "score": str(sc.score)}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def disqualify_expert_conflict(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="所属财政项目")],
        expert_id: Annotated[str, field(description="查实存在利害关系的专家姓名")],
        evidence_note: Annotated[str, field(description="利害关系核查证据说明")],
    ) -> dict[str, Any]:
        """查实利害关系剥夺评审资格：由合规岗将专家退席、作废其评分并在法定人数不足时自动暂停项目。"""
        proj = tx.require(TenderProject, proj_id)
        exp = expert_id.strip()
        note = evidence_note.strip()
        if not exp or not note:
            raise InvariantError("专家编号与核查证据说明均为必填项", code="DISQUALIFY_INPUT_REQUIRED")
        matched_ea = tx.query(ExpertAssignment, proj_id=proj.proj_id, expert_id=exp)
        if not matched_ea:
            raise InvariantError(f"未在本项目专家名册中找到专家「{exp}」", code="EXPERT_ASSIGNMENT_NOT_FOUND")
        for ea in matched_ea:
            if ea.status == "ACCEPTED":
                ea.status = "RECUSED"
                ea.note = f"【合规查实利害冲突】{note}"
        voided_count = 0
        for sc in tx.query(ExpertScore, proj_id=proj.proj_id, expert_id=exp, status="SUBMITTED"):
            sc.recused = True
            sc.valid = False
            sc.status = "VOIDED"
            voided_count += 1
        suspended = self._auto_suspend_if_quorum_broken(tx, proj.proj_id, f"查实专家「{exp}」存在未申报利害关系：{note}")
        return {
            "proj_id": proj.proj_id,
            "expert_id": exp,
            "作废评分数": voided_count,
            "是否自动合规暂停": suspended,
            "当前项目状态": TenderProject.__state_labels__.get(proj.status, proj.status),
        }

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def void_score(
        self,
        tx: TxContext,
        *,
        score_id: Annotated[Ref.where(ExpertScore, status="SUBMITTED"), field(description="有效已提交的专家评分记录")],
        reason: Annotated[str, field(description="作废评分的合规审查依据")],
    ) -> dict[str, Any]:
        """合规作废异常评分：由二道防线合规岗独立执行，禁止评审组织岗擅自删改分数。"""
        sc = tx.require(ExpertScore, score_id)
        if sc.status != "SUBMITTED":
            raise InvariantError("该评分记录已处于作废状态", code="SCORE_ALREADY_VOIDED")
        if not reason.strip():
            raise InvariantError("作废评分必须填写合规审查依据", code="VOID_REASON_REQUIRED")
        sc.status = "VOIDED"
        sc.valid = False
        sc.comment = f"{sc.comment}；【合规作废】{reason.strip()}".strip("；")
        self._auto_suspend_if_quorum_broken(tx, sc.proj_id, f"评分 {sc.score_id} 合规作废：{reason.strip()}")
        return {"score_id": sc.score_id, "status": sc.status}

    @op(readonly=False, roles=("ReviewOrganizerRole", "admin"), requires_confirm=True)
    def cancel_review(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="待中止流标的财政项目")],
        reason: Annotated[str, field(default="有效专家或有效申报不足，依法中止评审并流标", description="流标中止原因")] = "有效专家或有效申报不足，依法中止评审并流标",
    ) -> dict[str, Any]:
        """流标中止评审：终止项目、释放未拨付批复预算、作废全部已有评分并销毁未解封密文。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("ACCEPTED", "REVIEWING", "APPROVED", "PUBLISHED", "SUSPENDED"):
            raise InvariantError("当前项目状态不可执行流标中止", code="CANCEL_STAGE_INVALID")
        if proj.paid_amount > _ZERO or _pending_payment_total(tx, proj.proj_id) > _ZERO:
            raise InvariantError("该项目已发生国库拨付或存在待复核支付指令，禁止直接流标取消", code="CANCEL_HAS_PAYMENTS")
        released_amt = _q2(proj.approved_amount)
        if released_amt > _ZERO:
            proj.approved_amount = _ZERO
            proj.frozen_amount = _ZERO
            proj.version_no = _next_version_no(proj.version_no)
            tx.add(
                BudgetLedger(
                    ledger_id=tx.generate_id(BudgetLedger),
                    proj_id=proj.proj_id,
                    entry_type="RELEASE",
                    amount=released_amt,
                    version_no=proj.version_no,
                    ref_no=proj.proj_id,
                    note=f"项目流标取消，全额释放已批复未拨付预算：{reason.strip()}",
                    created_at=_monotonic_ledger_now(tx, proj.proj_id),
                )
            )
        proj.opening_auth_hash = None
        proj.suspend_reason = reason.strip()
        proj.status = "CANCELLED"
        for sc in tx.query(ExpertScore, proj_id=proj.proj_id, status="SUBMITTED"):
            sc.status = "VOIDED"
            sc.valid = False
        for bid in tx.query(SealedBid, proj_id=proj.proj_id):
            if bid.status != "SHREDDED":
                bid.sealed_payload = None
                bid.status = "SHREDDED"
        return {"proj_id": proj.proj_id, "status": proj.status, "释放批复额度": str(released_amt)}

    # ---------- 批复、公示与异议暂停域 ----------
    @op(readonly=False, roles=("ApprovalRole", "admin"))
    def approve_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="REVIEWING"), field(description="评审中的财政项目")],
        approved_amount: Annotated[Decimal, field(description="拟批复财政总额·元")],
    ) -> dict[str, Any]:
        """批复项目预算：强制校验专家法定人数、全员回避核销、全员有效评分与配套比例，并记入预算台账。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "REVIEWING":
            raise InvariantError("仅评审中状态的项目可办理预算批复", code="APPROVE_STAGE_INVALID")
        amt = _q2(approved_amount)
        if amt <= _ZERO:
            raise InvariantError("批复财政总额必须大于零", code="APPROVED_AMOUNT_INVALID")
        if amt > proj.requested_amount:
            raise InvariantError("批复财政总额不得超过申报申请金额", code="APPROVED_EXCEEDS_REQUESTED")
        pol = tx.require(GrantPolicy, proj.policy_id)
        _validate_review_quorum(tx, proj, pol)
        _check_matching_ratio(amt, proj.matching_amount, pol)
        proj.approved_amount = amt
        proj.status = "APPROVED"
        proj.version_no = _next_version_no(proj.version_no)
        lg = BudgetLedger(
            ledger_id=tx.generate_id(BudgetLedger),
            proj_id=proj.proj_id,
            entry_type="ALLOC",
            amount=amt,
            version_no=proj.version_no,
            ref_no=proj.proj_id,
            note="项目财政专项预算正式批复",
            created_at=_monotonic_ledger_now(tx, proj.proj_id),
        )
        tx.add(lg)
        return {
            "proj_id": proj.proj_id,
            "approved_amount": str(proj.approved_amount),
            "version_no": proj.version_no,
            "status": proj.status,
        }

    @op(readonly=False, roles=("ApprovalRole", "admin"))
    def publish_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="APPROVED"), field(description="已批复待公示的财政项目")],
    ) -> dict[str, Any]:
        """发布批复公示：复核法定人数红线并推送至政府门户公示平台。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "APPROVED":
            raise InvariantError("仅已批复状态的项目可发布批复公示", code="PUBLISH_STAGE_INVALID")
        pol = tx.require(GrantPolicy, proj.policy_id)
        _validate_review_quorum(tx, proj, pol)
        proj.status = "PUBLISHED"
        proj.published_at = _as_utc(tx.now)
        tx.emit_service_call(
            GovPortalApi,
            "publish_notice",
            params={
                "proj_id": proj.proj_id,
                "kind": "批复公示",
                "title": proj.title,
                "applicant_org": proj.applicant_org,
                "amount": str(proj.approved_amount),
            },
            idempotency_key=f"pub-{proj.proj_id}",
            dead_letter_role="ComplianceRole",
        )
        return {"proj_id": proj.proj_id, "status": proj.status}

    @op(readonly=False, roles=("ApprovalRole", "ComplianceRole", "admin"))
    def suspend_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="需暂停的财政项目")],
        reason: Annotated[str, field(default="收到社会异议或合规调查线索，暂停拨付", description="暂停原因说明")] = "收到社会异议或合规调查线索，暂停拨付",
    ) -> dict[str, Any]:
        """异议或合规暂停：记录原阶段并阻断后续资金拨付。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("APPROVED", "PUBLISHED", "PAYING", "FROZEN"):
            raise InvariantError("当前项目阶段不支持暂停操作", code="SUSPEND_STAGE_INVALID")
        if not reason.strip():
            raise InvariantError("暂停项目必须填写明确原因", code="SUSPEND_REASON_REQUIRED")
        proj.suspended_from_status = proj.status
        proj.suspend_reason = reason.strip()
        proj.status = "SUSPENDED"
        return {"proj_id": proj.proj_id, "status": proj.status}

    @op(readonly=False, roles=("ApprovalRole", "ComplianceRole", "admin"))
    def resume_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="SUSPENDED"), field(description="处于暂停状态的财政项目")],
        conclusion: Annotated[str, field(default="经复核异议不成立，恢复原执行阶段", description="复核结案与恢复说明")] = "经复核异议不成立，恢复原执行阶段",
    ) -> dict[str, Any]:
        """解除异议或合规暂停：校验法定人数与追缴状态后恢复原阶段。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "SUSPENDED":
            raise InvariantError("仅处于暂停状态的项目可解除暂停", code="RESUME_NOT_SUSPENDED")
        if not conclusion.strip():
            raise InvariantError("解除暂停必须填写复核结案意见", code="RESUME_CONCLUSION_REQUIRED")
        open_cases = tx.query(RecoveryCase, proj_id=proj.proj_id, status="RECOVERING")
        if open_cases:
            raise InvariantError("项目尚有未完结违规追缴案件，禁止解除暂停恢复拨付", code="RECOVERY_BLOCKS_RESUME")
        target_status = proj.suspended_from_status or "PUBLISHED"
        if target_status == "FROZEN":
            target_status = "PUBLISHED" if proj.paid_amount == _ZERO else "PAYING"
        if target_status in ("APPROVED", "PUBLISHED"):
            pol = tx.require(GrantPolicy, proj.policy_id)
            _validate_review_quorum(tx, proj, pol)
        proj.status = target_status
        proj.suspended_from_status = None
        proj.suspend_reason = f"已恢复：{conclusion.strip()}"
        return {"proj_id": proj.proj_id, "status": proj.status}

    # ---------- 国库支付制单与复核域 ----------
    @op(readonly=False, roles=("TreasuryMakerRole", "admin"))
    def submit_payment(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="已公示或拨付中的财政项目")],
        amount: Annotated[Decimal, field(description="本次申请拨付金额·元")],
        batch_no: Annotated[str, field(description="国库支付批次号")],
        invoice_no: Annotated[str, field(description="合同发票或验收凭证号")],
        payee: Annotated[str, field(default="", description="收款单位名称·留空同申报单位")] = "",
        payee_account: Annotated[str, field(default="", description="收款财政专户·留空同备案专户")] = "",
    ) -> dict[str, Any]:
        """提交国库支付指令：校验状态、单笔上限、额度守恒、专户一致与发票防重，并派发复核待办。"""
        proj = tx.require(TenderProject, proj_id)
        pol = tx.require(GrantPolicy, proj.policy_id)
        if proj.status not in ("PUBLISHED", "PAYING"):
            raise InvariantError("项目当前处于禁付或未公示状态，严禁制单支付", code="PAYMENT_BLOCKED")
        if tx.query(RecoveryCase, proj_id=proj.proj_id, status="RECOVERING"):
            raise InvariantError("该项目存在未结案违规资金追缴案件，禁止新增拨付", code="RECOVERY_BLOCKS_PAYMENT")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("支付金额必须大于零", code="PAYMENT_AMOUNT_INVALID")
        if amt > pol.max_single_payment:
            raise InvariantError(
                f"单笔支付金额 {amt} 超过政策单笔拨付上限 {pol.max_single_payment}",
                code="SINGLE_LIMIT_EXCEEDED",
            )
        batch = batch_no.strip()
        inv = invoice_no.strip()
        if not batch or not inv:
            raise InvariantError("支付批次号与合同发票凭证号均为必填项", code="PAYMENT_VOUCHER_REQUIRED")
        eff_payee = payee.strip() or proj.applicant_org
        eff_acct = payee_account.strip() or proj.payee_account
        if eff_payee != proj.applicant_org:
            raise InvariantError(f"收款单位「{eff_payee}」与批复申报单位「{proj.applicant_org}」不一致，禁止骗补出账", code="PAYEE_MISMATCH")
        if eff_acct != proj.payee_account:
            raise InvariantError("收款账号与项目备案财政专户不一致，严禁向未审批账户付款", code="PAYEE_ACCOUNT_MISMATCH")
        existing_pis = [pi for pi in tx.query(PaymentInstruction, proj_id=proj.proj_id) if pi.status != "REJECTED"]
        if any(pi.batch_no == batch for pi in existing_pis):
            raise InvariantError(f"支付批次号「{batch}」已存在，严禁重复提交", code="DUPLICATE_BATCH_NO")
        if any(pi.invoice_no == inv for pi in existing_pis):
            raise InvariantError(f"合同发票凭证号「{inv}」已用于支付，严禁重复报销骗补", code="DUPLICATE_INVOICE_NO")
        pending = _pending_payment_total(tx, proj.proj_id)
        if proj.paid_amount + proj.frozen_amount + pending + amt > proj.approved_amount:
            raise InvariantError("累计已支付、冻结与在途支付将超过批复总额", code="BUDGET_OVERFLOW")
        pi = PaymentInstruction(
            payment_id=tx.generate_id(PaymentInstruction),
            proj_id=proj.proj_id,
            payee=eff_payee,
            payee_account=eff_acct,
            amount=amt,
            batch_no=batch,
            invoice_no=inv,
            maker_actor_id=tx.actor.actor_id,
            created_at=_as_utc(tx.now),
        )
        tx.add(pi)
        wi = PaymentReviewWorkItem(
            item_id=tx.generate_id(PaymentReviewWorkItem),
            proj_id=proj.proj_id,
            payment_id=pi.payment_id,
            project_title=proj.title,
            payee_name=eff_payee,
            amount=amt,
            from_role=tx.actor.role,
            to_target="TreasuryReviewerRole",
            reply_role="TreasuryMakerRole",
            operation="confirm_payment",
            summary=f"【支付复核】项目「{proj.title}」({proj.proj_id}) · 批次 {batch} · {amt:,.2f} 元",
            payload={
                "项目编号": proj.proj_id,
                "项目名称": proj.title,
                "支付指令编号": pi.payment_id,
                "支付批次号": batch,
                "合同发票号": inv,
                "收款单位": eff_payee,
                "收款专户": eff_acct,
                "支付金额（元）": str(amt),
            },
        )
        tx.add(wi)
        return {
            "payment_id": pi.payment_id,
            "支付复核工单号": wi.item_id,
            "proj_id": proj.proj_id,
            "amount": str(amt),
            "batch_no": batch,
        }

    @op(readonly=False, roles=("TreasuryReviewerRole", "admin"))
    def confirm_payment(
        self,
        tx: TxContext,
        *,
        payment_id: Annotated[Ref.where(PaymentInstruction, status="PENDING_REVIEW"), field(description="待复核的国库支付指令")],
        review_note: Annotated[str, field(default="核对批复预算、发票与专户无误，同意拨付", description="复核审批意见")] = "核对批复预算、发票与专户无误，同意拨付",
    ) -> dict[str, Any]:
        """复核确认国库支付：强制制单复核分离，扣减预算额度、记账并外发国库集中支付系统。"""
        pi = tx.require(PaymentInstruction, payment_id)
        if pi.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的支付指令可执行确认", code="PAYMENT_NOT_PENDING")
        if tx.actor.role != "admin" and tx.actor.actor_id == pi.maker_actor_id:
            raise InvariantError("制单经办人与国库复核人不得为同一人", code="MAKER_CHECKER_VIOLATION")
        proj = tx.require(TenderProject, pi.proj_id)
        pol = tx.require(GrantPolicy, proj.policy_id)
        if proj.status not in ("PUBLISHED", "PAYING"):
            raise InvariantError("项目当前处于暂停、冻结或已结项状态，严禁放行支付", code="PAYMENT_BLOCKED")
        if tx.query(RecoveryCase, proj_id=proj.proj_id, status="RECOVERING"):
            raise InvariantError("项目存在未结案违规追缴案件，禁止放行国库支付", code="RECOVERY_BLOCKS_PAYMENT")
        if pi.amount > pol.max_single_payment:
            raise InvariantError("支付金额超过政策单笔拨付上限", code="SINGLE_LIMIT_EXCEEDED")
        if proj.paid_amount + proj.frozen_amount + pi.amount > proj.approved_amount:
            raise InvariantError("确认支付将超过项目批复预算总额", code="BUDGET_OVERFLOW")
        pi.status = "CONFIRMED"
        pi.reviewer_actor_id = tx.actor.actor_id
        pi.confirmed_at = _as_utc(tx.now)
        proj.paid_amount = _q2(proj.paid_amount + pi.amount)
        proj.status = "PAYING"
        proj.version_no = _next_version_no(proj.version_no)
        lg = BudgetLedger(
            ledger_id=tx.generate_id(BudgetLedger),
            proj_id=proj.proj_id,
            entry_type="PAY",
            amount=pi.amount,
            version_no=proj.version_no,
            ref_no=pi.batch_no,
            note=f"国库复核确认拨付（发票：{pi.invoice_no}，意见：{review_note.strip()}）",
            created_at=_monotonic_ledger_now(tx, proj.proj_id),
        )
        tx.add(lg)
        for wi in tx.query(PaymentReviewWorkItem, payment_id=pi.payment_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip() or "复核通过并已推送国库支付"
                wi.result_payload = {"approved": True, "bank_receipt_no": pi.batch_no, "review_note": wi.resolution}
        tx.emit_service_call(
            TreasuryPaymentApi,
            "send_payment",
            params={
                "payment_id": pi.payment_id,
                "proj_id": proj.proj_id,
                "payee": pi.payee,
                "payee_account": pi.payee_account,
                "amount": str(pi.amount),
                "batch_no": pi.batch_no,
                "idem_key": f"PAY-{pi.payment_id}",
            },
            idempotency_key=f"PAY-{pi.payment_id}",
            dead_letter_role="ComplianceRole",
        )
        return {
            "payment_id": pi.payment_id,
            "proj_id": proj.proj_id,
            "paid_amount": str(proj.paid_amount),
            "version_no": proj.version_no,
            "status": pi.status,
        }

    @op(readonly=False, roles=("TreasuryReviewerRole", "admin"))
    def reject_payment(
        self,
        tx: TxContext,
        *,
        payment_id: Annotated[Ref.where(PaymentInstruction, status="PENDING_REVIEW"), field(description="待复核的国库支付指令")],
        reason: Annotated[str, field(description="退回支付指令的复核理由")],
    ) -> dict[str, Any]:
        """退回支付指令：驳回待复核支付、释放占用额度并同步销项复核待办。"""
        pi = tx.require(PaymentInstruction, payment_id)
        if pi.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的支付指令可执行退回", code="PAYMENT_NOT_PENDING")
        if not reason.strip():
            raise InvariantError("退回支付指令必须填写复核理由", code="REJECT_REASON_REQUIRED")
        pi.status = "REJECTED"
        pi.reviewer_actor_id = tx.actor.actor_id
        pi.reject_reason = reason.strip()
        for wi in tx.query(PaymentReviewWorkItem, payment_id=pi.payment_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"已退回：{pi.reject_reason}"
                wi.result_payload = {"approved": False, "bank_receipt_no": "", "review_note": pi.reject_reason}
        return {"payment_id": pi.payment_id, "status": pi.status}

    @op(readonly=False, roles=("ApprovalRole", "admin"), requires_confirm=True)
    def close_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="PAYING"), field(description="拨付完毕待结项的项目")],
    ) -> dict[str, Any]:
        """结项归档：由批复与公示管理岗校验无在途支付、无冻结额度与无未结追缴后结项并发布结项公示。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "PAYING":
            raise InvariantError("仅拨付中状态的项目可办理结项归档", code="CLOSE_STAGE_INVALID")
        if tx.query(PaymentInstruction, proj_id=proj.proj_id, status="PENDING_REVIEW"):
            raise InvariantError("存在尚未复核完结的支付指令，禁止结项", code="CLOSE_HAS_PENDING_PAYMENT")
        if proj.frozen_amount > _ZERO:
            raise InvariantError("项目仍存在未解冻的绩效冻结金额，禁止结项", code="CLOSE_HAS_FROZEN_BUDGET")
        if tx.query(RecoveryCase, proj_id=proj.proj_id, status="RECOVERING"):
            raise InvariantError("项目尚有未完结的违规追缴案件，禁止结项", code="CLOSE_HAS_OPEN_RECOVERY")
        proj.status = "CLOSED"
        tx.emit_service_call(
            GovPortalApi,
            "publish_notice",
            params={
                "proj_id": proj.proj_id,
                "kind": "结项公示",
                "title": proj.title,
                "applicant_org": proj.applicant_org,
                "amount": str(proj.paid_amount),
            },
            idempotency_key=f"close-{proj.proj_id}",
            dead_letter_role="ComplianceRole",
        )
        return {"proj_id": proj.proj_id, "paid_amount": str(proj.paid_amount), "status": proj.status}

    # ---------- 绩效核查冻结与解锁域 ----------
    @op(readonly=False, roles=("PerformanceRole", "admin"))
    def freeze_budget(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="需冻结额度的财政项目")],
        amount: Annotated[Decimal, field(description="本次绩效冻结金额·元")],
        report_no: Annotated[str, field(description="中期绩效核查报告编号")],
        reason: Annotated[str, field(default="中期绩效进度滞后，冻结剩余预算额度", description="绩效冻结原因")] = "中期绩效进度滞后，冻结剩余预算额度",
    ) -> dict[str, Any]:
        """绩效冻结额度：绑定绩效核查报告编号冻结剩余额度并暂停拨付。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("PUBLISHED", "PAYING", "FROZEN"):
            raise InvariantError("仅已公示、拨付中或已冻结项目可执行绩效冻结", code="FREEZE_STAGE_INVALID")
        rep = report_no.strip()
        if not rep:
            raise InvariantError("绩效冻结必须绑定绩效核查报告编号", code="REPORT_NO_REQUIRED")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("冻结金额必须大于零", code="FREEZE_AMOUNT_INVALID")
        pending = _pending_payment_total(tx, proj.proj_id)
        if proj.paid_amount + proj.frozen_amount + pending + amt > proj.approved_amount:
            raise InvariantError("冻结金额超过当前可用剩余预算额度", code="FREEZE_OVERFLOW")
        proj.frozen_amount = _q2(proj.frozen_amount + amt)
        proj.status = "FROZEN"
        proj.version_no = _next_version_no(proj.version_no)
        lg = BudgetLedger(
            ledger_id=tx.generate_id(BudgetLedger),
            proj_id=proj.proj_id,
            entry_type="FREEZE",
            amount=amt,
            version_no=proj.version_no,
            ref_no=rep,
            note=reason.strip() or "绩效核查冻结额度",
            created_at=_monotonic_ledger_now(tx, proj.proj_id),
        )
        tx.add(lg)
        return {
            "proj_id": proj.proj_id,
            "frozen_amount": str(proj.frozen_amount),
            "version_no": proj.version_no,
            "status": proj.status,
        }

    @op(readonly=False, roles=("PerformanceRole", "admin"))
    def unfreeze_budget(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="FROZEN"), field(description="绩效冻结中的财政项目")],
        amount: Annotated[Decimal, field(description="本次整改合规解冻金额·元")],
        report_no: Annotated[str, field(description="整改复核绩效报告编号")],
        rectification_note: Annotated[str, field(default="整改核查达标，按实际合规支出解冻", description="整改验收结论说明")] = "整改核查达标，按实际合规支出解冻",
        carryover_year: Annotated[str, field(default="", description="跨期结转年度·如2027")] = "",
    ) -> dict[str, Any]:
        """绩效按实解冻：支持跨期结转与部分完成解冻，未解冻余额继续冻结不自动拨付。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "FROZEN":
            raise InvariantError("仅绩效冻结状态的项目可执行解冻", code="UNFREEZE_STAGE_INVALID")
        rep = report_no.strip()
        note = rectification_note.strip()
        if not rep:
            raise InvariantError("绩效解冻必须绑定整改复核报告编号", code="REPORT_NO_REQUIRED")
        if not note:
            raise InvariantError("绩效解冻必须填写整改验收结论", code="RECTIFICATION_REQUIRED")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("解冻金额必须大于零", code="UNFREEZE_AMOUNT_INVALID")
        if amt > proj.frozen_amount:
            raise InvariantError("解冻金额超过当前冻结金额", code="UNFREEZE_OVERFLOW")
        proj.frozen_amount = _q2(proj.frozen_amount - amt)
        if carryover_year.strip():
            proj.carryover_year = carryover_year.strip()
        proj.status = "PAYING" if proj.paid_amount > _ZERO else "PUBLISHED"
        proj.version_no = _next_version_no(proj.version_no)
        lg = BudgetLedger(
            ledger_id=tx.generate_id(BudgetLedger),
            proj_id=proj.proj_id,
            entry_type="UNFREEZE",
            amount=amt,
            version_no=proj.version_no,
            ref_no=rep,
            note=note,
            created_at=_monotonic_ledger_now(tx, proj.proj_id),
        )
        tx.add(lg)
        return {
            "proj_id": proj.proj_id,
            "frozen_amount": str(proj.frozen_amount),
            "version_no": proj.version_no,
            "status": proj.status,
        }

    # ---------- 违规资金追缴域 ----------
    @op(readonly=False, roles=("RecoveryRole", "admin"))
    def open_recovery_case(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="涉及违规资金的财政项目")],
        decision_no: Annotated[str, field(description="审计或财政处罚决定书编号")],
        target_amount: Annotated[Decimal, field(description="决定书认定应追缴金额·元")],
        reason: Annotated[str, field(description="违规事实与追缴依据说明")],
    ) -> dict[str, Any]:
        """立案违规资金追缴：绑定唯一处罚决定书，未追缴完结前阻断项目新增支付。"""
        proj = tx.require(TenderProject, proj_id)
        dec = decision_no.strip()
        clean_reason = reason.strip()
        if not dec or not clean_reason:
            raise InvariantError("处罚决定书编号与违规事实说明均为必填项", code="RECOVERY_INPUT_REQUIRED")
        if tx.query(RecoveryCase, decision_no=dec):
            raise InvariantError(f"处罚决定书编号「{dec}」已立案，严禁重复追缴", code="DUPLICATE_DECISION_NO")
        amt = _q2(target_amount)
        if amt <= _ZERO:
            raise InvariantError("应追缴金额必须大于零", code="RECOVERY_AMOUNT_INVALID")
        if amt > proj.paid_amount:
            raise InvariantError("应追缴金额超过项目累计已拨付金额", code="RECOVER_OVERFLOW")
        case = RecoveryCase(
            case_id=tx.generate_id(RecoveryCase),
            proj_id=proj.proj_id,
            decision_no=dec,
            target_amount=amt,
            reason=clean_reason,
        )
        tx.add(case)
        return {"case_id": case.case_id, "decision_no": case.decision_no, "status": case.status}

    @op(readonly=False, roles=("RecoveryRole", "admin"))
    def recover_funds(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(RecoveryCase, status="RECOVERING"), field(description="执行中的违规资金追缴案件")],
        amount: Annotated[Decimal, field(description="本次实收退缴金额·元")],
        bank_receipt_no: Annotated[str, field(description="国库退缴银行回单号")],
    ) -> dict[str, Any]:
        """登记违规资金退缴入库：校验唯一银行回单号，回补额度、通知国库并发布追缴公示。"""
        case = tx.require(RecoveryCase, case_id)
        if case.status != "RECOVERING":
            raise InvariantError("该追缴案件已全额完结，严禁重复追缴", code="RECOVERY_ALREADY_CLOSED")
        receipt = bank_receipt_no.strip()
        if not receipt:
            raise InvariantError("必须填写国库退缴银行回单号", code="BANK_RECEIPT_REQUIRED")
        if tx.query(RecoveryCase, bank_receipt_no=receipt):
            raise InvariantError(f"银行回单号「{receipt}」已登记入账，禁止重复核销", code="DUPLICATE_BANK_RECEIPT")
        proj = tx.require(TenderProject, case.proj_id)
        amt = _q2(amount)
        remaining_target = _q2(case.target_amount - case.recovered_amount)
        if amt <= _ZERO:
            raise InvariantError("退缴金额必须大于零", code="RECOVERY_AMOUNT_INVALID")
        if amt > remaining_target or amt > proj.paid_amount:
            raise InvariantError("追缴金额超过案件剩余应追额或项目已拨付金额", code="RECOVER_OVERFLOW")
        proj.paid_amount = _q2(proj.paid_amount - amt)
        case.recovered_amount = _q2(case.recovered_amount + amt)
        case.bank_receipt_no = receipt
        if case.recovered_amount == case.target_amount:
            case.status = "RECOVERED"
        proj.version_no = _next_version_no(proj.version_no)
        lg = BudgetLedger(
            ledger_id=tx.generate_id(BudgetLedger),
            proj_id=proj.proj_id,
            entry_type="RECOVER",
            amount=amt,
            version_no=proj.version_no,
            ref_no=case.decision_no,
            note=f"违规资金退缴入库（回单：{receipt}）",
            created_at=_monotonic_ledger_now(tx, proj.proj_id),
        )
        tx.add(lg)
        tx.emit_service_call(
            TreasuryPaymentApi,
            "record_recovery",
            params={
                "case_id": case.case_id,
                "proj_id": proj.proj_id,
                "decision_no": case.decision_no,
                "bank_receipt_no": receipt,
                "amount": str(amt),
                "idem_key": f"RCV-{case.case_id}-{receipt}",
            },
            idempotency_key=f"RCV-{case.case_id}-{receipt}",
            dead_letter_role="ComplianceRole",
        )
        tx.emit_service_call(
            GovPortalApi,
            "publish_notice",
            params={
                "proj_id": proj.proj_id,
                "kind": "追缴公示",
                "title": proj.title,
                "applicant_org": proj.applicant_org,
                "amount": str(amt),
            },
            idempotency_key=f"pub-rcv-{case.case_id}-{receipt}",
            dead_letter_role="ComplianceRole",
        )
        return {
            "case_id": case.case_id,
            "proj_id": proj.proj_id,
            "paid_amount": str(proj.paid_amount),
            "recovered_amount": str(case.recovered_amount),
            "status": case.status,
            "version_no": proj.version_no,
        }

    # ---------- 只读全景看板 ----------
    @op(
        readonly=True,
        roles=(
            "PolicyAdminRole",
            "AcceptanceRole",
            "ReviewOrganizerRole",
            "ApprovalRole",
            "TreasuryMakerRole",
            "TreasuryReviewerRole",
            "PerformanceRole",
            "RecoveryRole",
            "ComplianceRole",
            "admin",
        ),
    )
    def inspect_project_overview(
        self,
        ctx: ReadContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="财政专项项目")],
    ) -> dict[str, Any]:
        """项目全景看板：只读汇总项目预算、专家评审、支付指令与追缴进展。"""
        proj = ctx.get(TenderProject, proj_id)
        if proj is None:
            raise InvariantError(f"未找到财政专项项目 {proj_id}", code="PROJECT_NOT_FOUND")
        pol = ctx.get(GrantPolicy, proj.policy_id)
        pending_amt = _pending_payment_total(ctx, proj.proj_id)
        available = _q2(proj.approved_amount - proj.paid_amount - proj.frozen_amount - pending_amt) if proj.approved_amount > _ZERO else _ZERO
        active_experts = {
            ea.expert_id
            for ea in ctx.query(ExpertAssignment, proj_id=proj.proj_id, status="ACCEPTED")
            if ea.expert_id not in _conflicted_expert_ids(ctx, proj.proj_id)
        }
        cleared_experts = active_experts & _cleared_expert_ids(ctx, proj.proj_id)
        valid_scores = [
            sc
            for sc in ctx.query(ExpertScore, proj_id=proj.proj_id, status="SUBMITTED")
            if sc.valid and not sc.recused and sc.expert_id in cleared_experts
        ]
        open_recoveries = ctx.query(RecoveryCase, proj_id=proj.proj_id, status="RECOVERING")
        return {
            "项目编号": proj.proj_id,
            "项目名称": proj.title,
            "申报单位": proj.applicant_org,
            "收款财政专户": proj.payee_account,
            "当前阶段": TenderProject.__state_labels__.get(proj.status, proj.status),
            "适用政策": pol.name if pol else proj.policy_id,
            "申请财政资金": str(proj.requested_amount),
            "配套资金金额": str(proj.matching_amount),
            "批复财政总额": str(proj.approved_amount),
            "累计已拨付金额": str(proj.paid_amount),
            "当前绩效冻结金额": str(proj.frozen_amount),
            "待复核支付金额": str(pending_amt),
            "当前可用余额": str(available),
            "额度版本号": proj.version_no,
            "有效在岗评审专家数": len(active_experts),
            "已核销无利害专家数": len(cleared_experts),
            "有效专家评分条数": len(valid_scores),
            "未结追缴案件数": len(open_recoveries),
        }

    # ---------- 内部辅助：法定人数被破坏时自动合规暂停 ----------
    def _auto_suspend_if_quorum_broken(self, tx: TxContext, proj_id: str, reason: str) -> bool:
        proj = tx.get(TenderProject, proj_id)
        if proj is None or proj.status not in ("APPROVED", "PUBLISHED"):
            return False
        pol = tx.get(GrantPolicy, proj.policy_id)
        if pol is None:
            return False
        try:
            _validate_review_quorum(tx, proj, pol)
            return False
        except InvariantError:
            proj.suspended_from_status = proj.status
            proj.suspend_reason = reason
            proj.status = "SUSPENDED"
            return True


# =====================================================================
# 10. 对外公开公示查询门户（public=True：仅展示已公示及以上阶段，零暗标泄露）
# =====================================================================
@fiscal_grant.service
class PublicPortal(Service):
    """对外公开公示查询门户：面向社会公众与申报单位提供只读项目公示与拨付进度查询。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_public_projects(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询全部已公开公示的财政专项项目列表：未公示草稿与评审中项目不可见。"""
        rows: list[dict[str, Any]] = []
        for proj in ctx.query(TenderProject):
            if proj.status not in ("PUBLISHED", "PAYING", "CLOSED"):
                continue
            rows.append(
                {
                    "项目编号": proj.proj_id,
                    "项目名称": proj.title,
                    "申报单位": proj.applicant_org,
                    "当前阶段": TenderProject.__state_labels__.get(proj.status, proj.status),
                    "批复财政总额": str(proj.approved_amount),
                    "累计已拨付金额": str(proj.paid_amount),
                }
            )
        return rows

    @op(readonly=True)
    def query_project(
        self,
        ctx: ReadContext,
        *,
        proj_id: Annotated[str, field(description="已公示项目的项目编号")],
    ) -> dict[str, Any]:
        """查询单个项目公示信息：返回公开状态、批复总额与拨付进度。"""
        proj = ctx.get(TenderProject, proj_id)
        if proj is None or proj.status not in ("PUBLISHED", "PAYING", "CLOSED"):
            return {
                "是否已公开公示": False,
                "提示说明": "该项目不存在或尚未进入对外公开公示阶段",
            }
        return {
            "是否已公开公示": True,
            "项目编号": proj.proj_id,
            "项目名称": proj.title,
            "申报单位": proj.applicant_org,
            "当前阶段": TenderProject.__state_labels__.get(proj.status, proj.status),
            "批复财政总额": str(proj.approved_amount),
            "累计已拨付金额": str(proj.paid_amount),
        }
