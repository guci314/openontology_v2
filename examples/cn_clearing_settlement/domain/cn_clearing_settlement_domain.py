"""中国对公清算与担保托管银行（纯业务领域模型 · Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
对外实现标准水平清算协议（ClearingHouseProtocol），并消费标准主体信用核验协议（AttestationRegistryProtocol）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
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
    ClearingHouseProtocol,
    ClearingTransferDTO,
    EscrowLockDTO,
)

_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
DEFAULT_AML_LARGE_THRESHOLD = Decimal("500000.00")
DEFAULT_MAX_SINGLE_TRANSFER = Decimal("50000000.00")

# 默认中文实名人员与执行官映射（纯领域常量，零运行态依赖，用于已填参数/变更对比/台账纯中文呈现）
DEFAULT_OFFICER_NAMES: dict[str, str] = {
    "organ:officer_zhang": "张法官",
    "organ:officer_sun": "孙法官",
    "organ:officer_wu": "吴税官",
}
DEFAULT_STAFF_NAMES: dict[str, str] = {
    "human:onboarding_zhou": "周慧敏",
    "human:onboarding_lu": "陆明远",
    "human:operator_chen": "陈志远",
    "human:operator_xu": "许佳宁",
    "human:reviewer_wang": "王建军",
    "human:reviewer_zhao": "赵文静",
    "human:judicial_liu": "刘国强",
    "human:judicial_zheng": "郑晓峰",
    "human:aml_lin": "林清雅",
    "human:aml_he": "何志明",
    **DEFAULT_OFFICER_NAMES,
}


def _resolve_officer_display_name(officer_actor_id: str) -> str:
    """将执行官实名终端账号解析为中文姓名。"""
    aid = str(officer_actor_id or "").strip()
    if aid in DEFAULT_OFFICER_NAMES:
        return DEFAULT_OFFICER_NAMES[aid]
    if aid and any("\u4e00" <= ch <= "\u9fff" for ch in aid):
        return aid
    return "协执执行官"


def _format_officer_authority_label(officer_actor_id: str, issuing_authority: str) -> str:
    """构造不超过 24 字的「执行官姓名·签发机关」展示摘要，确保下拉框零截断。"""
    off_name = _resolve_officer_display_name(officer_actor_id)
    short_auth = str(issuing_authority or "").strip().removeprefix("国家税务总局")
    if not short_auth:
        return off_name
    cand = f"{off_name}·{short_auth}"
    return cand[:24]

# GB 32100-2015 中国 18 位统一社会信用代码校验码表（纯算法，零外部依赖）
_USCC_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(_USCC_ALPHABET)}
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_uscc_check_digit(prefix17: str) -> str:
    """按 GB 32100-2015 计算 17 位统一社会信用代码前缀的第 18 位校验码。"""
    p = str(prefix17 or "").strip().upper()
    if len(p) != 17:
        raise ValueError(f"统一社会信用代码前缀必须为 17 位，当前为 {len(p)} 位")
    total = 0
    for ch, weight in zip(p, _USCC_WEIGHTS):
        if ch not in _USCC_CHAR_TO_VAL:
            raise ValueError(f"统一社会信用代码包含非法字符：{ch!r}")
        total += _USCC_CHAR_TO_VAL[ch] * weight
    c18 = 31 - (total % 31)
    if c18 == 31:
        c18 = 0
    return _USCC_ALPHABET[c18]


def validate_cn_uscc(uscc: str) -> bool:
    """校验中国 18 位统一社会信用代码（GB 32100-2015）。"""
    code = str(uscc or "").strip().upper()
    if len(code) != 18:
        return False
    if code[0] not in ("1", "5", "9", "Y"):
        return False
    if any(ch not in _USCC_CHAR_TO_VAL for ch in code):
        return False
    return compute_uscc_check_digit(code[:17]) == code[17]


def compute_standing_verify_digest(uscc: str) -> str:
    """按 18 位统一社会信用代码生成确定性工商存续核验防伪摘要（纯领域算法，零外部 IO）。"""
    code = str(uscc or "").strip().upper()
    if not validate_cn_uscc(code):
        raise ValueError(f"统一社会信用代码「{code}」非法，无法签发工商核验防伪摘要")
    digest = hashlib.sha256(f"CN-SAMR-STANDING-V1|{code}|good_standing".encode("utf-8")).hexdigest()[:16]
    return f"STANDING:{digest}"


def _require_federated_caller(
    actor: Actor,
    *,
    allowed_orgs: tuple[str, ...] | None = None,
    action_desc: str = "调用跨机构标准清算协议",
    unauthorized_code: str = "UNAUTHORIZED_PAYER_DEBIT",
    unauthorized_msg: str = "",
) -> str | None:
    """强制校验标准水平清算协议调用方为经零信任签名认证的联邦成员机构（严禁匿名公众访客调用）。"""
    if actor.role == "admin":
        return None
    if actor.role == "__public__" or not str(actor.actor_id or "").startswith("fed:"):
        raise PermissionDeniedError(
            f"越权拦截：{action_desc}仅限经跨机构联邦零信任签名认证的成员机构调用，匿名公众访客严禁查询企业余额或动用对公资金",
            code="FEDERATION_AUTH_REQUIRED",
        )
    caller_org = actor.actor_id[4:].strip()
    if not caller_org:
        raise PermissionDeniedError(
            f"越权拦截：{action_desc}缺少有效联邦成员机构标识",
            code="FEDERATION_AUTH_REQUIRED",
        )
    if allowed_orgs is not None and caller_org not in allowed_orgs:
        raise PermissionDeniedError(
            unauthorized_msg or f"越权拦截：调用机构「{caller_org}」无权越权操作目标机构资金",
            code=unauthorized_code,
        )
    return caller_org


cn_clearing_settlement = Ontology(
    "cn_clearing_settlement",
    description="中国对公清算与担保托管银行",
)


# =====================================================================
# 0. 结构化只读查询值对象与协作回执模型（纯中文呈现）
# =====================================================================
class ClearingAttestationStandingDTO(AttestationStandingDTO):
    """市场监管工商存续核验回执。"""

    subject_ref: str = field(description="18位统一社会信用代码或机构标识")
    standing: str = field(description="工商信用存续状态代码")
    active: bool = field(description="是否正常存续且允许开户")
    issuer_org: str = field(description="权威登记核验机关")
    details: dict[str, Any] = field(default_factory=dict, description="工商核验结论与防伪摘要")


class RegisteredEnterpriseSummary(Value):
    """工商信用登记名录主体摘要。"""

    uscc: str = field(description="18位统一社会信用代码")
    org_id: str = field(description="企业机构标识")
    entity_name: str = field(description="企业法定全称")
    standing_label: str = field(description="工商信用存续状态")
    can_open_account: bool = field(description="是否允许开立对公户")
    issuer_org: str = field(description="权威登记核验机关")


class PendingEnforcementOrderSummary(Value):
    """总对总通道待核验司法或税务协助执行文书摘要。"""

    order_no: str = field(description="唯一协助执行文书号")
    issuing_authority: str = field(description="签发法院或税务机关")
    authorized_amount: Decimal = field(default=_ZERO, description="文书载明执行金额上限（元）")
    channel_status: str = field(description="总对总通道状态")
    remarks: str = field(default="", description="通道说明")


class EnforcementOrderVerifyResult(Value):
    """司法或税务协助执行文书核验结果。"""

    order_no: str = field(description="唯一协助执行文书号")
    issuing_authority: str = field(description="签发法院或税务机关")
    is_authentic: bool = field(description="文书真伪核验是否通过")
    already_executed: bool = field(description="该文书号是否已在外部登记执行完毕")
    authorized_amount: Decimal = field(default=_ZERO, description="文书载明执行金额上限（元）")
    verify_digest: str = field(default="", description="核验防伪摘要")
    remarks: str = field(default="", description="核验结论说明")


class AmlReviewDecisionReceipt(Value):
    """二道防线反洗钱合规复核裁决回执。"""

    approved: bool = field(default=False, description="是否同意放行该笔大额或可疑交易")
    risk_level: str = field(default="中风险", description="风险等级判定")
    decision_note: str = field(default="经二道防线反洗钱核查并留存交易背景凭证", description="复核裁决意见")


class EscrowReleaseReviewReceipt(Value):
    """托管放款复核办理回执。"""

    approved: bool = field(default=True, description="复核是否同意释放托管资金")
    proof_checked: bool = field(default=True, description="已核验交割验收凭证真实且唯一")
    review_note: str = field(default="交割凭证与托管余额核对无误，同意放款", description="复核意见说明")


class EnforcementAckReceipt(Value):
    """司法与税务协助执行官送达回执。"""

    acknowledged: bool = field(default=True, description="执行官已确认收到银行协助执行回执")
    officer_note: str = field(default="已核对协助冻结或扣划金额与回执凭证", description="执行官签收说明")


# =====================================================================
# 1. 外部确定性系统接口（ServiceInterface，领域层保持纯声明）
# =====================================================================
class PbocClearingGatewayApi(ServiceInterface):
    """人民银行大额清算与账户报备通道接口：外发清算划转、开销户备案、协执回执与反洗钱报告。"""

    @op(readonly=False, description="提交人行大额清算划转指令")
    def submit_clearing_instruction(
        self,
        transfer_ref: Annotated[str, field(description="清算划转流水号")],
        payer_account_id: Annotated[str, field(description="付款清算账号")],
        payee_account_id: Annotated[str, field(description="收款清算账号")],
        amount: Annotated[Decimal, field(description="划转金额（元）")],
        currency: Annotated[str, field(description="结算币种")],
        purpose: Annotated[str, field(description="付款用途摘要")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="报备对公结算账户开户或销户")
    def report_account_filing(
        self,
        account_id: Annotated[str, field(description="对公清算账号")],
        org_uscc: Annotated[str, field(description="18位统一社会信用代码")],
        org_name: Annotated[str, field(description="企业法定全称")],
        account_type: Annotated[str, field(description="账户性质")],
        filing_kind: Annotated[str, field(description="报备类型")],
        idem_key: Annotated[str, field(description="防重报备流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记司法或税务协助执行回执")
    def record_enforcement_receipt(
        self,
        order_no: Annotated[str, field(description="唯一协助执行文书号")],
        target_account_id: Annotated[str, field(description="被执行清算账号")],
        recipient_account_id: Annotated[str, field(description="收款清算账号")],
        amount: Annotated[Decimal, field(description="本次执行金额（元）")],
        action_kind: Annotated[str, field(description="协执动作类别")],
        idem_key: Annotated[str, field(description="防重回执流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="报送反洗钱大额与可疑交易报告")
    def report_aml_suspicious(
        self,
        transfer_ref: Annotated[str, field(description="拦截清算流水号")],
        payer_org: Annotated[str, field(description="付款企业标识")],
        amount: Annotated[Decimal, field(description="交易金额（元）")],
        risk_level: Annotated[str, field(description="风险等级")],
        reason: Annotated[str, field(description="拦截与上报理由")],
        idem_key: Annotated[str, field(description="防重上报流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="登记人行大额清算红字冲正指令")
    def record_transfer_reversal(
        self,
        transfer_ref: Annotated[str, field(description="原清算划转流水号")],
        reversal_ref: Annotated[str, field(description="红字冲正流水号")],
        amount: Annotated[Decimal, field(description="冲正金额（元）")],
        reason: Annotated[str, field(description="冲正事由说明")],
        idem_key: Annotated[str, field(description="防重冲正流水号")],
    ) -> dict[str, Any]: ...


class ClearingAttestationRegistryProtocol(AttestationRegistryProtocol):
    """市场监管工商存续核验：只读核验企业18位统一社会信用代码与工商存续状态。"""

    @op(readonly=True)
    def verify_standing(
        self,
        subject_ref: Annotated[str, field(description="18位统一社会信用代码或标识")],
    ) -> ClearingAttestationStandingDTO:
        """核验企业工商存续状态：只读查验企业是否正常存续、核查中、已吊销或失信，并签发防伪核验摘要。"""
        ...


class BusinessRegistryDirectoryApi(ServiceInterface):
    """工商信用登记名录查询服务：只读检索市场监管名录中的登记主体与存续状态。"""

    @op(readonly=True, description="查询工商信用登记名录")
    def list_registered_enterprises(
        self,
        keyword: Annotated[str, field(description="按企业名称或信用代码筛选（留空查全部）")] = "",
    ) -> list[RegisteredEnterpriseSummary]: ...


class JudicialOrderVerifyApi(ServiceInterface):
    """司法与税务执行文书核验服务：查询总对总待核验文书清单并查验唯一执行文书号真伪与历史执行状态。"""

    @op(readonly=True, description="查询总对总待核验协助执行文书清单")
    def list_pending_enforcement_orders(
        self,
        issuing_authority: Annotated[str, field(description="按签发法院或税务机关筛选（留空查全部待核验文书）")] = "",
    ) -> list[PendingEnforcementOrderSummary]: ...

    @op(readonly=True, description="核验司法与税务协助执行文书真伪与查重")
    def verify_enforcement_order(
        self,
        enforcement_doc_no: Annotated[str, field(description="唯一协助执行文书号")],
        issuing_authority: Annotated[str, field(description="签发法院或税务机关名称")],
    ) -> EnforcementOrderVerifyResult: ...


# =====================================================================
# 2. 外部协作者与人工终端（AgentInterface）
# =====================================================================
class EnforcementOfficerTerminal(AgentInterface):
    """司法与税务执行官终端：定向接收银行协助冻结或扣划送达回执待办并实名签收。"""

    @skill()
    def confirm_enforcement_delivery(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """司法或税务执行官本人签收协助执行送达回执。"""
        ...


class CorporateClientTerminal(AgentInterface):
    """企业客户财务终端：仅接收开户、清算回单与托管变动通知，零信任隔离行内总账。"""

    @skill()
    def notify_clearing_event(self, ref_no: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部企业客户发送对公清算或担保托管回执通知。"""
        ...


cn_clearing_settlement.use(ClearingAttestationRegistryProtocol, alias="AttestationRegistryProtocol")
cn_clearing_settlement.use(BusinessRegistryDirectoryApi)
cn_clearing_settlement.use(PbocClearingGatewayApi)
cn_clearing_settlement.use(JudicialOrderVerifyApi)
cn_clearing_settlement.use(EnforcementOfficerTerminal, trust="organ")
cn_clearing_settlement.use(CorporateClientTerminal, trust="counterparty")


# =====================================================================
# 3. 核心业务对象（主档 / 台账 / 单据 / 全局唯一前缀协作待办）
# =====================================================================
@cn_clearing_settlement.entity(kind="master")
class ClearingRiskPolicy(Entity):
    """全行清算与反洗钱风控政策参数：配置大额复核阈值与单笔清算限额，生效后不可回溯篡改。"""

    policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="CPOL-", description="风控政策编号")
    policy_name: str = field(description="政策名称")
    aml_large_threshold: Decimal = field(default=DEFAULT_AML_LARGE_THRESHOLD, description="反洗钱大额复核触发阈值（元）")
    max_single_transfer: Decimal = field(default=DEFAULT_MAX_SINGLE_TRANSFER, description="单笔清算划转限额（元）")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "ACTIVE", "RETIRED"),
        choice_labels={"DRAFT": "草稿", "ACTIVE": "生效中", "RETIRED": "已废止"},
        description="政策状态",
    )
    effective_at: datetime | None = field(default=None, nullable=True, description="生效时间")
    retired_at: datetime | None = field(default=None, nullable=True, description="废止时间")

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("ACTIVE",),
        "ACTIVE": ("RETIRED",),
        "RETIRED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "草稿",
        "ACTIVE": "生效中",
        "RETIRED": "已废止",
    }


@cn_clearing_settlement.entity(kind="ledger")
class ClearingAccount(Entity):
    """对公人民币清算资金账户：分账位维护可用余额、担保托管冻结余额与司法税务冻结余额。"""

    account_id: str = field(primary_key=True, auto_generate=True, id_prefix="ACC-", description="对公清算账号")
    org_name: str = field(description="企业法定全称")
    account_type: str = field(
        default="BASIC",
        choices=("BASIC", "GENERAL"),
        choice_labels={"BASIC": "基本存款账户", "GENERAL": "一般存款账户"},
        description="账户性质",
    )
    available_balance: Decimal = field(default=_ZERO, description="可用余额（元）")
    escrow_locked_balance: Decimal = field(default=_ZERO, description="托管冻结（元）")
    judicial_frozen_balance: Decimal = field(default=_ZERO, description="司法冻结（元）")
    currency: str = field(
        default="CNY",
        index=True,
        choices=("CNY",),
        choice_labels={"CNY": "人民币"},
        description="结算币种",
    )
    uscc: str = field(index=True, description="18位统一社会信用代码")
    standing_status: str = field(
        default="good_standing",
        choices=("good_standing", "under_audit", "sanctioned", "revoked", "unregistered"),
        choice_labels={
            "good_standing": "存续正常",
            "under_audit": "核查中（暂停开户）",
            "sanctioned": "失信惩戒黑名单",
            "revoked": "已吊销或注销",
            "unregistered": "未登记主体",
        },
        description="工商信用核验状态",
    )
    opened_at: datetime | None = field(default=None, nullable=True, description="开户时间")
    closed_at: datetime | None = field(default=None, nullable=True, description="销户时间")
    standing_verified: bool = field(default=False, description="工商存续核验通过")
    standing_verify_digest: str = field(default="", description="工商核验防伪摘要")
    kyc_secret_memo: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="开户内部尽调密评与受益所有人备忘（强制脱敏）",
    )
    org_id: str = field(index=True, description="企业机构标识")
    status: str = field(
        default="ACTIVE",
        choices=("ACTIVE", "FROZEN", "CLOSED"),
        choice_labels={"ACTIVE": "正常启用", "FROZEN": "风控止付冻结", "CLOSED": "已销户"},
        description="账户状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "ACTIVE": ("FROZEN", "CLOSED"),
        "FROZEN": ("ACTIVE", "CLOSED"),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "ACTIVE": "正常启用",
        "FROZEN": "风控止付冻结",
        "CLOSED": "已销户",
    }


@cn_clearing_settlement.entity(kind="ledger")
class ClearingJournalEntry(Entity):
    """全行双录清算总账分录：不可变会计凭证，逐笔借贷总额相等且过账时间严格单调非递减。"""

    entry_id: str = field(primary_key=True, auto_generate=True, id_prefix="JNL-", description="双录凭证编号")
    sequence_no: int = field(default=1, index=True, description="全行单调记账序号")
    account_id: Ref[ClearingAccount] = field(index=True, description="对公清算账号")
    voucher_no: str = field(index=True, description="关联业务凭证号")
    entry_kind: str = field(
        choices=(
            "OPENING_DEPOSIT",
            "DEPOSIT",
            "TRANSFER",
            "ESCROW_LOCK",
            "ESCROW_RELEASE",
            "ESCROW_REFUND",
            "JUDICIAL_FREEZE",
            "JUDICIAL_UNFREEZE",
            "JUDICIAL_DEBIT",
            "REVERSAL",
        ),
        choice_labels={
            "OPENING_DEPOSIT": "开户入金",
            "DEPOSIT": "对公入账",
            "TRANSFER": "实时清算划转",
            "ESCROW_LOCK": "担保托管锁资",
            "ESCROW_RELEASE": "担保托管放款",
            "ESCROW_REFUND": "担保托管退回",
            "JUDICIAL_FREEZE": "司法税务冻结",
            "JUDICIAL_UNFREEZE": "司法税务解冻",
            "JUDICIAL_DEBIT": "司法强制扣划",
            "REVERSAL": "红字差错冲正",
        },
        description="分录业务类别",
    )
    debit_subject: str = field(description="借方会计科目及账户")
    credit_subject: str = field(description="贷方会计科目及账户")
    debit_amount: Decimal = field(default=_ZERO, description="借方发生额（元）")
    credit_amount: Decimal = field(default=_ZERO, description="贷方发生额（元）")
    currency: str = field(
        default="CNY",
        choices=("CNY",),
        choice_labels={"CNY": "人民币"},
        description="结算币种",
    )
    posted_at: datetime | None = field(default=None, nullable=True, description="过账时间")
    memo: str = field(default="", description="记账摘要")


@cn_clearing_settlement.entity(kind="document")
class ClearingEscrowHold(Entity):
    """担保托管锁资单：逐户与清算户托管冻结余额严格 1:1 守恒，支持分批放款、退回与司法扣划。"""

    escrow_ref: str = field(primary_key=True, auto_generate=True, id_prefix="ESC-", description="担保托管单号")
    commitment_ref: str = field(index=True, description="关联商业承诺或合同号")
    locked_amount: Decimal = field(default=_ZERO, description="初始锁定总额（元）")
    released_amount: Decimal = field(default=_ZERO, description="累计已放款（元）")
    refunded_amount: Decimal = field(default=_ZERO, description="累计已退回（元）")
    seized_amount: Decimal = field(default=_ZERO, description="累计司法扣划（元）")
    currency: str = field(
        default="CNY",
        choices=("CNY",),
        choice_labels={"CNY": "人民币"},
        description="结算币种",
    )
    payer_account_id: Ref[ClearingAccount] = field(index=True, description="付款方清算账户")
    payee_account_id: Ref[ClearingAccount] = field(index=True, description="收款方清算账户")
    payer_org: str = field(index=True, description="付款方机构标识")
    payee_org: str = field(index=True, description="收款方机构标识")
    deposit_receipt_no: str = field(default="", index=True, description="唯一保证金进账回单号")
    maker_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="托管经办人账号")
    dispute_note: str = field(default="", description="争议暂停说明")
    created_at: datetime | None = field(default=None, nullable=True, description="锁资时间")
    status: str = field(
        default="LOCKED",
        choices=("LOCKED", "DISPUTE_PAUSED", "RELEASED_FULL", "REFUNDED", "SEIZED"),
        choice_labels={
            "LOCKED": "托管锁定中",
            "DISPUTE_PAUSED": "争议暂停放款",
            "RELEASED_FULL": "已放款结清",
            "REFUNDED": "已退回核销",
            "SEIZED": "已司法扣划结清",
        },
        description="托管状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "LOCKED": ("DISPUTE_PAUSED", "RELEASED_FULL", "REFUNDED", "SEIZED"),
        "DISPUTE_PAUSED": ("LOCKED", "REFUNDED", "SEIZED"),
        "RELEASED_FULL": (),
        "REFUNDED": (),
        "SEIZED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "LOCKED": "托管锁定中",
        "DISPUTE_PAUSED": "争议暂停放款",
        "RELEASED_FULL": "已放款结清",
        "REFUNDED": "已退回核销",
        "SEIZED": "已司法扣划结清",
    }


@cn_clearing_settlement.entity(kind="document")
class EscrowDeliveryProofLog(Entity):
    """交割验收凭证防重存证台账：全局锁定唯一交割凭证号或哈希，严防同一凭证重复请款。"""

    proof_ref: str = field(primary_key=True, description="唯一交割验收凭证号或存证哈希")
    escrow_ref: Ref[ClearingEscrowHold] = field(index=True, description="担保托管单号")
    claimed_amount: Decimal = field(default=_ZERO, description="核销放款金额（元）")
    recorded_at: datetime | None = field(default=None, nullable=True, description="核销登记时间")


@cn_clearing_settlement.entity(kind="document")
class EscrowReleaseInstruction(Entity):
    """担保托管放款复核指令单：强制经办制单与复核放行职责分离并核验唯一交割凭证。"""

    release_id: str = field(primary_key=True, auto_generate=True, id_prefix="ERL-", description="托管放款指令编号")
    escrow_ref: Ref[ClearingEscrowHold] = field(index=True, description="担保托管单号")
    claim_amount: Decimal = field(default=_ZERO, description="本次申请放款金额（元）")
    delivery_proof_ref: str = field(index=True, description="唯一交割验收凭证号或哈希")
    maker_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="放款制单经办人")
    reviewer_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="放款复核审批人")
    reject_reason: str = field(default="", description="驳回或中止作废理由")
    created_at: datetime | None = field(default=None, nullable=True, description="制单时间")
    settled_at: datetime | None = field(default=None, nullable=True, description="复核放款时间")
    status: str = field(
        default="PENDING_REVIEW",
        choices=("PENDING_REVIEW", "APPROVED_RELEASED", "REJECTED", "CANCELLED"),
        choice_labels={
            "PENDING_REVIEW": "待复核",
            "APPROVED_RELEASED": "已复核放款",
            "REJECTED": "已驳回",
            "CANCELLED": "已中止作废",
        },
        description="放款指令状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_REVIEW": ("APPROVED_RELEASED", "REJECTED", "CANCELLED"),
        "APPROVED_RELEASED": (),
        "REJECTED": (),
        "CANCELLED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_REVIEW": "待复核",
        "APPROVED_RELEASED": "已复核放款",
        "REJECTED": "已驳回",
        "CANCELLED": "已中止作废",
    }


@cn_clearing_settlement.entity(kind="document")
class ClearingTransferOrder(Entity):
    """对公实时清算划转单：支持常规过账、反洗钱大额二道防线复核拦截与红字冲正。"""

    transfer_ref: str = field(primary_key=True, auto_generate=True, id_prefix="TRF-", description="清算划转流水号")
    amount: Decimal = field(default=_ZERO, description="划转金额（元）")
    currency: str = field(
        default="CNY",
        choices=("CNY",),
        choice_labels={"CNY": "人民币"},
        description="结算币种",
    )
    from_account_id: Ref[ClearingAccount] = field(index=True, description="付款方清算账户")
    to_account_id: Ref[ClearingAccount] = field(index=True, description="收款方清算账户")
    purpose: str = field(default="对公贸易货款结算", description="付款用途摘要")
    aml_decision: str = field(
        default="NOT_REQUIRED",
        choices=("NOT_REQUIRED", "PENDING", "APPROVED", "BLOCKED"),
        choice_labels={
            "NOT_REQUIRED": "无需反洗钱复核",
            "PENDING": "待二道防线裁决",
            "APPROVED": "合规复核放行",
            "BLOCKED": "合规拦截止付",
        },
        description="反洗钱复核结论",
    )
    commitment_ref: str = field(default="", index=True, description="关联商业合同或单据号")
    from_org: str = field(index=True, description="付款方机构标识")
    to_org: str = field(index=True, description="收款方机构标识")
    channel: str = field(
        default="INTERNAL",
        choices=("INTERNAL", "FEDERATION"),
        choice_labels={"INTERNAL": "行内柜面经办", "FEDERATION": "跨机构标准协议"},
        description="发起渠道",
    )
    policy_threshold_snapshot: Decimal = field(default=DEFAULT_AML_LARGE_THRESHOLD, description="受理时反洗钱大额阈值快照（元）")
    aml_required: bool = field(default=False, description="是否触发反洗钱二道防线复核")
    aml_internal_note: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="反洗钱二道防线内部研判密评（强制脱敏）",
    )
    maker_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="清算经办人账号")
    aml_reviewer_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="反洗钱合规复核人账号")
    reversal_reviewer_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="差错冲正复核人账号")
    reversal_reason: str = field(default="", description="红字冲正理由")
    created_at: datetime | None = field(default=None, nullable=True, description="创建时间")
    settled_at: datetime | None = field(default=None, nullable=True, description="过账时间")
    status: str = field(
        default="PENDING_AML",
        choices=("PENDING_AML", "SETTLED", "AML_BLOCKED", "REVERSED"),
        choice_labels={
            "PENDING_AML": "待反洗钱复核",
            "SETTLED": "已清算过账",
            "AML_BLOCKED": "反洗钱已拦截",
            "REVERSED": "已红字冲正",
        },
        description="划转状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "PENDING_AML": ("SETTLED", "AML_BLOCKED"),
        "SETTLED": ("REVERSED",),
        "AML_BLOCKED": (),
        "REVERSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "PENDING_AML": "待反洗钱复核",
        "SETTLED": "已清算过账",
        "AML_BLOCKED": "反洗钱已拦截",
        "REVERSED": "已红字冲正",
    }


@cn_clearing_settlement.entity(kind="document")
class JudicialEnforcementOrder(Entity):
    """司法与税务协助执行文书台账：以唯一执行文书号为主键防重复执行，记录冻结、解冻与扣划。"""

    order_no: str = field(primary_key=True, description="唯一协助执行文书号")
    order_kind: str = field(
        default="FREEZE",
        choices=("FREEZE", "FORCED_DEBIT", "RULING_REFUND"),
        choice_labels={
            "FREEZE": "协助冻结",
            "FORCED_DEBIT": "协助强制扣划",
            "RULING_REFUND": "生效裁决退回托管",
        },
        description="协执类型",
    )
    issuing_authority: str = field(description="签发法院或税务机关名称")
    target_account_id: Ref[ClearingAccount] = field(index=True, description="被执行企业清算账户")
    recipient_account_id: Ref[ClearingAccount] | None = field(
        default=None,
        nullable=True,
        index=True,
        description="申请执行收款账户",
    )
    authorized_amount: Decimal = field(default=_ZERO, description="文书载明执行上限金额（元）")
    frozen_amount: Decimal = field(default=_ZERO, description="当前司法冻结余额（元）")
    unfrozen_amount: Decimal = field(default=_ZERO, description="累计已解冻或裁决退回金额（元）")
    debited_amount: Decimal = field(default=_ZERO, description="累计已强制扣划金额（元）")
    verify_digest: str = field(description="司法文书核验防伪摘要")
    officer_actor_id: str = field(default="", choice_labels=DEFAULT_OFFICER_NAMES, description="送达执行官实名账号")
    handler_actor_id: str = field(default="", choice_labels=DEFAULT_STAFF_NAMES, description="行内协执经办人账号")
    officer_ack_recorded: bool = field(default=False, description="执行官回执已签收")
    secret_case_note: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="司法协查内部涉密备注（强制脱敏）",
    )
    created_at: datetime | None = field(default=None, nullable=True, description="受理登记时间")
    status: str = field(
        default="FROZEN_ACTIVE",
        choices=("FROZEN_ACTIVE", "EXECUTED", "RELEASED"),
        choice_labels={
            "FROZEN_ACTIVE": "冻结生效中",
            "EXECUTED": "已执行完结",
            "RELEASED": "已全额解冻",
        },
        description="协执状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "FROZEN_ACTIVE": ("EXECUTED", "RELEASED"),
        "EXECUTED": (),
        "RELEASED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "FROZEN_ACTIVE": "冻结生效中",
        "EXECUTED": "已执行完结",
        "RELEASED": "已全额解冻",
    }


# =====================================================================
# 4. 全局唯一前缀协作待办（WorkItem 子类，裸 @entity 装饰）
# =====================================================================
@cn_clearing_settlement.entity
class ClearingAmlReviewWorkItem(WorkItem):
    """反洗钱二道防线复核待办：触发大额或可疑交易阈值时自动交接独立合规岗裁决。"""

    __result_model__ = AmlReviewDecisionReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="CAML-", description="反洗钱复核工单号")
    transfer_ref: Ref[ClearingTransferOrder] = field(index=True, description="清算划转流水号")
    review_title: str = field(default="", description="反洗钱复核事项摘要")
    payer_name: str = field(default="", description="付款企业全称")
    payer_org: str = field(default="", description="付款企业名称或标识")
    payee_org: str = field(default="", description="收款企业名称或标识")
    amount: Decimal = field(default=_ZERO, description="待复核交易金额（元）")
    risk_trigger: str = field(default="", description="风险预警触发依据")


@cn_clearing_settlement.entity
class ClearingEscrowReviewWorkItem(WorkItem):
    """担保托管放款复核待办：经办制单后自动流转清算复核与冲正岗执行双人复核。"""

    __result_model__ = EscrowReleaseReviewReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="CERW-", description="托管放款复核工单号")
    release_id: Ref[EscrowReleaseInstruction] = field(index=True, description="托管放款指令编号")
    escrow_ref: Ref[ClearingEscrowHold] = field(index=True, description="担保托管单号")
    review_title: str = field(default="", description="托管放款复核摘要")
    payee_name: str = field(default="", description="收款企业全称")
    payee_org: str = field(default="", description="收款企业名称或标识")
    claim_amount: Decimal = field(default=_ZERO, description="本次申请放款金额（元）")


@cn_clearing_settlement.entity
class ClearingEnforcementNoticeWorkItem(WorkItem):
    """司法与税务协助执行送达回执待办：实名定向派发至法院或税务执行官终端签收。"""

    __result_model__ = EnforcementAckReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="CENF-", description="协助执行回执工单号")
    enforcement_order_no: Ref[JudicialEnforcementOrder] = field(index=True, description="关联协助执行文书号")
    case_title: str = field(default="", description="协助执行文书号")
    officer_name: str = field(default="", description="签收执行官与签发机关")
    issuing_authority: str = field(default="", description="签发法院或税务机关")
    target_org: str = field(default="", description="被执行企业名称")
    action_amount: Decimal = field(default=_ZERO, description="本次协助执行金额（元）")


# =====================================================================
# 5. 领域共用辅助函数（纯内存逻辑，零外部 IO）
# =====================================================================
def _escrow_remaining(hold: ClearingEscrowHold) -> Decimal:
    return _q2(hold.locked_amount - hold.released_amount - hold.refunded_amount - hold.seized_amount)


def _to_escrow_dto(hold: ClearingEscrowHold) -> EscrowLockDTO:
    dto_status = "SETTLED" if hold.status == "RELEASED_FULL" else hold.status
    return EscrowLockDTO(
        escrow_ref=hold.escrow_ref,
        commitment_ref=hold.commitment_ref,
        payer_org=hold.payer_org,
        payee_org=hold.payee_org,
        locked_amount=_q2(hold.locked_amount),
        released_amount=_q2(hold.released_amount),
        refunded_amount=_q2(hold.refunded_amount),
        currency=hold.currency,
        status=dto_status,
    )


def _to_transfer_dto(order: ClearingTransferOrder) -> ClearingTransferDTO:
    return ClearingTransferDTO(
        transfer_ref=order.transfer_ref,
        commitment_ref=order.commitment_ref,
        from_org=order.from_org,
        to_org=order.to_org,
        amount=_q2(order.amount),
        currency=order.currency,
        status=order.status,
    )


def _find_primary_org_account(ctx: ReadContext, org_id: str, currency: str = "CNY") -> ClearingAccount:
    ccy = str(currency or "CNY").strip().upper()
    accts = [a for a in ctx.query(ClearingAccount, org_id=org_id, currency=ccy) if a.status != "CLOSED"]
    if not accts:
        raise InvariantError(f"未找到机构「{org_id}」的未销户 {ccy} 清算账户", code="CLEARING_ACCOUNT_NOT_FOUND")
    basics = [a for a in accts if a.account_type == "BASIC"]
    return basics[0] if basics else accts[0]


def _active_policy_limits(ctx: ReadContext) -> tuple[Decimal, Decimal]:
    actives = ctx.query(ClearingRiskPolicy, status="ACTIVE")
    if actives:
        pol = actives[0]
        return _q2(pol.aml_large_threshold), _q2(pol.max_single_transfer)
    return DEFAULT_AML_LARGE_THRESHOLD, DEFAULT_MAX_SINGLE_TRANSFER


def _next_journal_seq_and_time(tx: TxContext) -> tuple[int, datetime]:
    cur_now = _as_utc(tx.now)
    existing = tx.query(ClearingJournalEntry)
    if not existing:
        return 1, cur_now
    max_seq = max(e.sequence_no for e in existing)
    prev_times = [_as_utc(e.posted_at) for e in existing if e.posted_at is not None]
    eff_now = max([cur_now, *prev_times]) if prev_times else cur_now
    return max_seq + 1, eff_now


def _post_double_entry(
    tx: TxContext,
    *,
    account_id: str,
    voucher_no: str,
    entry_kind: str,
    debit_subject: str,
    credit_subject: str,
    amount: Decimal,
    currency: str = "CNY",
    memo: str = "",
) -> ClearingJournalEntry:
    amt = _q2(amount)
    seq_no, posted_at = _next_journal_seq_and_time(tx)
    entry = ClearingJournalEntry(
        entry_id=tx.generate_id(ClearingJournalEntry),
        sequence_no=seq_no,
        account_id=account_id,
        voucher_no=voucher_no,
        entry_kind=entry_kind,
        debit_subject=debit_subject,
        credit_subject=credit_subject,
        debit_amount=amt,
        credit_amount=amt,
        currency=currency.upper(),
        posted_at=posted_at,
        memo=memo,
    )
    tx.add(entry)
    return entry


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@cn_clearing_settlement.invariant(
    code="CLEARING_BALANCE_AND_ESCROW_CONSERVATION",
    description="全行清算户三类余额非负、销户必归零，且每户托管冻结余额严格等于该户活跃托管单未结锁定额之和",
)
def inv_clearing_balance_and_escrow_conservation(ctx: ReadContext) -> None:
    expected_escrow: dict[str, Decimal] = {}
    for hold in ctx.query(ClearingEscrowHold):
        if hold.locked_amount <= _ZERO:
            raise InvariantError(f"托管单 {hold.escrow_ref} 初始锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if hold.released_amount < _ZERO or hold.refunded_amount < _ZERO or hold.seized_amount < _ZERO:
            raise InvariantError(f"托管单 {hold.escrow_ref} 放款、退回或司法扣划额不可为负", code="NEGATIVE_ESCROW_FLOW")
        disbursed = _q2(hold.released_amount + hold.refunded_amount + hold.seized_amount)
        if disbursed > _q2(hold.locked_amount):
            raise InvariantError(f"托管单 {hold.escrow_ref} 累计释放、退回与司法扣划合计超过锁定总额", code="ESCROW_OVER_DISBURSED")
        rem = _q2(hold.locked_amount - disbursed)
        if hold.status in ("LOCKED", "DISPUTE_PAUSED"):
            expected_escrow[hold.payer_account_id] = _q2(expected_escrow.get(hold.payer_account_id, _ZERO) + rem)
        elif rem != _ZERO:
            raise InvariantError(
                f"已结清托管单 {hold.escrow_ref} 仍有剩余未结金额 {rem}，违背托管核销红线",
                code="CLOSED_ESCROW_REMAINING_NON_ZERO",
            )

    for acct in ctx.query(ClearingAccount):
        if acct.available_balance < _ZERO or acct.escrow_locked_balance < _ZERO or acct.judicial_frozen_balance < _ZERO:
            raise InvariantError(
                f"清算账户 {acct.account_id} 可用余额、托管冻结余额或司法冻结余额不可为负",
                code="CLEARING_NEGATIVE_BALANCE",
            )
        if acct.status == "CLOSED" and (
            acct.available_balance != _ZERO
            or acct.escrow_locked_balance != _ZERO
            or acct.judicial_frozen_balance != _ZERO
        ):
            raise InvariantError(
                f"已销户清算账户 {acct.account_id} 所有资金余额与冻结额必须归零",
                code="CLOSED_ACCOUNT_NON_ZERO",
            )
        exp_lock = expected_escrow.get(acct.account_id, _ZERO)
        if _q2(acct.escrow_locked_balance) != exp_lock:
            raise InvariantError(
                f"清算账户 {acct.account_id} 托管冻结余额（{acct.escrow_locked_balance}）与活跃托管单未结总额（{exp_lock}）不平",
                code="ESCROW_LEDGER_MISMATCH",
            )


@cn_clearing_settlement.invariant(
    code="DOUBLE_ENTRY_JOURNAL_CONSERVATION",
    description="每笔双录分录借贷总额严格相等、禁止同科目自记账，且全行记账台账时间严格单调非递减",
)
def inv_double_entry_journal_conservation(ctx: ReadContext) -> None:
    entries = list(ctx.query(ClearingJournalEntry))
    total_debit = _ZERO
    total_credit = _ZERO
    timed_entries: list[tuple[int, datetime, str]] = []
    for e in entries:
        if e.debit_amount <= _ZERO or e.credit_amount <= _ZERO:
            raise InvariantError(f"双录凭证 {e.entry_id} 借贷发生额必须大于零", code="JOURNAL_AMOUNT_INVALID")
        if _q2(e.debit_amount) != _q2(e.credit_amount):
            raise InvariantError(
                f"双录凭证 {e.entry_id} 借方金额（{e.debit_amount}）与贷方金额（{e.credit_amount}）不平",
                code="DOUBLE_ENTRY_IMBALANCE",
            )
        if not e.debit_subject.strip() or not e.credit_subject.strip() or e.debit_subject == e.credit_subject:
            raise InvariantError(f"双录凭证 {e.entry_id} 借贷科目缺失或相同", code="SELF_POSTING_FORBIDDEN")
        total_debit = _q2(total_debit + e.debit_amount)
        total_credit = _q2(total_credit + e.credit_amount)
        if e.posted_at is not None:
            timed_entries.append((e.sequence_no, _as_utc(e.posted_at), e.entry_id))
    if total_debit != total_credit:
        raise InvariantError(
            f"全行总账借方合计（{total_debit}）与贷方合计（{total_credit}）不平",
            code="BANK_DOUBLE_ENTRY_IMBALANCE",
        )
    timed_entries.sort(key=lambda item: item[0])
    for idx in range(1, len(timed_entries)):
        prev_seq, prev_dt, prev_id = timed_entries[idx - 1]
        cur_seq, cur_dt, cur_id = timed_entries[idx]
        if cur_dt < prev_dt:
            raise InvariantError(
                f"总账凭证 {cur_id}（序号 {cur_seq}）过账时间早于前置凭证 {prev_id}（序号 {prev_seq}），违背时间单调递增红线",
                code="LEDGER_TIMESTAMP_REGRESSION",
            )


@cn_clearing_settlement.invariant(
    code="UNIQUE_BASIC_DEPOSIT_ACCOUNT",
    description="同一企业全行最多仅允许拥有 1 个未销户的对公基本存款账户，且须通过 18 位统一社会信用代码及工商存续核验防伪摘要绑定",
)
def inv_unique_basic_deposit_account(ctx: ReadContext) -> None:
    seen_uscc: dict[str, str] = {}
    seen_org: dict[str, str] = {}
    for acct in ctx.query(ClearingAccount):
        if not validate_cn_uscc(acct.uscc):
            raise InvariantError(f"账户 {acct.account_id} 的统一社会信用代码「{acct.uscc}」校验未通过", code="INVALID_CN_USCC")
        if not acct.standing_verified:
            raise InvariantError(f"账户 {acct.account_id} 未完成开户前工商存续核验", code="STANDING_NOT_VERIFIED")
        if acct.standing_status != "good_standing":
            raise InvariantError(
                f"账户 {acct.account_id} 工商信用核验状态为非存续正常（{acct.standing_status}），严禁开立或存续",
                code="STANDING_REJECTED",
            )
        if acct.standing_verify_digest != compute_standing_verify_digest(acct.uscc):
            raise InvariantError(
                f"账户 {acct.account_id} 缺少与统一社会信用代码匹配的工商存续核验防伪摘要，严禁人工勾选绕过核验",
                code="STANDING_DIGEST_INVALID",
            )
        if acct.account_type == "BASIC" and acct.status != "CLOSED":
            norm_uscc = acct.uscc.strip().upper()
            if norm_uscc in seen_uscc:
                raise InvariantError(
                    f"企业统一社会信用代码「{norm_uscc}」已存在未销户基本存款账户 {seen_uscc[norm_uscc]}，严禁重复开立基本户",
                    code="DUPLICATE_BASIC_ACCOUNT",
                )
            seen_uscc[norm_uscc] = acct.account_id
            if acct.org_id in seen_org:
                raise InvariantError(
                    f"企业机构「{acct.org_id}」已存在未销户基本存款账户 {seen_org[acct.org_id]}，严禁重复开立基本户",
                    code="DUPLICATE_BASIC_ACCOUNT",
                )
            seen_org[acct.org_id] = acct.account_id


@cn_clearing_settlement.invariant(
    code="AML_SECOND_LINE_SEPARATION",
    description="触发反洗钱大额或可疑阈值的行内划转须经二道防线独立复核放行，一线经办严禁自批，政策参数合法且唯一生效",
)
def inv_aml_second_line_separation(ctx: ReadContext) -> None:
    active_policies = 0
    for pol in ctx.query(ClearingRiskPolicy):
        if pol.aml_large_threshold <= _ZERO or pol.max_single_transfer <= _ZERO:
            raise InvariantError(f"风控政策 {pol.policy_id} 阈值与限额必须大于零", code="POLICY_THRESHOLD_INVALID")
        if pol.status == "ACTIVE":
            active_policies += 1
    if active_policies > 1:
        raise InvariantError("全行同时仅允许存在 1 份生效中的风控政策参数", code="MULTIPLE_ACTIVE_POLICIES")

    aml_items = list(ctx.query(ClearingAmlReviewWorkItem))
    for order in ctx.query(ClearingTransferOrder):
        if order.amount <= _ZERO:
            raise InvariantError(f"清算划转单 {order.transfer_ref} 金额必须大于零", code="INVALID_TRANSFER_AMOUNT")
        if order.from_account_id == order.to_account_id:
            raise InvariantError(f"清算划转单 {order.transfer_ref} 付款账户与收款账户不得相同", code="SELF_TRANSFER_FORBIDDEN")
        if order.channel == "INTERNAL":
            if order.policy_threshold_snapshot <= _ZERO:
                raise InvariantError(f"清算划转单 {order.transfer_ref} 反洗钱阈值快照非法", code="AML_THRESHOLD_INVALID")
            if order.amount >= order.policy_threshold_snapshot and not order.aml_required:
                raise InvariantError(
                    f"行内划转单 {order.transfer_ref} 金额达反洗钱大额阈值，严禁绕过二道防线复核",
                    code="AML_THRESHOLD_BYPASSED",
                )
            if order.aml_required:
                if order.status == "SETTLED":
                    if order.aml_decision != "APPROVED" or not order.aml_reviewer_actor_id:
                        raise InvariantError(
                            f"反洗钱待审划转单 {order.transfer_ref} 未获二道防线合规放行，禁止清算过账",
                            code="AML_APPROVAL_REQUIRED",
                        )
                    if order.aml_reviewer_actor_id == order.maker_actor_id:
                        raise InvariantError(
                            f"划转单 {order.transfer_ref} 经办人与反洗钱复核人为同一人，违背二道防线职责分离红线",
                            code="AML_SELF_APPROVAL_FORBIDDEN",
                        )
                elif order.status == "PENDING_AML":
                    has_open_wi = any(
                        wi.transfer_ref == order.transfer_ref
                        and wi.to_target == "AmlComplianceRole"
                        and wi.status in ("OPEN", "IN_PROGRESS")
                        for wi in aml_items
                    )
                    if not has_open_wi:
                        raise InvariantError(
                            f"待反洗钱复核划转单 {order.transfer_ref} 缺少派发至反洗钱与风控合规岗的复核待办",
                            code="AML_WORKITEM_MISSING",
                        )
                if order.aml_decision == "BLOCKED" and order.status != "AML_BLOCKED":
                    raise InvariantError(
                        f"已遭反洗钱二道防线拦截的划转单 {order.transfer_ref} 严禁进入过账状态",
                        code="AML_BLOCKED_CANNOT_SETTLE",
                    )


@cn_clearing_settlement.invariant(
    code="JUDICIAL_ENFORCEMENT_AND_SOD_INTEGRITY",
    description="司法与税务冻结余额逐户平账、唯一执行文书不得超额扣划，托管放款严格落实制单与复核分离",
)
def inv_judicial_enforcement_and_sod_integrity(ctx: ReadContext) -> None:
    expected_judicial: dict[str, Decimal] = {}
    for order in ctx.query(JudicialEnforcementOrder):
        if order.authorized_amount <= _ZERO:
            raise InvariantError(f"协执文书 {order.order_no} 载明执行上限金额必须大于零", code="INVALID_ENFORCEMENT_AMOUNT")
        if order.frozen_amount < _ZERO or order.unfrozen_amount < _ZERO or order.debited_amount < _ZERO:
            raise InvariantError(f"协执文书 {order.order_no} 冻结、解冻或扣划金额不可为负", code="NEGATIVE_ENFORCEMENT_AMOUNT")
        if not order.verify_digest.strip():
            raise InvariantError(f"协执文书 {order.order_no} 缺少外部司法核验防伪摘要，严禁无核验执行", code="ENFORCEMENT_UNVERIFIED")
        if _q2(order.debited_amount) > _q2(order.authorized_amount):
            raise InvariantError(f"协执文书 {order.order_no} 累计扣划金额超出文书载明上限", code="ENFORCEMENT_OVER_DEBIT")
        if _q2(order.frozen_amount + order.unfrozen_amount + order.debited_amount) > _q2(order.authorized_amount):
            raise InvariantError(f"协执文书 {order.order_no} 冻结、解冻与扣划总额超出文书载明上限", code="ENFORCEMENT_OVER_LIMIT")
        if order.status == "FROZEN_ACTIVE":
            expected_judicial[order.target_account_id] = _q2(
                expected_judicial.get(order.target_account_id, _ZERO) + order.frozen_amount
            )
        elif order.frozen_amount != _ZERO:
            raise InvariantError(f"已办结协执文书 {order.order_no} 冻结余额必须归零", code="CLOSED_ENFORCEMENT_FROZEN_NON_ZERO")

    for acct in ctx.query(ClearingAccount):
        exp_j = expected_judicial.get(acct.account_id, _ZERO)
        if _q2(acct.judicial_frozen_balance) != exp_j:
            raise InvariantError(
                f"清算账户 {acct.account_id} 司法冻结余额（{acct.judicial_frozen_balance}）与生效协执文书合计（{exp_j}）不平",
                code="JUDICIAL_FREEZE_LEDGER_MISMATCH",
            )

    for inst in ctx.query(EscrowReleaseInstruction):
        if inst.claim_amount <= _ZERO:
            raise InvariantError(f"托管放款指令 {inst.release_id} 申请金额必须大于零", code="INVALID_RELEASE_AMOUNT")
        if not inst.delivery_proof_ref.strip():
            raise InvariantError(f"托管放款指令 {inst.release_id} 必须绑定交割验收凭证号", code="DELIVERY_PROOF_REQUIRED")
        if inst.status == "APPROVED_RELEASED":
            if not inst.reviewer_actor_id or inst.reviewer_actor_id == inst.maker_actor_id:
                raise InvariantError(
                    f"托管放款指令 {inst.release_id} 制单人与复核人不得为同一人",
                    code="MAKER_CHECKER_VIOLATION",
                )


# =====================================================================
# 7. 标准水平清算协议服务（实现 ClearingHouseProtocol · proto-clearing@1.0.0）
# =====================================================================
@cn_clearing_settlement.service
class StdClearingHouseService(Service, ClearingHouseProtocol):
    """标准跨机构双录清算与担保托管协议服务（仅限零信任联邦签名成员机构调用，严禁匿名访客访问）。"""

    @op(ui_hidden=True, description="锁定付款方担保托管资金：仅限联邦签名成员机构调用，防越权扣划并按托管单号幂等")
    def lock_escrow(
        self,
        tx: TxContext,
        actor: Actor,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        commitment_ref: Annotated[str, field(description="关联商业承诺或合同号")],
        payer_org: Annotated[str, field(description="付款方机构标识")],
        payee_org: Annotated[str, field(description="收款方机构标识")],
        amount: Annotated[Decimal, field(description="锁定担保托管金额（元）")],
        currency: Annotated[str, field(description="结算币种")] = "CNY",
    ) -> EscrowLockDTO:
        _require_federated_caller(
            actor,
            allowed_orgs=(payer_org,),
            action_desc="跨机构锁定担保托管资金",
            unauthorized_code="UNAUTHORIZED_PAYER_DEBIT",
            unauthorized_msg=f"越权扣划拦截：调用机构「{actor.actor_id[4:]}」无权锁定「{payer_org}」的托管资金",
        )
        existing = tx.get(ClearingEscrowHold, escrow_ref)
        if existing is not None:
            return _to_escrow_dto(existing)
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("担保托管锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if payer_org == payee_org:
            raise InvariantError("担保托管付款机构与收款机构不得相同", code="SELF_ESCROW_FORBIDDEN")
        ccy = str(currency or "CNY").strip().upper()
        payer = _find_primary_org_account(tx, payer_org, ccy)
        payee = _find_primary_org_account(tx, payee_org, ccy)
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("托管双方对公清算账户均须处于正常启用状态", code="ACCOUNT_NOT_ACTIVE")
        if payer.available_balance < amt:
            raise InvariantError(
                f"付款方「{payer_org}」可用余额（{payer.available_balance}）不足以锁定托管 {amt} 元",
                code="INSUFFICIENT_CLEARING_BALANCE",
            )
        payer.available_balance = _q2(payer.available_balance - amt)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance + amt)
        hold = ClearingEscrowHold(
            escrow_ref=escrow_ref,
            commitment_ref=commitment_ref,
            payer_account_id=payer.account_id,
            payee_account_id=payee.account_id,
            payer_org=payer_org,
            payee_org=payee_org,
            currency=ccy,
            locked_amount=amt,
            maker_actor_id=actor.actor_id,
            created_at=_as_utc(tx.now),
            status="LOCKED",
        )
        tx.add(hold)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=escrow_ref,
            entry_kind="ESCROW_LOCK",
            debit_subject=f"{payer.account_id}:可用存款",
            credit_subject=f"{payer.account_id}:担保托管冻结",
            amount=amt,
            currency=ccy,
            memo=f"跨机构协议担保锁资（承诺号：{commitment_ref}）",
        )
        return _to_escrow_dto(hold)

    @op(ui_hidden=True, description="凭交割凭证释放担保托管资金：仅限联邦签名当事机构调用，防交割凭证重复使用")
    def release_escrow(
        self,
        tx: TxContext,
        actor: Actor,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        claim_amount: Annotated[Decimal, field(description="本次申请释放放款金额（元）")],
        delivery_proof_ref: Annotated[str, field(description="唯一交割验收凭证号")] = "",
    ) -> EscrowLockDTO:
        _require_federated_caller(
            actor,
            action_desc="跨机构释放担保托管资金",
            unauthorized_code="UNAUTHORIZED_ESCROW_PARTY",
        )
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        _require_federated_caller(
            actor,
            allowed_orgs=(hold.payer_org, hold.payee_org),
            action_desc="跨机构释放担保托管资金",
            unauthorized_code="UNAUTHORIZED_ESCROW_PARTY",
            unauthorized_msg=f"越权释放拦截：调用机构「{actor.actor_id[4:]}」非托管单 {escrow_ref} 交易当事方",
        )
        if hold.status in ("RELEASED_FULL", "REFUNDED", "SEIZED"):
            return _to_escrow_dto(hold)
        if hold.status == "DISPUTE_PAUSED":
            raise InvariantError(f"托管单 {escrow_ref} 正处于争议暂停期，禁止释放放款", code="ESCROW_DISPUTE_PAUSED")
        claim = _q2(claim_amount)
        rem = _escrow_remaining(hold)
        if claim <= _ZERO or claim > rem:
            raise InvariantError(
                f"放款金额（{claim}）越界，当前剩余可释放托管余额为 {rem} 元",
                code="ESCROW_CLAIM_OUT_OF_RANGE",
            )
        clean_proof = delivery_proof_ref.strip()
        if clean_proof:
            if tx.get(EscrowDeliveryProofLog, clean_proof) is not None:
                raise InvariantError(
                    f"交割凭证「{clean_proof}」已用于历史托管放款核销，严禁重复请款",
                    code="DUPLICATE_DELIVERY_PROOF",
                )
            tx.add(
                EscrowDeliveryProofLog(
                    proof_ref=clean_proof,
                    escrow_ref=hold.escrow_ref,
                    claimed_amount=claim,
                    recorded_at=_as_utc(tx.now),
                )
            )
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        payee = tx.require(ClearingAccount, hold.payee_account_id)
        if payee.status == "CLOSED":
            raise InvariantError(f"收款清算账户 {payee.account_id} 已销户，无法入账", code="PAYEE_ACCOUNT_CLOSED")
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - claim)
        payee.available_balance = _q2(payee.available_balance + claim)
        hold.released_amount = _q2(hold.released_amount + claim)
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "RELEASED_FULL"
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=clean_proof or escrow_ref,
            entry_kind="ESCROW_RELEASE",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{payee.account_id}:可用存款",
            amount=claim,
            currency=hold.currency,
            memo=f"协议托管放款至 {hold.payee_org}（凭证：{clean_proof or '协议释放'}）",
        )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "submit_clearing_instruction",
            params={
                "transfer_ref": f"ESCREL-{hold.escrow_ref}-{clean_proof or str(hold.released_amount)}",
                "payer_account_id": payer.account_id,
                "payee_account_id": payee.account_id,
                "amount": str(claim),
                "currency": "人民币" if hold.currency == "CNY" else hold.currency,
                "purpose": f"托管放款:{hold.escrow_ref}",
                "idem_key": f"ESCREL-{hold.escrow_ref}-{clean_proof or str(hold.released_amount)}",
            },
            idempotency_key=f"ESCREL-{hold.escrow_ref}-{clean_proof or str(hold.released_amount)}",
            dead_letter_role="AmlComplianceRole",
        )
        return _to_escrow_dto(hold)

    @op(ui_hidden=True, description="将未结担保托管余额退回付款方清算账户：仅限联邦签名当事机构调用")
    def refund_escrow(
        self,
        tx: TxContext,
        actor: Actor,
        escrow_ref: Annotated[str, field(description="担保托管单号")],
        refund_amount: Annotated[Decimal, field(description="退回付款方金额（元）")],
        reason: Annotated[str, field(description="余款退回依据说明")] = "",
    ) -> EscrowLockDTO:
        _require_federated_caller(
            actor,
            action_desc="跨机构退回担保托管余款",
            unauthorized_code="UNAUTHORIZED_ESCROW_PARTY",
        )
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        _require_federated_caller(
            actor,
            allowed_orgs=(hold.payer_org, hold.payee_org),
            action_desc="跨机构退回担保托管余款",
            unauthorized_code="UNAUTHORIZED_ESCROW_PARTY",
            unauthorized_msg=f"越权退款拦截：调用机构「{actor.actor_id[4:]}」非托管单 {escrow_ref} 交易当事方",
        )
        if hold.status in ("RELEASED_FULL", "REFUNDED", "SEIZED"):
            return _to_escrow_dto(hold)
        if hold.status == "DISPUTE_PAUSED":
            raise InvariantError(f"托管单 {escrow_ref} 正处于争议暂停期，未经裁定禁止直接退款", code="ESCROW_DISPUTE_PAUSED")
        ref_amt = _q2(refund_amount)
        rem = _escrow_remaining(hold)
        if ref_amt <= _ZERO or ref_amt > rem:
            raise InvariantError(
                f"退回金额（{ref_amt}）越界，当前剩余未结托管余额为 {rem} 元",
                code="ESCROW_REFUND_OUT_OF_RANGE",
            )
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - ref_amt)
        payer.available_balance = _q2(payer.available_balance + ref_amt)
        hold.refunded_amount = _q2(hold.refunded_amount + ref_amt)
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "REFUNDED"
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=escrow_ref,
            entry_kind="ESCROW_REFUND",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{payer.account_id}:可用存款",
            amount=ref_amt,
            currency=hold.currency,
            memo=f"协议托管余款退回（事由：{reason.strip() or '托管终止退回'}）",
        )
        return _to_escrow_dto(hold)

    @op(ui_hidden=True, description="执行成员间实时原子清算划转：仅限联邦签名付款机构调用，按流水号幂等")
    def transfer_direct(
        self,
        tx: TxContext,
        actor: Actor,
        transfer_ref: Annotated[str, field(description="清算划转流水号")],
        commitment_ref: Annotated[str, field(description="关联商业合同或单据号")],
        from_org: Annotated[str, field(description="付款方机构标识")],
        to_org: Annotated[str, field(description="收款方机构标识")],
        amount: Annotated[Decimal, field(description="划转金额（元）")],
        currency: Annotated[str, field(description="结算币种")] = "CNY",
    ) -> ClearingTransferDTO:
        _require_federated_caller(
            actor,
            allowed_orgs=(from_org,),
            action_desc="跨机构实时原子清算划转",
            unauthorized_code="UNAUTHORIZED_PAYER_DEBIT",
            unauthorized_msg=f"越权扣划拦截：调用机构「{actor.actor_id[4:]}」无权划转「{from_org}」的清算资金",
        )
        existing = tx.get(ClearingTransferOrder, transfer_ref)
        if existing is not None:
            return _to_transfer_dto(existing)
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("清算划转金额必须大于零", code="INVALID_TRANSFER_AMOUNT")
        if from_org == to_org:
            raise InvariantError("付款机构与收款机构不得相同，严禁自转", code="SELF_TRANSFER_FORBIDDEN")
        ccy = str(currency or "CNY").strip().upper()
        payer = _find_primary_org_account(tx, from_org, ccy)
        payee = _find_primary_org_account(tx, to_org, ccy)
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("划转双方对公清算账户均须处于正常启用状态", code="ACCOUNT_NOT_ACTIVE")
        if payer.available_balance < amt:
            raise InvariantError(
                f"付款方「{from_org}」可用余额（{payer.available_balance}）不足以支付 {amt} 元",
                code="INSUFFICIENT_CLEARING_BALANCE",
            )
        payer.available_balance = _q2(payer.available_balance - amt)
        payee.available_balance = _q2(payee.available_balance + amt)
        aml_thr, _ = _active_policy_limits(tx)
        now = _as_utc(tx.now)
        order = ClearingTransferOrder(
            transfer_ref=transfer_ref,
            commitment_ref=commitment_ref,
            from_account_id=payer.account_id,
            to_account_id=payee.account_id,
            from_org=from_org,
            to_org=to_org,
            currency=ccy,
            amount=amt,
            purpose=f"跨机构协议实时清算:{commitment_ref}",
            channel="FEDERATION",
            policy_threshold_snapshot=aml_thr,
            aml_required=False,
            aml_decision="NOT_REQUIRED",
            maker_actor_id=actor.actor_id,
            created_at=now,
            settled_at=now,
            status="SETTLED",
        )
        tx.add(order)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=transfer_ref,
            entry_kind="TRANSFER",
            debit_subject=f"{payer.account_id}:可用存款",
            credit_subject=f"{payee.account_id}:可用存款",
            amount=amt,
            currency=ccy,
            memo=f"跨机构实时清算划转至 {to_org}",
        )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "submit_clearing_instruction",
            params={
                "transfer_ref": transfer_ref,
                "payer_account_id": payer.account_id,
                "payee_account_id": payee.account_id,
                "amount": str(amt),
                "currency": "人民币" if ccy == "CNY" else ccy,
                "purpose": order.purpose,
                "idem_key": f"TRF-{transfer_ref}",
            },
            idempotency_key=f"TRF-{transfer_ref}",
            dead_letter_role="AmlComplianceRole",
        )
        return _to_transfer_dto(order)

    @op(readonly=True, ui_hidden=True, description="查询成员机构当前可用清算资金余额：仅限联邦签名成员机构查询本机构账户")
    def get_balance(
        self,
        ctx: ReadContext,
        actor: Actor,
        org_id: Annotated[str, field(description="成员机构标识")],
        currency: Annotated[str, field(description="结算币种")] = "CNY",
    ) -> Decimal:
        _require_federated_caller(
            actor,
            allowed_orgs=(org_id,),
            action_desc="查询成员机构可用清算资金余额",
            unauthorized_code="UNAUTHORIZED_BALANCE_QUERY",
            unauthorized_msg=f"越权查询拦截：调用机构「{actor.actor_id[4:]}」无权窥探「{org_id}」的对公存款余额",
        )
        acct = _find_primary_org_account(ctx, org_id, currency)
        return _q2(acct.available_balance)


# =====================================================================
# 8. 行内核心业务服务（开户 / 清算 / 托管 / 冲正 / 协执 / 反洗钱二道防线）
# =====================================================================
@cn_clearing_settlement.service
class ClearingOperationsService(Service):
    """中国对公清算与担保托管银行行内核心作业服务。"""

    # ---------- 一、反洗钱与风控政策参数治理（二道防线合规岗） ----------
    @op(readonly=False, roles=("AmlComplianceRole", "admin"))
    def create_risk_policy(
        self,
        tx: TxContext,
        *,
        policy_name: Annotated[str, field(description="风控政策名称")],
        aml_large_threshold: Annotated[Decimal, field(description="反洗钱大额复核触发阈值（元）")] = DEFAULT_AML_LARGE_THRESHOLD,
        max_single_transfer: Annotated[Decimal, field(description="单笔清算划转限额（元）")] = DEFAULT_MAX_SINGLE_TRANSFER,
    ) -> dict[str, Any]:
        """新建风控政策草稿：登记反洗钱大额阈值与单笔清算限额。"""
        clean_name = policy_name.strip()
        if not clean_name:
            raise InvariantError("风控政策名称不能为空", code="POLICY_NAME_REQUIRED")
        thr = _q2(aml_large_threshold)
        cap = _q2(max_single_transfer)
        if thr <= _ZERO or cap <= _ZERO:
            raise InvariantError("反洗钱阈值与单笔限额均须大于零", code="POLICY_THRESHOLD_INVALID")
        pol = ClearingRiskPolicy(
            policy_id=tx.generate_id(ClearingRiskPolicy),
            policy_name=clean_name,
            aml_large_threshold=thr,
            max_single_transfer=cap,
            status="DRAFT",
        )
        tx.add(pol)
        return {"policy_id": pol.policy_id, "政策名称": pol.policy_name, "状态": "草稿"}

    @op(readonly=False, roles=("AmlComplianceRole", "admin"))
    def activate_risk_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ClearingRiskPolicy, status="DRAFT"), field(description="待发布的风控政策草稿")],
    ) -> dict[str, Any]:
        """发布生效风控政策：激活新政策并自动废止旧版生效政策。"""
        pol = tx.require(ClearingRiskPolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("仅草稿状态的风控政策可发布生效", code="POLICY_NOT_DRAFT")
        now = _as_utc(tx.now)
        for prev in tx.query(ClearingRiskPolicy, status="ACTIVE"):
            prev.status = "RETIRED"
            prev.retired_at = now
        pol.status = "ACTIVE"
        pol.effective_at = now
        return {
            "policy_id": pol.policy_id,
            "反洗钱大额阈值（元）": str(pol.aml_large_threshold),
            "状态": "生效中",
        }

    @op(readonly=False, roles=("AmlComplianceRole", "admin"), requires_confirm=True)
    def retire_risk_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ClearingRiskPolicy, status="ACTIVE"), field(description="待废止的生效风控政策")],
    ) -> dict[str, Any]:
        """废止风控政策：终止当前生效中的清算与反洗钱政策参数。"""
        pol = tx.require(ClearingRiskPolicy, policy_id)
        if pol.status != "ACTIVE":
            raise InvariantError("仅生效中的风控政策可办理废止", code="POLICY_NOT_ACTIVE")
        pol.status = "RETIRED"
        pol.retired_at = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "状态": "已废止"}

    # ---------- 二、对公账户开户、入金、止付与销户（开户运营岗） ----------
    @op(readonly=False, roles=("AccountOnboardingRole", "admin"))
    def open_corporate_account(
        self,
        tx: TxContext,
        *,
        org_id: Annotated[str, field(description="企业机构标识")],
        uscc: Annotated[str, field(description="18位统一社会信用代码")],
        org_name: Annotated[str, field(description="企业法定全称")],
        account_type: Annotated[
            str,
            field(
                choices=("BASIC", "GENERAL"),
                choice_labels={"BASIC": "基本存款账户", "GENERAL": "一般存款账户"},
                description="账户性质",
            ),
        ] = "BASIC",
        opening_balance: Annotated[Decimal, field(description="开户初始入账金额（元）")] = _ZERO,
        standing_verified: Annotated[bool, field(description="已完成工商存续与非黑名单核验")] = False,
        standing_status: Annotated[
            str,
            field(
                choices=("good_standing", "under_audit", "sanctioned", "revoked", "unregistered"),
                choice_labels={
                    "good_standing": "存续正常",
                    "under_audit": "核查中（暂停开户）",
                    "sanctioned": "失信惩戒黑名单",
                    "revoked": "已吊销或注销",
                    "unregistered": "未登记主体",
                },
                description="工商信用核验状态",
            ),
        ] = "good_standing",
        standing_verify_digest: Annotated[str, field(description="工商信用核验服务返回的防伪摘要")] = "",
        kyc_secret_memo: Annotated[str, field(description="内部开户尽调与受益所有人密评")] = "",
    ) -> dict[str, Any]:
        """开立对公结算账户：强绑定统一社会信用代码、工商存续核验防伪摘要与唯一基本户红线。"""
        clean_org = org_id.strip()
        clean_uscc = uscc.strip().upper()
        clean_name = org_name.strip()
        if not clean_org or not clean_name:
            raise InvariantError("企业机构标识与法定全称均为必填项", code="ORG_INFO_REQUIRED")
        if not validate_cn_uscc(clean_uscc):
            raise InvariantError(f"统一社会信用代码「{clean_uscc}」不符合国家 18 位编码校验规则", code="INVALID_CN_USCC")
        if not standing_verified:
            raise InvariantError("开户前必须先通过「核验企业工商存续状态」服务确认企业存续正常", code="STANDING_NOT_VERIFIED")
        if standing_status != "good_standing":
            st_zh = {
                "under_audit": "核查中（暂停开户）",
                "sanctioned": "失信惩戒黑名单",
                "revoked": "已吊销或注销",
                "unregistered": "未登记主体",
            }.get(standing_status, "异常状态")
            raise InvariantError(
                f"企业工商信用状态为「{st_zh}」，仅「存续正常」主体可开立对公结算账户",
                code="STANDING_REJECTED",
            )
        expected_digest = compute_standing_verify_digest(clean_uscc)
        clean_digest = standing_verify_digest.strip()
        if not clean_digest or clean_digest != expected_digest:
            raise InvariantError(
                "缺少与本企业 18 位统一社会信用代码匹配的工商核验防伪摘要，请先调用「核验企业工商存续状态」获取合法防伪摘要，严禁人工勾选绕过核验",
                code="STANDING_DIGEST_INVALID",
            )
        if account_type not in ("BASIC", "GENERAL"):
            raise InvariantError("账户性质仅支持基本存款账户或一般存款账户", code="INVALID_ACCOUNT_TYPE")
        if account_type == "BASIC":
            for ex in tx.query(ClearingAccount, account_type="BASIC"):
                if ex.status != "CLOSED" and (ex.uscc.upper() == clean_uscc or ex.org_id == clean_org):
                    raise InvariantError(
                        f"该企业已存在未销户基本存款账户 {ex.account_id}，严禁重复开立第二个基本户",
                        code="DUPLICATE_BASIC_ACCOUNT",
                    )
        bal = _q2(opening_balance)
        if bal < _ZERO:
            raise InvariantError("开户初始入账金额不可为负", code="NEGATIVE_OPENING_BALANCE")
        acct = ClearingAccount(
            account_id=tx.generate_id(ClearingAccount),
            org_id=clean_org,
            uscc=clean_uscc,
            org_name=clean_name,
            account_type=account_type,
            currency="CNY",
            available_balance=bal,
            escrow_locked_balance=_ZERO,
            judicial_frozen_balance=_ZERO,
            standing_status="good_standing",
            standing_verified=True,
            standing_verify_digest=clean_digest,
            kyc_secret_memo=kyc_secret_memo.strip() or None,
            opened_at=_as_utc(tx.now),
            status="ACTIVE",
        )
        tx.add(acct)
        if bal > _ZERO:
            _post_double_entry(
                tx,
                account_id=acct.account_id,
                voucher_no=f"OPEN-{acct.account_id}",
                entry_kind="OPENING_DEPOSIT",
                debit_subject="人行清算备付金总账:存放入金",
                credit_subject=f"{acct.account_id}:可用存款",
                amount=bal,
                currency="CNY",
                memo=f"对公账户开户初始入金（{clean_name}）",
            )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "report_account_filing",
            params={
                "account_id": acct.account_id,
                "org_uscc": clean_uscc,
                "org_name": clean_name,
                "account_type": "基本存款账户" if account_type == "BASIC" else "一般存款账户",
                "filing_kind": "开户报备",
                "idem_key": f"FILING-OPEN-{acct.account_id}",
            },
            idempotency_key=f"FILING-OPEN-{acct.account_id}",
            dead_letter_role="AmlComplianceRole",
        )
        return {
            "account_id": acct.account_id,
            "企业名称": acct.org_name,
            "账户性质": "基本存款账户" if account_type == "BASIC" else "一般存款账户",
            "可用余额（元）": str(acct.available_balance),
            "状态": "正常启用",
        }

    @op(readonly=False, roles=("AccountOnboardingRole", "admin"))
    def deposit_funds(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="正常启用的对公清算账户")],
        amount: Annotated[Decimal, field(description="入账资金金额（元）")],
        voucher_no: Annotated[str, field(description="资金入账凭证号")],
    ) -> dict[str, Any]:
        """登记对公资金入账：增加账户可用余额并生成借贷平衡总账分录。"""
        acct = tx.require(ClearingAccount, account_id)
        if acct.status != "ACTIVE":
            raise InvariantError("仅正常启用状态的对公账户可受理资金入账", code="ACCOUNT_NOT_ACTIVE")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("入账金额必须大于零", code="INVALID_DEPOSIT_AMOUNT")
        vno = voucher_no.strip()
        if not vno:
            raise InvariantError("资金入账必须填写有效凭证号", code="VOUCHER_NO_REQUIRED")
        acct.available_balance = _q2(acct.available_balance + amt)
        _post_double_entry(
            tx,
            account_id=acct.account_id,
            voucher_no=vno,
            entry_kind="DEPOSIT",
            debit_subject="人行清算备付金总账:跨行来账",
            credit_subject=f"{acct.account_id}:可用存款",
            amount=amt,
            currency=acct.currency,
            memo=f"对公资金入账（凭证：{vno}）",
        )
        return {"account_id": acct.account_id, "可用余额（元）": str(acct.available_balance)}

    @op(readonly=False, roles=("AccountOnboardingRole", "AmlComplianceRole", "admin"))
    def freeze_account_risk(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="正常启用的对公清算账户")],
        reason: Annotated[str, field(description="风控止付冻结事由")],
    ) -> dict[str, Any]:
        """风控止付冻结账户：暂停该对公账户对外划转与新设托管。"""
        acct = tx.require(ClearingAccount, account_id)
        if acct.status != "ACTIVE":
            raise InvariantError("仅正常启用状态的对公账户可办理风控冻结", code="ACCOUNT_NOT_ACTIVE")
        if not reason.strip():
            raise InvariantError("办理风控冻结必须写明合规依据或事由", code="FREEZE_REASON_REQUIRED")
        acct.status = "FROZEN"
        return {"account_id": acct.account_id, "状态": "风控止付冻结"}

    @op(readonly=False, roles=("AccountOnboardingRole", "AmlComplianceRole", "admin"))
    def unfreeze_account_risk(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(ClearingAccount, status="FROZEN"), field(description="风控止付冻结中的对公账户")],
        reason: Annotated[str, field(description="风险解除恢复启用依据")],
    ) -> dict[str, Any]:
        """解除风控止付冻结：恢复对公账户正常清算状态。"""
        acct = tx.require(ClearingAccount, account_id)
        if acct.status != "FROZEN":
            raise InvariantError("仅风控冻结状态的对公账户可解除冻结", code="ACCOUNT_NOT_FROZEN")
        if not reason.strip():
            raise InvariantError("解除风控冻结必须写明核查解除依据", code="UNFREEZE_REASON_REQUIRED")
        acct.status = "ACTIVE"
        return {"account_id": acct.account_id, "状态": "正常启用"}

    @op(readonly=False, roles=("AccountOnboardingRole", "admin"), requires_confirm=True)
    def close_corporate_account(
        self,
        tx: TxContext,
        *,
        account_id: Annotated[Ref.where(ClearingAccount, status__ne="CLOSED"), field(description="待销户的对公清算账户")],
        reason: Annotated[str, field(description="销户申请依据或说明")] = "企业申请撤销结算账户",
    ) -> dict[str, Any]:
        """办理对公账户销户：强制校验三类余额全归零且无在途单据后销户报备。"""
        acct = tx.require(ClearingAccount, account_id)
        if acct.status == "CLOSED":
            raise InvariantError("该对公清算账户已办理销户", code="ACCOUNT_ALREADY_CLOSED")
        if (
            acct.available_balance != _ZERO
            or acct.escrow_locked_balance != _ZERO
            or acct.judicial_frozen_balance != _ZERO
        ):
            raise InvariantError(
                "账户尚存可用余额、担保托管冻结额或司法冻结额，余额未归零严禁销户",
                code="CLOSE_ACCOUNT_NON_ZERO",
            )
        pending_aml = tx.query(ClearingTransferOrder, from_account_id=acct.account_id, status="PENDING_AML")
        if pending_aml:
            raise InvariantError("账户存在尚未办结的反洗钱复核划转单，禁止销户", code="CLOSE_HAS_PENDING_TRANSFER")
        acct.status = "CLOSED"
        acct.closed_at = _as_utc(tx.now)
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "report_account_filing",
            params={
                "account_id": acct.account_id,
                "org_uscc": acct.uscc,
                "org_name": acct.org_name,
                "account_type": "基本存款账户" if acct.account_type == "BASIC" else "一般存款账户",
                "filing_kind": "销户报备",
                "idem_key": f"FILING-CLOSE-{acct.account_id}",
            },
            idempotency_key=f"FILING-CLOSE-{acct.account_id}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"account_id": acct.account_id, "销户说明": reason.strip(), "状态": "已销户"}

    # ---------- 三、行内清算划转与反洗钱二道防线复核 ----------
    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def submit_internal_transfer(
        self,
        tx: TxContext,
        *,
        from_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="付款方对公清算账户")],
        to_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="收款方对公清算账户")],
        amount: Annotated[Decimal, field(description="本次划转金额（元）")],
        purpose: Annotated[str, field(description="付款用途与交易背景摘要")],
        commitment_ref: Annotated[str, field(description="关联合同或业务单据号")] = "",
        suspicious_flag: Annotated[bool, field(description="监测到异常拆分或可疑交易特征")] = False,
    ) -> dict[str, Any]:
        """发起行内清算划转：达大额或可疑阈值自动挂起并派单二道防线合规复核。"""
        payer = tx.require(ClearingAccount, from_account_id)
        payee = tx.require(ClearingAccount, to_account_id)
        if payer.account_id == payee.account_id:
            raise InvariantError("付款账户与收款账户不得相同，严禁自转", code="SELF_TRANSFER_FORBIDDEN")
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("划转双方清算账户均须处于正常启用状态", code="ACCOUNT_NOT_ACTIVE")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("清算划转金额必须大于零", code="INVALID_TRANSFER_AMOUNT")
        aml_threshold, max_single = _active_policy_limits(tx)
        if amt > max_single:
            raise InvariantError(f"单笔划转金额 {amt} 超过全行单笔清算限额 {max_single} 元", code="SINGLE_TRANSFER_LIMIT_EXCEEDED")
        if payer.available_balance < amt:
            raise InvariantError(
                f"付款账户 {payer.account_id} 可用余额（{payer.available_balance}）不足支付 {amt} 元",
                code="INSUFFICIENT_CLEARING_BALANCE",
            )
        clean_purpose = purpose.strip()
        if not clean_purpose:
            raise InvariantError("必须填写付款用途与交易背景摘要", code="PURPOSE_REQUIRED")

        need_aml = bool(suspicious_flag or amt >= aml_threshold)
        now = _as_utc(tx.now)
        transfer_ref = tx.generate_id(ClearingTransferOrder)

        if need_aml:
            trigger_desc = "触发可疑交易人工预警" if suspicious_flag else f"达到大额监测阈值 {aml_threshold:,.2f} 元"
            order = ClearingTransferOrder(
                transfer_ref=transfer_ref,
                commitment_ref=commitment_ref.strip() or transfer_ref,
                from_account_id=payer.account_id,
                to_account_id=payee.account_id,
                from_org=payer.org_id,
                to_org=payee.org_id,
                currency=payer.currency,
                amount=amt,
                purpose=clean_purpose,
                channel="INTERNAL",
                policy_threshold_snapshot=aml_threshold,
                aml_required=True,
                aml_decision="PENDING",
                maker_actor_id=tx.actor.actor_id,
                created_at=now,
                status="PENDING_AML",
            )
            tx.add(order)
            wi = ClearingAmlReviewWorkItem(
                item_id=tx.generate_id(ClearingAmlReviewWorkItem),
                transfer_ref=order.transfer_ref,
                review_title=f"{order.transfer_ref}·{amt:,.2f}元",
                payer_name=payer.org_name,
                payer_org=payer.org_name,
                payee_org=payee.org_name,
                amount=amt,
                risk_trigger=trigger_desc,
                from_role=tx.actor.role,
                to_target="AmlComplianceRole",
                reply_role="ClearingEscrowOperatorRole",
                operation="反洗钱复核",
                summary=f"【反洗钱复核】{payer.org_name} → {payee.org_name} · {amt:,.2f} 元（{trigger_desc}）",
                payload={
                    "清算流水号": order.transfer_ref,
                    "付款企业": payer.org_name,
                    "收款企业": payee.org_name,
                    "交易金额（元）": str(amt),
                    "付款用途": clean_purpose,
                    "预警触发依据": trigger_desc,
                },
            )
            tx.add(wi)
            return {
                "transfer_ref": order.transfer_ref,
                "反洗钱复核工单号": wi.item_id,
                "状态": "待反洗钱复核",
                "预警原因": trigger_desc,
            }

        payer.available_balance = _q2(payer.available_balance - amt)
        payee.available_balance = _q2(payee.available_balance + amt)
        order = ClearingTransferOrder(
            transfer_ref=transfer_ref,
            commitment_ref=commitment_ref.strip() or transfer_ref,
            from_account_id=payer.account_id,
            to_account_id=payee.account_id,
            from_org=payer.org_id,
            to_org=payee.org_id,
            currency=payer.currency,
            amount=amt,
            purpose=clean_purpose,
            channel="INTERNAL",
            policy_threshold_snapshot=aml_threshold,
            aml_required=False,
            aml_decision="NOT_REQUIRED",
            maker_actor_id=tx.actor.actor_id,
            created_at=now,
            settled_at=now,
            status="SETTLED",
        )
        tx.add(order)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=order.transfer_ref,
            entry_kind="TRANSFER",
            debit_subject=f"{payer.account_id}:可用存款",
            credit_subject=f"{payee.account_id}:可用存款",
            amount=amt,
            currency=payer.currency,
            memo=f"行内实时清算划转至 {payee.org_name}（{clean_purpose}）",
        )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "submit_clearing_instruction",
            params={
                "transfer_ref": order.transfer_ref,
                "payer_account_id": payer.account_id,
                "payee_account_id": payee.account_id,
                "amount": str(amt),
                "currency": "人民币" if payer.currency == "CNY" else payer.currency,
                "purpose": clean_purpose,
                "idem_key": f"TRF-{order.transfer_ref}",
            },
            idempotency_key=f"TRF-{order.transfer_ref}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"transfer_ref": order.transfer_ref, "划转金额（元）": str(amt), "状态": "已清算过账"}

    @op(readonly=False, roles=("AmlComplianceRole", "admin"))
    def approve_aml_transfer(
        self,
        tx: TxContext,
        *,
        transfer_ref: Annotated[Ref.where(ClearingTransferOrder, status="PENDING_AML"), field(description="待反洗钱复核的清算划转单")],
        aml_internal_note: Annotated[str, field(description="二道防线内部反洗钱核查密评")] = "经核验合同发票与交易背景真实合规，准予放行",
    ) -> dict[str, Any]:
        """反洗钱复核放行：由独立二道防线核准过账、记双录分录并外发人行清算指令。"""
        order = tx.require(ClearingTransferOrder, transfer_ref)
        if order.status != "PENDING_AML":
            raise InvariantError("仅待反洗钱复核状态的划转单可执行放行", code="TRANSFER_NOT_PENDING_AML")
        if tx.actor.actor_id == order.maker_actor_id:
            raise InvariantError("一线清算经办人严禁自批反洗钱复核单", code="AML_SELF_APPROVAL_FORBIDDEN")
        payer = tx.require(ClearingAccount, order.from_account_id)
        payee = tx.require(ClearingAccount, order.to_account_id)
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("交易双方清算账户当前非正常启用状态，禁止放行", code="ACCOUNT_NOT_ACTIVE")
        if payer.available_balance < order.amount:
            raise InvariantError("付款方当前可用余额不足，无法放行划转", code="INSUFFICIENT_CLEARING_BALANCE")
        payer.available_balance = _q2(payer.available_balance - order.amount)
        payee.available_balance = _q2(payee.available_balance + order.amount)
        order.aml_decision = "APPROVED"
        order.aml_reviewer_actor_id = tx.actor.actor_id
        order.aml_internal_note = aml_internal_note.strip() or "二道防线反洗钱核查通过"
        order.settled_at = _as_utc(tx.now)
        order.status = "SETTLED"
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=order.transfer_ref,
            entry_kind="TRANSFER",
            debit_subject=f"{payer.account_id}:可用存款",
            credit_subject=f"{payee.account_id}:可用存款",
            amount=order.amount,
            currency=order.currency,
            memo=f"反洗钱复核放行清算至 {payee.org_name}",
        )
        for wi in tx.query(ClearingAmlReviewWorkItem, transfer_ref=order.transfer_ref):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = "二道防线合规复核放行"
                wi.result_payload = {
                    "approved": True,
                    "risk_level": "低风险已核验",
                    "decision_note": "交易背景核验合规，准予清算放行",
                }
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "submit_clearing_instruction",
            params={
                "transfer_ref": order.transfer_ref,
                "payer_account_id": payer.account_id,
                "payee_account_id": payee.account_id,
                "amount": str(order.amount),
                "currency": "人民币" if order.currency == "CNY" else order.currency,
                "purpose": order.purpose,
                "idem_key": f"TRF-{order.transfer_ref}",
            },
            idempotency_key=f"TRF-{order.transfer_ref}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"transfer_ref": order.transfer_ref, "状态": "已清算过账"}

    @op(readonly=False, roles=("AmlComplianceRole", "admin"), requires_confirm=True)
    def block_aml_transfer(
        self,
        tx: TxContext,
        *,
        transfer_ref: Annotated[Ref.where(ClearingTransferOrder, status="PENDING_AML"), field(description="待反洗钱复核的清算划转单")],
        risk_level: Annotated[str, field(description="风险等级判定")] = "高风险可疑",
        aml_internal_note: Annotated[str, field(description="二道防线拦截密评与可疑事由")] = "疑似化整为零拆分交易，缺乏真实贸易背景，予以拦截上报",
        freeze_payer_account: Annotated[bool, field(description="是否同步止付冻结付款账户")] = False,
    ) -> dict[str, Any]:
        """反洗钱复核拦截：阻断可疑交易过账、报送可疑交易报告并可同步止付冻结付款户。"""
        order = tx.require(ClearingTransferOrder, transfer_ref)
        if order.status != "PENDING_AML":
            raise InvariantError("仅待反洗钱复核状态的划转单可执行拦截", code="TRANSFER_NOT_PENDING_AML")
        if tx.actor.actor_id == order.maker_actor_id:
            raise InvariantError("一线清算经办人严禁自审反洗钱拦截单", code="AML_SELF_APPROVAL_FORBIDDEN")
        note = aml_internal_note.strip()
        if not note:
            raise InvariantError("拦截可疑交易必须填写反洗钱研判依据", code="AML_NOTE_REQUIRED")
        order.aml_decision = "BLOCKED"
        order.aml_reviewer_actor_id = tx.actor.actor_id
        order.aml_internal_note = note
        order.status = "AML_BLOCKED"
        if freeze_payer_account:
            payer = tx.require(ClearingAccount, order.from_account_id)
            if payer.status == "ACTIVE":
                payer.status = "FROZEN"
        for wi in tx.query(ClearingAmlReviewWorkItem, transfer_ref=order.transfer_ref):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"二道防线反洗钱拦截（{risk_level}）"
                wi.result_payload = {
                    "approved": False,
                    "risk_level": risk_level,
                    "decision_note": "触发反洗钱高风险拦截并已上报监管",
                }
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "report_aml_suspicious",
            params={
                "transfer_ref": order.transfer_ref,
                "payer_org": order.from_org,
                "amount": str(order.amount),
                "risk_level": risk_level,
                "reason": "反洗钱二道防线拦截上报",
                "idem_key": f"AML-{order.transfer_ref}",
            },
            idempotency_key=f"AML-{order.transfer_ref}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"transfer_ref": order.transfer_ref, "状态": "反洗钱已拦截"}

    @op(readonly=False, roles=("ClearingReviewReversalRole", "admin"), requires_confirm=True)
    def reverse_settled_transfer(
        self,
        tx: TxContext,
        *,
        transfer_ref: Annotated[Ref.where(ClearingTransferOrder, status="SETTLED"), field(description="已清算过账待冲正的划转流水")],
        reason: Annotated[str, field(description="差错红字冲正依据说明")],
    ) -> dict[str, Any]:
        """红字冲正已过账清算流水：登记等额反向双录凭证，绝不篡改历史分录。"""
        order = tx.require(ClearingTransferOrder, transfer_ref)
        if order.status != "SETTLED":
            raise InvariantError("仅已清算过账状态的流水可执行红字冲正", code="TRANSFER_NOT_SETTLED")
        if tx.actor.role != "admin" and tx.actor.actor_id == order.maker_actor_id:
            raise InvariantError("原清算经办人不得自行办理差错冲正，须由独立复核冲正岗执行", code="REVERSAL_SOD_VIOLATION")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("差错红字冲正必须写明冲正事由", code="REVERSAL_REASON_REQUIRED")
        payer = tx.require(ClearingAccount, order.from_account_id)
        payee = tx.require(ClearingAccount, order.to_account_id)
        if payee.available_balance < order.amount:
            raise InvariantError("收款账户可用余额不足，无法执行全额红字冲正", code="REVERSE_INSUFFICIENT_FUNDS")
        payee.available_balance = _q2(payee.available_balance - order.amount)
        payer.available_balance = _q2(payer.available_balance + order.amount)
        order.reversal_reviewer_actor_id = tx.actor.actor_id
        order.reversal_reason = clean_reason
        order.status = "REVERSED"
        _post_double_entry(
            tx,
            account_id=payee.account_id,
            voucher_no=f"REV-{order.transfer_ref}",
            entry_kind="REVERSAL",
            debit_subject=f"{payee.account_id}:可用存款",
            credit_subject=f"{payer.account_id}:可用存款",
            amount=order.amount,
            currency=order.currency,
            memo=f"差错红字冲正原流水 {order.transfer_ref}（{clean_reason}）",
        )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "record_transfer_reversal",
            params={
                "transfer_ref": order.transfer_ref,
                "reversal_ref": f"REV-{order.transfer_ref}",
                "amount": str(order.amount),
                "reason": clean_reason,
                "idem_key": f"REV-{order.transfer_ref}",
            },
            idempotency_key=f"REV-{order.transfer_ref}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"transfer_ref": order.transfer_ref, "状态": "已红字冲正"}

    # ---------- 四、行内担保托管锁资、制单复核分批放款、退回与争议暂停 ----------
    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def lock_corporate_escrow(
        self,
        tx: TxContext,
        *,
        payer_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="付款委托方清算账户")],
        payee_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="收款受益方清算账户")],
        commitment_ref: Annotated[str, field(description="关联交易合同或承诺号")],
        deposit_receipt_no: Annotated[str, field(description="唯一保证金进账回单号")],
        amount: Annotated[Decimal, field(description="本次锁定担保托管金额（元）")],
    ) -> dict[str, Any]:
        """办理担保托管锁资：校验唯一进账回单号防重复质押，锁定可用余额并记双录分录。"""
        payer = tx.require(ClearingAccount, payer_account_id)
        payee = tx.require(ClearingAccount, payee_account_id)
        if payer.account_id == payee.account_id:
            raise InvariantError("担保托管付款账户与收款账户不得相同", code="SELF_ESCROW_FORBIDDEN")
        if payer.status != "ACTIVE" or payee.status != "ACTIVE":
            raise InvariantError("托管双方清算账户均须处于正常启用状态", code="ACCOUNT_NOT_ACTIVE")
        rcpt = deposit_receipt_no.strip()
        if not rcpt:
            raise InvariantError("行内担保托管锁资必须绑定唯一保证金进账回单号", code="DEPOSIT_RECEIPT_REQUIRED")
        if tx.query(ClearingEscrowHold, deposit_receipt_no=rcpt):
            raise InvariantError(f"保证金进账回单号「{rcpt}」已绑定历史托管单，严禁同一回单重复质押", code="DUPLICATE_DEPOSIT_RECEIPT")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("担保托管锁定金额必须大于零", code="INVALID_ESCROW_AMOUNT")
        if payer.available_balance < amt:
            raise InvariantError("付款账户可用余额不足，无法完成托管锁资", code="INSUFFICIENT_CLEARING_BALANCE")
        payer.available_balance = _q2(payer.available_balance - amt)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance + amt)
        hold = ClearingEscrowHold(
            escrow_ref=tx.generate_id(ClearingEscrowHold),
            commitment_ref=commitment_ref.strip() or rcpt,
            payer_account_id=payer.account_id,
            payee_account_id=payee.account_id,
            payer_org=payer.org_id,
            payee_org=payee.org_id,
            deposit_receipt_no=rcpt,
            currency=payer.currency,
            locked_amount=amt,
            maker_actor_id=tx.actor.actor_id,
            created_at=_as_utc(tx.now),
            status="LOCKED",
        )
        tx.add(hold)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=hold.escrow_ref,
            entry_kind="ESCROW_LOCK",
            debit_subject=f"{payer.account_id}:可用存款",
            credit_subject=f"{payer.account_id}:担保托管冻结",
            amount=amt,
            currency=payer.currency,
            memo=f"担保托管锁资（进账回单：{rcpt}）",
        )
        return {"escrow_ref": hold.escrow_ref, "锁定金额（元）": str(amt), "状态": "托管锁定中"}

    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def submit_escrow_release(
        self,
        tx: TxContext,
        *,
        escrow_ref: Annotated[Ref.where(ClearingEscrowHold, status="LOCKED"), field(description="锁定中的担保托管单")],
        claim_amount: Annotated[Decimal, field(description="本次申请分批或全额放款金额（元）")],
        delivery_proof_ref: Annotated[str, field(description="唯一交割验收凭证号或存证哈希")],
    ) -> dict[str, Any]:
        """制单提交托管放款：校验交割凭证唯一性与剩余托管额，并派单复核岗双人复核。"""
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "LOCKED":
            raise InvariantError("仅托管锁定中状态的托管单可提交放款制单", code="ESCROW_NOT_LOCKED")
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        if payer.status != "ACTIVE":
            raise InvariantError("付款账户处于止付冻结状态，禁止提交托管放款", code="PAYER_ACCOUNT_FROZEN")
        if tx.query(JudicialEnforcementOrder, target_account_id=payer.account_id, status="FROZEN_ACTIVE"):
            raise InvariantError("付款账户存在生效中的司法或税务冻结令，严禁提交托管放款指令", code="JUDICIAL_FREEZE_BLOCKS_RELEASE")
        proof = delivery_proof_ref.strip()
        if not proof:
            raise InvariantError("提交托管放款必须提供唯一交割验收凭证号或存证哈希", code="DELIVERY_PROOF_REQUIRED")
        if tx.get(EscrowDeliveryProofLog, proof) is not None or any(
            x.status in ("PENDING_REVIEW", "APPROVED_RELEASED") for x in tx.query(EscrowReleaseInstruction, delivery_proof_ref=proof)
        ):
            raise InvariantError(f"交割验收凭证「{proof}」已被使用，严禁重复请款骗取托管资金", code="DUPLICATE_DELIVERY_PROOF")
        amt = _q2(claim_amount)
        rem = _escrow_remaining(hold)
        pending_amt = _q2(
            sum(
                (x.claim_amount for x in tx.query(EscrowReleaseInstruction, escrow_ref=hold.escrow_ref, status="PENDING_REVIEW")),
                _ZERO,
            )
        )
        if amt <= _ZERO or amt + pending_amt > rem:
            raise InvariantError(
                f"本次与在途放款合计（{_q2(amt + pending_amt)}）超出剩余未结托管额（{rem}）",
                code="ESCROW_CLAIM_OUT_OF_RANGE",
            )
        inst = EscrowReleaseInstruction(
            release_id=tx.generate_id(EscrowReleaseInstruction),
            escrow_ref=hold.escrow_ref,
            claim_amount=amt,
            delivery_proof_ref=proof,
            maker_actor_id=tx.actor.actor_id,
            created_at=_as_utc(tx.now),
            status="PENDING_REVIEW",
        )
        tx.add(inst)
        payee = tx.require(ClearingAccount, hold.payee_account_id)
        wi = ClearingEscrowReviewWorkItem(
            item_id=tx.generate_id(ClearingEscrowReviewWorkItem),
            release_id=inst.release_id,
            escrow_ref=hold.escrow_ref,
            review_title=f"{hold.escrow_ref}·{amt:,.2f}元",
            payee_name=payee.org_name,
            payee_org=payee.org_name,
            claim_amount=amt,
            from_role=tx.actor.role,
            to_target="ClearingReviewReversalRole",
            reply_role="ClearingEscrowOperatorRole",
            operation="托管放款复核",
            summary=f"【托管放款复核】托管单 {hold.escrow_ref} · 收款方 {payee.org_name} · 放款 {amt:,.2f} 元 · 凭证 {proof}",
            payload={
                "放款指令编号": inst.release_id,
                "担保托管单号": hold.escrow_ref,
                "收款企业": payee.org_name,
                "申请放款金额（元）": str(amt),
                "交割验收凭证号": proof,
            },
        )
        tx.add(wi)
        return {"release_id": inst.release_id, "复核工单号": wi.item_id, "状态": "待复核"}

    @op(readonly=False, roles=("ClearingReviewReversalRole", "admin"))
    def approve_escrow_release(
        self,
        tx: TxContext,
        *,
        release_id: Annotated[Ref.where(EscrowReleaseInstruction, status="PENDING_REVIEW"), field(description="待复核的托管放款指令")],
        review_note: Annotated[str, field(description="复核审批意见")] = "交割凭证唯一且余额相符，同意放款",
    ) -> dict[str, Any]:
        """复核放行托管放款：强制制单复核分离，核销凭证、扣减托管冻结并外发人行清算。"""
        inst = tx.require(EscrowReleaseInstruction, release_id)
        if inst.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的托管放款指令可执行放行", code="RELEASE_NOT_PENDING")
        if tx.actor.actor_id == inst.maker_actor_id:
            raise InvariantError("托管放款制单人与复核人不得为同一人", code="MAKER_CHECKER_VIOLATION")
        hold = tx.require(ClearingEscrowHold, inst.escrow_ref)
        if hold.status != "LOCKED":
            raise InvariantError("关联托管单已处于争议暂停或结清态，严禁放款", code="ESCROW_NOT_LOCKED")
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        payee = tx.require(ClearingAccount, hold.payee_account_id)
        if tx.query(JudicialEnforcementOrder, target_account_id=payer.account_id, status="FROZEN_ACTIVE"):
            raise InvariantError("付款账户已生效司法冻结令，禁止放行托管放款", code="JUDICIAL_FREEZE_BLOCKS_RELEASE")
        if tx.get(EscrowDeliveryProofLog, inst.delivery_proof_ref) is not None:
            raise InvariantError(f"交割凭证「{inst.delivery_proof_ref}」已被核销，严禁重复放款", code="DUPLICATE_DELIVERY_PROOF")
        rem = _escrow_remaining(hold)
        if inst.claim_amount > rem:
            raise InvariantError("放款金额超过当前托管单剩余未结金额", code="ESCROW_CLAIM_OUT_OF_RANGE")
        now = _as_utc(tx.now)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - inst.claim_amount)
        payee.available_balance = _q2(payee.available_balance + inst.claim_amount)
        hold.released_amount = _q2(hold.released_amount + inst.claim_amount)
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "RELEASED_FULL"
        inst.reviewer_actor_id = tx.actor.actor_id
        inst.settled_at = now
        inst.status = "APPROVED_RELEASED"
        tx.add(
            EscrowDeliveryProofLog(
                proof_ref=inst.delivery_proof_ref,
                escrow_ref=hold.escrow_ref,
                claimed_amount=inst.claim_amount,
                recorded_at=now,
            )
        )
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=inst.release_id,
            entry_kind="ESCROW_RELEASE",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{payee.account_id}:可用存款",
            amount=inst.claim_amount,
            currency=hold.currency,
            memo=f"托管放款复核通过（凭证：{inst.delivery_proof_ref}）",
        )
        for wi in tx.query(ClearingEscrowReviewWorkItem, release_id=inst.release_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = review_note.strip() or "复核通过并放款"
                wi.result_payload = {
                    "approved": True,
                    "proof_checked": True,
                    "review_note": wi.resolution,
                }
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "submit_clearing_instruction",
            params={
                "transfer_ref": inst.release_id,
                "payer_account_id": payer.account_id,
                "payee_account_id": payee.account_id,
                "amount": str(inst.claim_amount),
                "currency": "人民币" if hold.currency == "CNY" else hold.currency,
                "purpose": f"托管分批放款:{hold.escrow_ref}",
                "idem_key": f"ERL-{inst.release_id}",
            },
            idempotency_key=f"ERL-{inst.release_id}",
            dead_letter_role="AmlComplianceRole",
        )
        return {
            "release_id": inst.release_id,
            "escrow_ref": hold.escrow_ref,
            "剩余托管额（元）": str(_escrow_remaining(hold)),
            "状态": "已复核放款",
        }

    @op(readonly=False, roles=("ClearingReviewReversalRole", "admin"))
    def reject_escrow_release(
        self,
        tx: TxContext,
        *,
        release_id: Annotated[Ref.where(EscrowReleaseInstruction, status="PENDING_REVIEW"), field(description="待复核的托管放款指令")],
        reason: Annotated[str, field(description="复核驳回理由")],
    ) -> dict[str, Any]:
        """驳回托管放款指令：不扣减托管冻结额并同步销项复核待办。"""
        inst = tx.require(EscrowReleaseInstruction, release_id)
        if inst.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的托管放款指令可驳回", code="RELEASE_NOT_PENDING")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("驳回托管放款指令必须写明理由", code="REJECT_REASON_REQUIRED")
        inst.reviewer_actor_id = tx.actor.actor_id
        inst.reject_reason = clean_reason
        inst.status = "REJECTED"
        for wi in tx.query(ClearingEscrowReviewWorkItem, release_id=inst.release_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "REJECTED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"已驳回：{clean_reason}"
                wi.result_payload = {"approved": False, "proof_checked": False, "review_note": clean_reason}
        return {"release_id": inst.release_id, "状态": "已驳回"}

    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def cancel_escrow_release(
        self,
        tx: TxContext,
        *,
        release_id: Annotated[Ref.where(EscrowReleaseInstruction, status="PENDING_REVIEW"), field(description="待复核的托管放款指令")],
        reason: Annotated[str, field(description="作废中止说明")] = "经办主动撤回或因冻结中止",
    ) -> dict[str, Any]:
        """中止作废待复核放款指令：释放凭证占用并取消复核待办。"""
        inst = tx.require(EscrowReleaseInstruction, release_id)
        if inst.status != "PENDING_REVIEW":
            raise InvariantError("仅待复核状态的托管放款指令可中止作废", code="RELEASE_NOT_PENDING")
        inst.reject_reason = reason.strip() or "经办主动中止"
        inst.status = "CANCELLED"
        for wi in tx.query(ClearingEscrowReviewWorkItem, release_id=inst.release_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = inst.reject_reason
        return {"release_id": inst.release_id, "状态": "已中止作废"}

    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def refund_corporate_escrow(
        self,
        tx: TxContext,
        *,
        escrow_ref: Annotated[Ref.where(ClearingEscrowHold, status="LOCKED"), field(description="托管锁定中的担保托管单")],
        refund_amount: Annotated[Decimal, field(description="本次退回委托方金额（元）")],
        reason: Annotated[str, field(description="终止或余款退回依据说明")],
    ) -> dict[str, Any]:
        """退回担保托管余款：仅托管锁定中状态可办理正常余款退回，争议暂停期间未经裁决严禁单方退款。"""
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status == "DISPUTE_PAUSED":
            raise InvariantError(
                f"担保托管单 {hold.escrow_ref} 正处于争议暂停放款期，未经双方书面解除争议恢复锁定或凭生效司法/仲裁裁决，严禁单方面直接退回资金",
                code="ESCROW_DISPUTE_PAUSED",
            )
        if hold.status != "LOCKED":
            raise InvariantError("仅托管锁定中状态的担保托管单可办理正常余款退回", code="ESCROW_NOT_LOCKED")
        if tx.query(EscrowReleaseInstruction, escrow_ref=hold.escrow_ref, status="PENDING_REVIEW"):
            raise InvariantError("存在待复核的托管放款指令，请先完结或作废后再退回余款", code="PENDING_RELEASE_BLOCKS_REFUND")
        ref_amt = _q2(refund_amount)
        rem = _escrow_remaining(hold)
        if ref_amt <= _ZERO or ref_amt > rem:
            raise InvariantError(f"退回金额（{ref_amt}）超过当前剩余未结托管额（{rem}）", code="ESCROW_REFUND_OUT_OF_RANGE")
        if not reason.strip():
            raise InvariantError("退回托管余款必须填写终止协议或退回依据", code="REFUND_REASON_REQUIRED")
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - ref_amt)
        payer.available_balance = _q2(payer.available_balance + ref_amt)
        hold.refunded_amount = _q2(hold.refunded_amount + ref_amt)
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "REFUNDED"
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=hold.escrow_ref,
            entry_kind="ESCROW_REFUND",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{payer.account_id}:可用存款",
            amount=ref_amt,
            currency=hold.currency,
            memo=f"托管余款退回（{reason.strip()}）",
        )
        return {
            "escrow_ref": hold.escrow_ref,
            "剩余托管额（元）": str(_escrow_remaining(hold)),
            "状态": ClearingEscrowHold.__state_labels__.get(hold.status, hold.status),
        }

    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def pause_escrow_for_dispute(
        self,
        tx: TxContext,
        *,
        escrow_ref: Annotated[Ref.where(ClearingEscrowHold, status="LOCKED"), field(description="出现商业争议的担保托管单")],
        dispute_note: Annotated[str, field(description="异议或争议事由说明")],
    ) -> dict[str, Any]:
        """登记争议暂停放款：未持唯一司法文书前仅暂停放款，不变更托管冻结额。"""
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "LOCKED":
            raise InvariantError("仅托管锁定中状态的托管单可登记争议暂停", code="ESCROW_NOT_LOCKED")
        if not dispute_note.strip():
            raise InvariantError("登记争议暂停必须填写异议事由", code="DISPUTE_NOTE_REQUIRED")
        hold.dispute_note = dispute_note.strip()
        hold.status = "DISPUTE_PAUSED"
        return {"escrow_ref": hold.escrow_ref, "状态": "争议暂停放款"}

    @op(readonly=False, roles=("ClearingEscrowOperatorRole", "admin"))
    def resume_escrow_after_dispute(
        self,
        tx: TxContext,
        *,
        escrow_ref: Annotated[Ref.where(ClearingEscrowHold, status="DISPUTE_PAUSED"), field(description="争议暂停中的担保托管单")],
        resolution_note: Annotated[str, field(description="争议解除恢复履约依据")],
    ) -> dict[str, Any]:
        """解除争议暂停恢复锁定：确认争议消除后恢复正常托管履约。"""
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "DISPUTE_PAUSED":
            raise InvariantError("仅争议暂停状态的托管单可恢复锁定", code="ESCROW_NOT_PAUSED")
        hold.dispute_note = resolution_note.strip() or "争议已解决恢复履约"
        hold.status = "LOCKED"
        return {"escrow_ref": hold.escrow_ref, "状态": "托管锁定中"}

    # ---------- 五、司法与税务协助冻结、解冻与强制扣划 ----------
    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"))
    def register_judicial_freeze(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[str, field(description="唯一司法或税务协助冻结文书号")],
        issuing_authority: Annotated[str, field(description="签发法院或税务机关名称")],
        target_account_id: Annotated[Ref.where(ClearingAccount, status__ne="CLOSED"), field(description="被执行企业清算账户")],
        freeze_amount: Annotated[Decimal, field(description="文书载明冻结金额（元）")],
        verify_digest: Annotated[str, field(description="外部司法文书核验返回的防伪摘要")],
        officer_actor_id: Annotated[str, field(choice_labels=DEFAULT_OFFICER_NAMES, description="送达执行官实名终端账号")],
        secret_case_note: Annotated[str, field(description="涉密案情内部备注")] = "",
    ) -> dict[str, Any]:
        """受理司法与税务冻结令：核验唯一文书号、即时冻结可用余额、中止待复核放款并派发执行官回执待办。"""
        ono = order_no.strip()
        auth = issuing_authority.strip()
        dig = verify_digest.strip()
        officer = officer_actor_id.strip()
        if not ono or not auth:
            raise InvariantError("唯一协助执行文书号与签发机关均为必填项", code="ENFORCEMENT_INFO_REQUIRED")
        if not dig or not dig.startswith("VERIFIED:"):
            raise InvariantError("必须先调用司法文书核验服务取得合法防伪核验摘要，严禁无核验手工冻结", code="ENFORCEMENT_UNVERIFIED")
        if not officer.startswith("organ:officer_"):
            raise InvariantError("必须绑定法院或税务执行官本人实名终端账号", code="OFFICER_ACTOR_REQUIRED")
        if tx.get(JudicialEnforcementOrder, ono) is not None:
            raise InvariantError(f"执行文书号「{ono}」已登记执行，严禁重复使用同一文书号", code="DUPLICATE_ENFORCEMENT_ORDER")
        target = tx.require(ClearingAccount, target_account_id)
        if target.status == "CLOSED":
            raise InvariantError("被执行账户已销户，无法办理协助冻结", code="ACCOUNT_ALREADY_CLOSED")
        amt = _q2(freeze_amount)
        if amt <= _ZERO:
            raise InvariantError("冻结金额必须大于零", code="INVALID_ENFORCEMENT_AMOUNT")
        if target.available_balance < amt:
            raise InvariantError(
                f"被执行账户可用余额（{target.available_balance}）不足以冻结 {amt} 元",
                code="INSUFFICIENT_AVAILABLE_FOR_FREEZE",
            )
        target.available_balance = _q2(target.available_balance - amt)
        target.judicial_frozen_balance = _q2(target.judicial_frozen_balance + amt)
        order = JudicialEnforcementOrder(
            order_no=ono,
            order_kind="FREEZE",
            issuing_authority=auth,
            target_account_id=target.account_id,
            authorized_amount=amt,
            frozen_amount=amt,
            verify_digest=dig,
            officer_actor_id=officer,
            handler_actor_id=tx.actor.actor_id,
            secret_case_note=secret_case_note.strip() or None,
            created_at=_as_utc(tx.now),
            status="FROZEN_ACTIVE",
        )
        tx.add(order)
        # 司法冻结生效优先级高于尚未过账的在途托管放款指令：自动中止作废该户名下待复核放款
        payer_escrows = {h.escrow_ref for h in tx.query(ClearingEscrowHold, payer_account_id=target.account_id)}
        for inst in tx.query(EscrowReleaseInstruction, status="PENDING_REVIEW"):
            if inst.escrow_ref in payer_escrows:
                inst.status = "CANCELLED"
                inst.reject_reason = f"因司法冻结令 {ono} 生效自动中止"
                for wi in tx.query(ClearingEscrowReviewWorkItem, release_id=inst.release_id):
                    if wi.status in ("OPEN", "IN_PROGRESS"):
                        wi.status = "CANCELLED"
                        wi.resolution = inst.reject_reason
        _post_double_entry(
            tx,
            account_id=target.account_id,
            voucher_no=ono,
            entry_kind="JUDICIAL_FREEZE",
            debit_subject=f"{target.account_id}:可用存款",
            credit_subject=f"{target.account_id}:司法税务冻结",
            amount=amt,
            currency=target.currency,
            memo=f"协助{auth}冻结（文书号：{ono}）",
        )
        notice_wi = ClearingEnforcementNoticeWorkItem(
            item_id=tx.generate_id(ClearingEnforcementNoticeWorkItem),
            enforcement_order_no=ono,
            case_title=ono[:24],
            officer_name=_format_officer_authority_label(officer, auth),
            issuing_authority=auth,
            target_org=target.org_name,
            action_amount=amt,
            from_role=tx.actor.role,
            to_target="EnforcementOfficerTerminal",
            reply_role="JudicialEnforcementRole",
            assignee_actor_id=officer,
            operation="协执送达回执确认",
            summary=f"【协执冻结回执】{auth} · 文书 {ono} · 冻结 {amt:,.2f} 元",
            payload={
                "协助执行文书号": ono,
                "签发机关": auth,
                "被执行企业": target.org_name,
                "冻结金额（元）": str(amt),
            },
        )
        tx.add(notice_wi)
        return {
            "order_no": ono,
            "回执工单号": notice_wi.item_id,
            "司法冻结余额（元）": str(target.judicial_frozen_balance),
            "状态": "冻结生效中",
        }

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"))
    def unfreeze_judicial_order(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[Ref.where(JudicialEnforcementOrder, status="FROZEN_ACTIVE"), field(description="生效中的协助冻结文书")],
        unfreeze_amount: Annotated[Decimal, field(description="本次解除冻结金额（元）")],
        notice_ref: Annotated[str, field(description="解除冻结通知书编号")] = "解冻通知书",
    ) -> dict[str, Any]:
        """办理司法与税务部分或全额解冻：按原唯一文书号释放冻结资金回可用余额。"""
        order = tx.require(JudicialEnforcementOrder, order_no)
        if order.status != "FROZEN_ACTIVE":
            raise InvariantError("仅冻结生效中的协执文书可办理解冻", code="ENFORCEMENT_NOT_FROZEN")
        amt = _q2(unfreeze_amount)
        if amt <= _ZERO or amt > order.frozen_amount:
            raise InvariantError(f"解冻金额（{amt}）越界，当前剩余司法冻结额为 {order.frozen_amount} 元", code="UNFREEZE_OUT_OF_RANGE")
        target = tx.require(ClearingAccount, order.target_account_id)
        target.judicial_frozen_balance = _q2(target.judicial_frozen_balance - amt)
        target.available_balance = _q2(target.available_balance + amt)
        order.frozen_amount = _q2(order.frozen_amount - amt)
        order.unfrozen_amount = _q2(order.unfrozen_amount + amt)
        if order.frozen_amount == _ZERO:
            order.status = "RELEASED"
        _post_double_entry(
            tx,
            account_id=target.account_id,
            voucher_no=f"{order.order_no}-UF-{notice_ref.strip()}",
            entry_kind="JUDICIAL_UNFREEZE",
            debit_subject=f"{target.account_id}:司法税务冻结",
            credit_subject=f"{target.account_id}:可用存款",
            amount=amt,
            currency=target.currency,
            memo=f"协助解除冻结（原文书号：{order.order_no}，通知：{notice_ref.strip()}）",
        )
        return {
            "order_no": order.order_no,
            "剩余冻结额（元）": str(order.frozen_amount),
            "状态": JudicialEnforcementOrder.__state_labels__.get(order.status, order.status),
        }

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"), requires_confirm=True)
    def execute_judicial_debit(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[Ref.where(JudicialEnforcementOrder, status="FROZEN_ACTIVE"), field(description="生效中的司法冻结文书")],
        recipient_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="法院、税务或申请执行收款账户")],
        debit_amount: Annotated[Decimal, field(description="本次强制扣划金额（元）")],
    ) -> dict[str, Any]:
        """执行司法与税务强制扣划：从司法冻结额向指定执行收款户划款并外发协执回执。"""
        order = tx.require(JudicialEnforcementOrder, order_no)
        if order.status != "FROZEN_ACTIVE":
            raise InvariantError("仅冻结生效中的协执文书可执行冻结转扣划", code="ENFORCEMENT_NOT_FROZEN")
        target = tx.require(ClearingAccount, order.target_account_id)
        recipient = tx.require(ClearingAccount, recipient_account_id)
        if target.account_id == recipient.account_id:
            raise InvariantError("被执行账户与收款执行账户不得相同", code="SELF_DEBIT_FORBIDDEN")
        amt = _q2(debit_amount)
        if amt <= _ZERO or amt > order.frozen_amount or _q2(order.debited_amount + amt) > order.authorized_amount:
            raise InvariantError("强制扣划金额超过当前司法冻结额或文书载明执行上限", code="ENFORCEMENT_OVER_DEBIT")
        target.judicial_frozen_balance = _q2(target.judicial_frozen_balance - amt)
        recipient.available_balance = _q2(recipient.available_balance + amt)
        order.recipient_account_id = recipient.account_id
        order.frozen_amount = _q2(order.frozen_amount - amt)
        order.debited_amount = _q2(order.debited_amount + amt)
        # 若扣划后仍有余冻，自动释回可用余额并终结一次性执行文书
        rem_f = _ZERO
        if order.frozen_amount > _ZERO:
            rem_f = order.frozen_amount
            target.judicial_frozen_balance = _q2(target.judicial_frozen_balance - rem_f)
            target.available_balance = _q2(target.available_balance + rem_f)
            order.unfrozen_amount = _q2(order.unfrozen_amount + rem_f)
            order.frozen_amount = _ZERO
        order.status = "EXECUTED"
        _post_double_entry(
            tx,
            account_id=target.account_id,
            voucher_no=order.order_no,
            entry_kind="JUDICIAL_DEBIT",
            debit_subject=f"{target.account_id}:司法税务冻结",
            credit_subject=f"{recipient.account_id}:可用存款",
            amount=amt,
            currency=target.currency,
            memo=f"司法强制扣划至 {recipient.org_name}（文书号：{order.order_no}）",
        )
        if rem_f > _ZERO:
            _post_double_entry(
                tx,
                account_id=target.account_id,
                voucher_no=f"{order.order_no}-UF-REM",
                entry_kind="JUDICIAL_UNFREEZE",
                debit_subject=f"{target.account_id}:司法税务冻结",
                credit_subject=f"{target.account_id}:可用存款",
                amount=rem_f,
                currency=target.currency,
                memo=f"司法扣划完结余冻自动释回（文书号：{order.order_no}）",
            )
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "record_enforcement_receipt",
            params={
                "order_no": order.order_no,
                "target_account_id": target.account_id,
                "recipient_account_id": recipient.account_id,
                "amount": str(amt),
                "action_kind": "司法强制扣划",
                "idem_key": f"ENF-DEBIT-{order.order_no}",
            },
            idempotency_key=f"ENF-DEBIT-{order.order_no}",
            dead_letter_role="AmlComplianceRole",
        )
        return {"order_no": order.order_no, "强制扣划金额（元）": str(amt), "状态": "已执行完结"}

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"), requires_confirm=True)
    def execute_escrow_judicial_debit(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[str, field(description="唯一司法强制扣划执行文书号")],
        issuing_authority: Annotated[str, field(description="签发法院或税务机关名称")],
        escrow_ref: Annotated[
            Ref.where(ClearingEscrowHold, status__in=("LOCKED", "DISPUTE_PAUSED")),
            field(description="被执行未结担保托管单"),
        ],
        recipient_account_id: Annotated[Ref.where(ClearingAccount, status="ACTIVE"), field(description="执行收款账户")],
        debit_amount: Annotated[Decimal, field(description="本次强制扣划金额（元）")],
        verify_digest: Annotated[str, field(description="外部司法文书核验返回的防伪摘要")],
        officer_actor_id: Annotated[str, field(choice_labels=DEFAULT_OFFICER_NAMES, description="送达执行官实名终端账号")],
    ) -> dict[str, Any]:
        """强制扣划担保托管资金：凭唯一已核验执行文书号扣划未结托管单，严防重复或超额执行。"""
        ono = order_no.strip()
        auth = issuing_authority.strip()
        dig = verify_digest.strip()
        officer = officer_actor_id.strip()
        if not ono or not auth:
            raise InvariantError("唯一执行文书号与签发机关均为必填项", code="ENFORCEMENT_INFO_REQUIRED")
        if not dig or not dig.startswith("VERIFIED:"):
            raise InvariantError("必须先通过司法文书核验服务取得防伪核验摘要，严禁无核验强制扣划", code="ENFORCEMENT_UNVERIFIED")
        if not officer.startswith("organ:officer_"):
            raise InvariantError("必须绑定法院或税务执行官本人实名终端账号", code="OFFICER_ACTOR_REQUIRED")
        if tx.get(JudicialEnforcementOrder, ono) is not None:
            raise InvariantError(f"执行文书号「{ono}」已执行完毕，严禁重复扣划", code="DUPLICATE_ENFORCEMENT_ORDER")
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status not in ("LOCKED", "DISPUTE_PAUSED"):
            raise InvariantError("该担保托管单已结清，无可扣划托管余额", code="ESCROW_ALREADY_CLOSED")
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        recipient = tx.require(ClearingAccount, recipient_account_id)
        if payer.account_id == recipient.account_id:
            raise InvariantError("被执行账户与执行收款账户不得相同", code="SELF_DEBIT_FORBIDDEN")
        amt = _q2(debit_amount)
        rem = _escrow_remaining(hold)
        if amt <= _ZERO or amt > rem:
            raise InvariantError(f"强制扣划金额（{amt}）超出托管单当前剩余冻结额（{rem}）", code="ENFORCEMENT_OVER_DEBIT")
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - amt)
        recipient.available_balance = _q2(recipient.available_balance + amt)
        hold.seized_amount = _q2(hold.seized_amount + amt)
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "SEIZED"
        order = JudicialEnforcementOrder(
            order_no=ono,
            order_kind="FORCED_DEBIT",
            issuing_authority=auth,
            target_account_id=payer.account_id,
            recipient_account_id=recipient.account_id,
            authorized_amount=amt,
            frozen_amount=_ZERO,
            debited_amount=amt,
            verify_digest=dig,
            officer_actor_id=officer,
            handler_actor_id=tx.actor.actor_id,
            created_at=_as_utc(tx.now),
            status="EXECUTED",
        )
        tx.add(order)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=ono,
            entry_kind="JUDICIAL_DEBIT",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{recipient.account_id}:可用存款",
            amount=amt,
            currency=hold.currency,
            memo=f"协助{auth}强制扣划托管单 {hold.escrow_ref}（文书号：{ono}）",
        )
        notice_wi = ClearingEnforcementNoticeWorkItem(
            item_id=tx.generate_id(ClearingEnforcementNoticeWorkItem),
            enforcement_order_no=ono,
            case_title=ono[:24],
            officer_name=_format_officer_authority_label(officer, auth),
            issuing_authority=auth,
            target_org=payer.org_name,
            action_amount=amt,
            from_role=tx.actor.role,
            to_target="EnforcementOfficerTerminal",
            reply_role="JudicialEnforcementRole",
            assignee_actor_id=officer,
            operation="协执送达回执确认",
            summary=f"【协执扣划回执】{auth} · 文书 {ono} · 扣划 {amt:,.2f} 元",
            payload={
                "协助执行文书号": ono,
                "签发机关": auth,
                "被执行企业": payer.org_name,
                "关联托管单号": hold.escrow_ref,
                "扣划金额（元）": str(amt),
            },
        )
        tx.add(notice_wi)
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "record_enforcement_receipt",
            params={
                "order_no": ono,
                "target_account_id": payer.account_id,
                "recipient_account_id": recipient.account_id,
                "amount": str(amt),
                "action_kind": "托管司法强制扣划",
                "idem_key": f"ENF-ESC-{ono}",
            },
            idempotency_key=f"ENF-ESC-{ono}",
            dead_letter_role="AmlComplianceRole",
        )
        return {
            "order_no": ono,
            "escrow_ref": hold.escrow_ref,
            "剩余托管额（元）": str(_escrow_remaining(hold)),
            "回执工单号": notice_wi.item_id,
            "状态": "已执行完结",
        }

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"), requires_confirm=True)
    def execute_escrow_dispute_ruling_refund(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[str, field(description="唯一生效司法或仲裁裁决文书号")],
        issuing_authority: Annotated[str, field(description="签发法院或仲裁机构名称")],
        escrow_ref: Annotated[Ref.where(ClearingEscrowHold, status="DISPUTE_PAUSED"), field(description="争议暂停中的担保托管单")],
        refund_amount: Annotated[Decimal, field(description="裁决退回付款方金额（元）")],
        verify_digest: Annotated[str, field(description="外部司法文书核验返回的防伪摘要")],
        officer_actor_id: Annotated[str, field(choice_labels=DEFAULT_OFFICER_NAMES, description="送达执行官实名终端账号")],
        ruling_note: Annotated[str, field(description="生效司法或仲裁裁决退回依据")] = "依据生效司法或仲裁裁决书退回争议托管资金",
    ) -> dict[str, Any]:
        """凭生效裁决退回争议托管资金：严格校验总对总防伪摘要，将争议暂停托管款退回付款户并派发执行官回执。"""
        ono = order_no.strip()
        auth = issuing_authority.strip()
        dig = verify_digest.strip()
        officer = officer_actor_id.strip()
        if not ono or not auth:
            raise InvariantError("唯一裁决文书号与签发机关均为必填项", code="ENFORCEMENT_INFO_REQUIRED")
        if not dig or not dig.startswith("VERIFIED:"):
            raise InvariantError("必须先通过司法文书核验服务取得防伪核验摘要，严禁无生效裁决核验退回争议托管资金", code="ENFORCEMENT_UNVERIFIED")
        if not officer.startswith("organ:officer_"):
            raise InvariantError("必须绑定法院或税务执行官本人实名终端账号", code="OFFICER_ACTOR_REQUIRED")
        if tx.get(JudicialEnforcementOrder, ono) is not None:
            raise InvariantError(f"执行或裁决文书号「{ono}」已登记执行，严禁重复执行", code="DUPLICATE_ENFORCEMENT_ORDER")
        hold = tx.require(ClearingEscrowHold, escrow_ref)
        if hold.status != "DISPUTE_PAUSED":
            raise InvariantError("仅争议暂停放款状态的担保托管单可凭生效裁决办理退回", code="ESCROW_NOT_PAUSED")
        payer = tx.require(ClearingAccount, hold.payer_account_id)
        amt = _q2(refund_amount)
        rem = _escrow_remaining(hold)
        if amt <= _ZERO or amt > rem:
            raise InvariantError(f"裁决退回金额（{amt}）超出托管单当前剩余冻结额（{rem}）", code="ESCROW_REFUND_OUT_OF_RANGE")
        payer.escrow_locked_balance = _q2(payer.escrow_locked_balance - amt)
        payer.available_balance = _q2(payer.available_balance + amt)
        hold.refunded_amount = _q2(hold.refunded_amount + amt)
        hold.dispute_note = f"依据生效裁决 {ono} 退回：{ruling_note.strip() or '裁决退回付款方'}"
        if _escrow_remaining(hold) == _ZERO:
            hold.status = "REFUNDED"
        order = JudicialEnforcementOrder(
            order_no=ono,
            order_kind="RULING_REFUND",
            issuing_authority=auth,
            target_account_id=payer.account_id,
            recipient_account_id=payer.account_id,
            authorized_amount=amt,
            frozen_amount=_ZERO,
            unfrozen_amount=amt,
            debited_amount=_ZERO,
            verify_digest=dig,
            officer_actor_id=officer,
            handler_actor_id=tx.actor.actor_id,
            created_at=_as_utc(tx.now),
            status="EXECUTED",
        )
        tx.add(order)
        _post_double_entry(
            tx,
            account_id=payer.account_id,
            voucher_no=ono,
            entry_kind="ESCROW_REFUND",
            debit_subject=f"{payer.account_id}:担保托管冻结",
            credit_subject=f"{payer.account_id}:可用存款",
            amount=amt,
            currency=hold.currency,
            memo=f"依据{auth}生效裁决退回争议托管单 {hold.escrow_ref}（文书号：{ono}）",
        )
        notice_wi = ClearingEnforcementNoticeWorkItem(
            item_id=tx.generate_id(ClearingEnforcementNoticeWorkItem),
            enforcement_order_no=ono,
            case_title=ono[:24],
            officer_name=_format_officer_authority_label(officer, auth),
            issuing_authority=auth,
            target_org=payer.org_name,
            action_amount=amt,
            from_role=tx.actor.role,
            to_target="EnforcementOfficerTerminal",
            reply_role="JudicialEnforcementRole",
            assignee_actor_id=officer,
            operation="协执送达回执确认",
            summary=f"【裁决退回回执】{auth} · 文书 {ono} · 退回 {amt:,.2f} 元",
            payload={
                "协助执行文书号": ono,
                "签发机关": auth,
                "退款收款企业": payer.org_name,
                "关联托管单号": hold.escrow_ref,
                "裁决退回金额（元）": str(amt),
            },
        )
        tx.add(notice_wi)
        tx.emit_service_call(
            PbocClearingGatewayApi,
            "record_enforcement_receipt",
            params={
                "order_no": ono,
                "target_account_id": payer.account_id,
                "recipient_account_id": payer.account_id,
                "amount": str(amt),
                "action_kind": "生效裁决退回托管",
                "idem_key": f"ENF-RULING-REFUND-{ono}",
            },
            idempotency_key=f"ENF-RULING-REFUND-{ono}",
            dead_letter_role="AmlComplianceRole",
        )
        return {
            "order_no": ono,
            "escrow_ref": hold.escrow_ref,
            "剩余托管额（元）": str(_escrow_remaining(hold)),
            "回执工单号": notice_wi.item_id,
            "状态": ClearingEscrowHold.__state_labels__.get(hold.status, hold.status),
        }

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"))
    def resend_enforcement_notice(
        self,
        tx: TxContext,
        *,
        order_no: Annotated[
            Ref.where(JudicialEnforcementOrder, officer_ack_recorded=False),
            field(description="待重发回执的协执文书"),
        ],
        officer_actor_id: Annotated[str, field(choice_labels=DEFAULT_OFFICER_NAMES, description="送达执行官实名终端账号")],
        redelivery_note: Annotated[str, field(description="更正与重新送达说明")] = "已按执行官退回意见核对要素并重新送达签收",
    ) -> dict[str, Any]:
        """重新派发协执送达回执：执行官退回待办后更正送达对象或说明并重新定向派发签收。"""
        order = tx.require(JudicialEnforcementOrder, order_no)
        if order.officer_ack_recorded:
            raise InvariantError("该协助执行文书回执已由执行官签收归档，无需重复送达", code="ENFORCEMENT_ACK_ALREADY_RECORDED")
        officer = officer_actor_id.strip()
        if not officer.startswith("organ:officer_"):
            raise InvariantError("必须绑定法院或税务执行官本人实名终端账号", code="OFFICER_ACTOR_REQUIRED")
        active_notices = [
            wi
            for wi in tx.query(ClearingEnforcementNoticeWorkItem, enforcement_order_no=order.order_no)
            if wi.status in ("OPEN", "IN_PROGRESS")
        ]
        if active_notices:
            raise InvariantError(
                f"协执文书 {order.order_no} 尚有在途送达回执工单 {active_notices[0].item_id} 未办结，请勿重复派发",
                code="ACTIVE_ENFORCEMENT_NOTICE_EXISTS",
            )
        clean_note = redelivery_note.strip() or "已更正要素并重新送达签收"
        target = tx.require(ClearingAccount, order.target_account_id)
        eff_amount = (
            order.unfrozen_amount
            if order.order_kind == "RULING_REFUND"
            else (order.debited_amount if order.debited_amount > _ZERO else order.authorized_amount)
        )
        order.officer_actor_id = officer
        notice_wi = ClearingEnforcementNoticeWorkItem(
            item_id=tx.generate_id(ClearingEnforcementNoticeWorkItem),
            enforcement_order_no=order.order_no,
            case_title=order.order_no[:24],
            officer_name=_format_officer_authority_label(officer, order.issuing_authority),
            issuing_authority=order.issuing_authority,
            target_org=target.org_name,
            action_amount=_q2(eff_amount),
            from_role=tx.actor.role,
            to_target="EnforcementOfficerTerminal",
            reply_role="JudicialEnforcementRole",
            assignee_actor_id=officer,
            operation="协执送达回执确认",
            summary=f"【协执回执重发】{order.issuing_authority} · 文书 {order.order_no} · {clean_note}",
            payload={
                "协助执行文书号": order.order_no,
                "签发机关": order.issuing_authority,
                "被执行企业": target.org_name,
                "执行金额（元）": str(_q2(eff_amount)),
                "重发说明": clean_note,
            },
        )
        tx.add(notice_wi)
        return {
            "order_no": order.order_no,
            "回执工单号": notice_wi.item_id,
            "送达执行官": _resolve_officer_display_name(officer),
            "状态": "已重新派发待签收",
        }

    @op(readonly=False, roles=("JudicialEnforcementRole", "admin"))
    def record_enforcement_ack(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[
            Ref.where(ClearingEnforcementNoticeWorkItem, status="COMPLETED"),
            field(description="已签收的协助执行回执工单"),
        ],
    ) -> dict[str, Any]:
        """核销执行官签收回执：确认外部执行官本人办结送达待办并归档。"""
        wi = tx.require(ClearingEnforcementNoticeWorkItem, item_id)
        if wi.status != "COMPLETED":
            raise InvariantError("该协助执行回执工单尚未由执行官本人签收办结", code="ENFORCEMENT_ACK_NOT_COMPLETED")
        order = tx.require(JudicialEnforcementOrder, wi.enforcement_order_no)
        order.officer_ack_recorded = True
        return {"order_no": order.order_no, "执行官签收状态": "已归档确认"}

    # ---------- 六、行内只读对账全景看板 ----------
    @op(
        readonly=True,
        roles=(
            "AccountOnboardingRole",
            "ClearingEscrowOperatorRole",
            "ClearingReviewReversalRole",
            "JudicialEnforcementRole",
            "AmlComplianceRole",
            "admin",
        ),
    )
    def inspect_account_overview(
        self,
        ctx: ReadContext,
        *,
        account_id: Annotated[Ref[ClearingAccount], field(description="待查询的对公清算账户")],
    ) -> dict[str, Any]:
        """查询对公账户全景余额：汇总可用余额、托管冻结、司法冻结与未结托管单明细。"""
        acct = ctx.get(ClearingAccount, account_id)
        if acct is None:
            raise InvariantError(f"未找到对公清算账户 {account_id}", code="CLEARING_ACCOUNT_NOT_FOUND")
        active_holds = [
            h
            for h in ctx.query(ClearingEscrowHold, payer_account_id=acct.account_id)
            if h.status in ("LOCKED", "DISPUTE_PAUSED")
        ]
        active_orders = ctx.query(JudicialEnforcementOrder, target_account_id=acct.account_id, status="FROZEN_ACTIVE")
        total_bal = _q2(acct.available_balance + acct.escrow_locked_balance + acct.judicial_frozen_balance)
        return {
            "对公清算账号": acct.account_id,
            "企业法定全称": acct.org_name,
            "统一社会信用代码": acct.uscc,
            "账户性质": "基本存款账户" if acct.account_type == "BASIC" else "一般存款账户",
            "账户状态": ClearingAccount.__state_labels__.get(acct.status, acct.status),
            "可用资金余额（元）": str(acct.available_balance),
            "担保托管冻结余额（元）": str(acct.escrow_locked_balance),
            "司法与税务冻结余额（元）": str(acct.judicial_frozen_balance),
            "账户资金合计（元）": str(total_bal),
            "活跃未结托管单数": len(active_holds),
            "生效司法冻结文书数": len(active_orders),
        }


# =====================================================================
# 9. 对外公开查询门户（public=True，严格零敏感密评与零内部实体泄露）
# =====================================================================
@cn_clearing_settlement.service
class PublicClearingPortal(Service):
    """对外公开清算服务门户：提供对公账户开立存续状态与公开风控限额查询（严禁泄露内部密评）。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def query_account_public_status(
        self,
        ctx: ReadContext,
        *,
        org_id: Annotated[str, field(description="统一社会信用代码或企业全称")],
    ) -> dict[str, Any]:
        """查询企业对公结算户公开状态：原生支持 18 位统一社会信用代码或企业法定全称查询，仅返回公开开户状态，不泄露余额及内部密评。"""
        query_key = str(org_id or "").strip()
        if not query_key:
            return {"是否已开户": False, "提示说明": "请输入 18 位统一社会信用代码或企业法定全称"}
        q_upper = query_key.upper()
        q_lower = query_key.lower()
        open_accts = [a for a in ctx.query(ClearingAccount) if a.status != "CLOSED"]
        accts = [a for a in open_accts if a.uscc.strip().upper() == q_upper]
        if not accts:
            accts = [a for a in open_accts if a.org_name.strip() == query_key]
        if not accts:
            accts = [a for a in open_accts if a.org_id.strip().lower() == q_lower]
        if not accts:
            return {"是否已开户": False, "提示说明": "未查询到该企业的有效对公清算账户"}
        basics = [a for a in accts if a.account_type == "BASIC"]
        primary = basics[0] if basics else accts[0]
        return {
            "是否已开户": True,
            "企业法定全称": primary.org_name,
            "统一社会信用代码": primary.uscc,
            "账户性质": "基本存款账户" if primary.account_type == "BASIC" else "一般存款账户",
            "账户状态": ClearingAccount.__state_labels__.get(primary.status, primary.status),
            "结算币种": "人民币" if primary.currency == "CNY" else primary.currency,
        }

    @op(readonly=True)
    def query_published_clearing_limits(self, ctx: ReadContext) -> dict[str, Any]:
        """查询对外公开清算限额公示：展示全行单笔清算限额与反洗钱大额复核阈值。"""
        aml_thr, max_single = _active_policy_limits(ctx)
        return {
            "反洗钱大额复核阈值（元）": str(aml_thr),
            "单笔清算划转限额（元）": str(max_single),
            "结算币种": "人民币",
        }


# =====================================================================
# 10. 内部业务岗位（Role + 中文 @sop + 职责分离）
# =====================================================================
@cn_clearing_settlement.role
class AccountOnboardingRole(Role):
    """对公账户开户运营岗：负责工商存续核验、对公基本户与一般户开立、资金入账及零余额销户。"""

    allowed_actions: ClassVar[tuple[Any, ...]] = (
        ClearingOperationsService.open_corporate_account,
        ClearingOperationsService.deposit_funds,
        ClearingOperationsService.freeze_account_risk,
        ClearingOperationsService.unfreeze_account_risk,
        ClearingOperationsService.close_corporate_account,
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "AttestationRegistryProtocol",
        "BusinessRegistryDirectoryApi",
        "PbocClearingGatewayApi",
        "CorporateClientTerminal",
    )

    @sop(trigger="对公账户开户运营岗操作指引")
    def handle_account_lifecycle(self) -> str:
        """1. 开户前先通过「查询工商信用登记名录」或「核验企业工商存续状态」查验企业 18 位统一社会信用代码，取得「存续正常」结论及核验防伪摘要，核查中、吊销、注销、失信黑名单或未登记主体一律拒开；
        2. 严守唯一基本户红线，同一企业全行最多仅允许开立 1 个未销户基本存款账户；
        3. 受理企业资金入账并自动登记双录分录，按风险指令执行账户止付冻结或解冻；
        4. 办理销户前必须核验可用余额、托管冻结额与司法冻结额全部归零且无在途单据，经二次确认后完成人行报备。"""
        return "先核验工商存续并取得防伪核验摘要再开户，严守唯一基本户与零余额销户红线。"


@cn_clearing_settlement.role
class ClearingEscrowOperatorRole(Role):
    """清算划转与托管经办岗：负责行内清算划转制单、担保托管锁资、分批放款制单与余款退回。"""

    allowed_actions: ClassVar[tuple[Any, ...]] = (
        ClearingOperationsService.submit_internal_transfer,
        ClearingOperationsService.lock_corporate_escrow,
        ClearingOperationsService.submit_escrow_release,
        ClearingOperationsService.cancel_escrow_release,
        ClearingOperationsService.refund_corporate_escrow,
        ClearingOperationsService.pause_escrow_for_dispute,
        ClearingOperationsService.resume_escrow_after_dispute,
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "ClearingReviewReversalRole",
        "AmlComplianceRole",
        "PbocClearingGatewayApi",
        "CorporateClientTerminal",
    )

    @sop(trigger="清算划转与托管经办岗操作指引")
    def handle_clearing_and_escrow(self) -> str:
        """1. 受理企业对公清算划转，严禁自转与透支；触及大额或可疑阈值自动挂起并移交二道防线反洗钱复核，严禁自批；
        2. 受理担保托管锁资须登记唯一保证金进账回单号，杜绝同一回单重复质押；
        3. 凭唯一交割验收凭证制单发起托管分批放款，交由清算复核与冲正岗双人复核放行；
        4. 发生商业异议时仅登记争议暂停放款，争议冻结期间严禁单方面直接退回托管余款，须待双方书面解除争议恢复锁定或由司法与税务协助执行岗凭生效裁决处理。"""
        return "规范办理行内清算与托管制单，争议暂停期严禁单方退款，严格移交复核与反洗钱二道防线。"


@cn_clearing_settlement.role
class ClearingReviewReversalRole(Role):
    """清算复核与冲正岗：负责托管放款双人复核审批及差错清算流水的红字冲正。"""

    allowed_actions: ClassVar[tuple[Any, ...]] = (
        ClearingOperationsService.approve_escrow_release,
        ClearingOperationsService.reject_escrow_release,
        ClearingOperationsService.reverse_settled_transfer,
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("PbocClearingGatewayApi",)

    @sop(trigger="清算复核与冲正岗操作指引")
    def handle_review_and_reversal(self) -> str:
        """1. 独立复核托管放款待办，核验交割凭证唯一性、剩余托管余额及是否存在司法冻结令，严格执行制单复核分离；
        2. 凭证不符或余额不足时果断驳回，严禁擅自更改资金账位；
        3. 发生清算差错时严禁直接篡改历史分录，须经二次确认登记等额反向红字冲正凭证。"""
        return "独立复核托管放款与差错红字冲正，严守制单复核分离与账簿不可篡改。"


@cn_clearing_settlement.role
class JudicialEnforcementRole(Role):
    """司法与税务协助执行岗：负责核验唯一执行文书号并办理协助冻结、解冻、强制扣划及生效裁决退回托管。"""

    allowed_actions: ClassVar[tuple[Any, ...]] = (
        ClearingOperationsService.register_judicial_freeze,
        ClearingOperationsService.unfreeze_judicial_order,
        ClearingOperationsService.execute_judicial_debit,
        ClearingOperationsService.execute_escrow_judicial_debit,
        ClearingOperationsService.execute_escrow_dispute_ruling_refund,
        ClearingOperationsService.resend_enforcement_notice,
        ClearingOperationsService.record_enforcement_ack,
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "JudicialOrderVerifyApi",
        "PbocClearingGatewayApi",
        "EnforcementOfficerTerminal",
    )

    @sop(trigger="司法与税务协助执行岗操作指引")
    def handle_judicial_enforcement(self) -> str:
        """1. 受理法院、税务协执或仲裁裁决前，先调用「查询总对总待核验协助执行文书清单」获取已送达的待办文书号，再调用「核验司法与税务协助执行文书真伪与查重」取得防伪核验摘要，严禁无核验手工录入；
        2. 同一唯一执行文书号仅允许执行一次，冻结生效即时中止该户在途待复核托管放款；
        3. 办理部分或全额解冻须核对同一原文书号，办理强制扣划或争议托管生效裁决退回须经二次确认且不得超出文书载明上限或当前冻结额；
        4. 每笔协执完成后定向派发实名送达回执给对应执行官签收归档；若执行官拒签退回，须核对更正后通过「重新派发协执送达回执」再次送达直至签收归档。"""
        return "先查总对总待核验清单并核验唯一文书摘要，再办理协助冻结、解冻、强制扣划或生效裁决退回，并定向派发执行官回执（退回后及时重发）。"


@cn_clearing_settlement.role
class AmlComplianceRole(Role):
    """二道防线反洗钱与风控合规岗：负责维护风控政策参数并对大额或可疑交易行使独立裁决权。"""

    allowed_actions: ClassVar[tuple[Any, ...]] = (
        ClearingOperationsService.create_risk_policy,
        ClearingOperationsService.activate_risk_policy,
        ClearingOperationsService.retire_risk_policy,
        ClearingOperationsService.approve_aml_transfer,
        ClearingOperationsService.block_aml_transfer,
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("PbocClearingGatewayApi",)

    @sop(trigger="二道防线反洗钱与风控合规岗操作指引")
    def handle_aml_governance(self) -> str:
        """1. 制定并发布全行反洗钱大额复核阈值与单笔清算限额政策；
        2. 独立复核一线移交的大额与可疑清算划转待办，核验交易背景真实性，严禁一线经办自审自批；
        3. 确认合规的准予放行入账；判定涉嫌洗钱或化整为零拆分的经二次确认立即拦截止付并报送监管可疑报告；
        4. 严格恪守二道防线边界，不参与一线开户、制单或托管放款经办。"""
        return "独立维护风控阈值并裁决大额可疑交易，严守二道防线职责分离。"


# =====================================================================
# 11. 业务主价值流视图（RFC-0004）
# =====================================================================
cn_clearing_settlement.flow(
    "corporate_clearing_escrow_flow",
    title="对公账户开立、实时清算、担保托管与二道防线合规闭环",
    description="工商核验开户 -> 实时清算与反洗钱二道防线裁决 -> 担保托管锁资与分批复核放款 -> 司法协助执行与红字冲正",
    entities=(
        ClearingRiskPolicy,
        ClearingAccount,
        ClearingJournalEntry,
        ClearingEscrowHold,
        EscrowReleaseInstruction,
        EscrowDeliveryProofLog,
        ClearingTransferOrder,
        JudicialEnforcementOrder,
    ),
    work_items=(
        ClearingAmlReviewWorkItem,
        ClearingEscrowReviewWorkItem,
        ClearingEnforcementNoticeWorkItem,
    ),
    roles=(
        AccountOnboardingRole,
        ClearingEscrowOperatorRole,
        ClearingReviewReversalRole,
        JudicialEnforcementRole,
        AmlComplianceRole,
    ),
)

__all__ = [
    "cn_clearing_settlement",
    "DEFAULT_AML_LARGE_THRESHOLD",
    "DEFAULT_MAX_SINGLE_TRANSFER",
    "DEFAULT_OFFICER_NAMES",
    "DEFAULT_STAFF_NAMES",
    "compute_uscc_check_digit",
    "validate_cn_uscc",
    "compute_standing_verify_digest",
    "ClearingAttestationStandingDTO",
    "RegisteredEnterpriseSummary",
    "PendingEnforcementOrderSummary",
    "EnforcementOrderVerifyResult",
    "AmlReviewDecisionReceipt",
    "EscrowReleaseReviewReceipt",
    "EnforcementAckReceipt",
    "ClearingAttestationRegistryProtocol",
    "BusinessRegistryDirectoryApi",
    "PbocClearingGatewayApi",
    "JudicialOrderVerifyApi",
    "EnforcementOfficerTerminal",
    "CorporateClientTerminal",
    "ClearingRiskPolicy",
    "ClearingAccount",
    "ClearingJournalEntry",
    "ClearingEscrowHold",
    "EscrowDeliveryProofLog",
    "EscrowReleaseInstruction",
    "ClearingTransferOrder",
    "JudicialEnforcementOrder",
    "ClearingAmlReviewWorkItem",
    "ClearingEscrowReviewWorkItem",
    "ClearingEnforcementNoticeWorkItem",
    "StdClearingHouseService",
    "ClearingOperationsService",
    "PublicClearingPortal",
    "AccountOnboardingRole",
    "ClearingEscrowOperatorRole",
    "ClearingReviewReversalRole",
    "JudicialEnforcementRole",
    "AmlComplianceRole",
]
