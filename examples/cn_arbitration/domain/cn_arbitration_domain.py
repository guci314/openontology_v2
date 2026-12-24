"""中国商事仲裁与托管争议裁决业务领域模型（纯业务蓝图 · Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段，
精准对接标准水平协议（主体资质核验与担保托管清算）及对外生效裁决公开核验门户。
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Any, ClassVar, Literal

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

DEFAULT_COMMISSION_ORG = "中国商事仲裁与托管争议裁决委员会"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")
_FOUR_DP = Decimal("0.0001")
_SEAT_ROLE_LABELS: dict[str, str] = {
    "SOLE": "独任仲裁员",
    "PRESIDING": "首席仲裁员",
    "CO_ARBITRATOR": "合议庭仲裁员",
}
_PROCEDURE_LABELS: dict[str, str] = {
    "SUMMARY": "简易程序（独任1人）",
    "ORDINARY": "普通程序（合议庭3人）",
}
_REQUESTED_PROCEDURE_MAP: dict[str, str] = {
    "按争议金额自动判定": "AUTO",
    "AUTO": "AUTO",
    "简易程序（独任1人）": "SUMMARY",
    "SUMMARY": "SUMMARY",
    "普通程序（合议庭3人）": "ORDINARY",
    "ORDINARY": "ORDINARY",
}
ARBITRATOR_ACTOR_IDS: tuple[str, ...] = (
    "organ:arb_zhou",
    "organ:arb_shen",
    "organ:arb_lin",
    "organ:arb_xu",
    "organ:arb_he",
    "organ:arb_gu",
)
ARBITRATOR_ACTOR_TO_NAME: dict[str, str] = {
    "organ:arb_zhou": "周明远",
    "organ:arb_shen": "沈知微",
    "organ:arb_lin": "林致远",
    "organ:arb_xu": "许景行",
    "organ:arb_he": "何承志",
    "organ:arb_gu": "顾清源",
}
ARBITRATOR_ACTOR_LABELS: dict[str, str] = {
    "organ:arb_zhou": "周明远（外部实名仲裁员）",
    "organ:arb_shen": "沈知微（外部实名仲裁员）",
    "organ:arb_lin": "林致远（外部实名仲裁员）",
    "organ:arb_xu": "许景行（外部实名仲裁员）",
    "organ:arb_he": "何承志（外部实名仲裁员）",
    "organ:arb_gu": "顾清源（外部实名仲裁员）",
}
DEFAULT_STAFF_NAMES: dict[str, str] = {
    "human:intake_song": "宋明理",
    "human:secretariat_chen": "陈书文",
    "human:issuance_lu": "陆审正",
    "human:execution_tang": "唐执远",
    "human:supervision_fang": "方清廉",
    **ARBITRATOR_ACTOR_TO_NAME,
    "system:recusal-relay": "回避核查自动中继",
    "system:deliberation-relay": "合议评议自动归档中继",
    "system:bootstrap": "系统管理员",
}
_ROLE_FALLBACK_STAFF_NAMES: dict[str, str] = {
    "IntakeRole": "仲裁立案受理专员",
    "SecretariatRole": "案件秘书专员",
    "TribunalIssuanceRole": "裁决审核签发专员",
    "ExecutionRole": "裁决执行归档专员",
    "SupervisionRole": "仲裁监督审查专员",
    "admin": "仲裁系统管理员",
}
_AUTO_RELAY_VERIFIER_LABEL = "合议评议自动归档中继"
_MACHINE_ACTOR_PREFIXES: tuple[str, ...] = (
    "human:",
    "organ:",
    "system:",
    "agent:",
    "agent_ext:",
    "m0:",
)


def _has_machine_actor_prefix(value: str) -> bool:
    raw = str(value or "").strip().lower()
    return any(raw.startswith(pfx) for pfx in _MACHINE_ACTOR_PREFIXES)


def _resolve_actor_display_name(actor: Actor) -> str:
    """将当前经办/复核人员标识解析为持久化中文真实姓名，严禁落盘机器英文前缀。"""
    aid = str(actor.actor_id or "").strip()
    if aid in DEFAULT_STAFF_NAMES:
        return DEFAULT_STAFF_NAMES[aid]
    if aid and ":" not in aid and any("\u4e00" <= ch <= "\u9fff" for ch in aid):
        return aid
    if _has_machine_actor_prefix(aid):
        return _ROLE_FALLBACK_STAFF_NAMES.get(actor.role, "仲裁经办专员")
    return aid or _ROLE_FALLBACK_STAFF_NAMES.get(actor.role, "仲裁经办专员")


def _q2(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _q4(val: Decimal | int | str) -> Decimal:
    return Decimal(str(val)).quantize(_FOUR_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _next_version_no(current: str) -> str:
    num_str = str(current or "V0").removeprefix("V")
    cur_num = int(num_str) if num_str.isdigit() else 0
    return f"V{cur_num + 1}"


def _compute_award_seal_digest(
    *,
    award_ref: str,
    case_id: str,
    escrow_ref: str,
    commitment_ref: str,
    payer_org: str,
    payee_org: str,
    disputed_escrow_amount: Decimal,
    award_to_payee: Decimal,
    refund_to_payer: Decimal,
) -> str:
    """生成仅基于公开执行要素的防伪签章摘要（绝不混入秘密评议与当事人隐私）。"""
    canonical = "|".join(
        [
            award_ref,
            case_id,
            escrow_ref,
            commitment_ref,
            payer_org,
            payee_org,
            f"{_q2(disputed_escrow_amount):.2f}",
            f"{_q2(award_to_payee):.2f}",
            f"{_q2(refund_to_payer):.2f}",
        ]
    )
    return "SEAL-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24].upper()


cn_arbitration = Ontology(
    "cn_arbitration",
    description="商事仲裁与托管争议裁决",
)


# =====================================================================
# 0. 标准水平协议消费（中文化本地契约投影）与外部协作者终端声明
# =====================================================================
class ArbAttestationStandingDTO(AttestationStandingDTO):
    """市场监管工商主体存续核验回执。"""

    subject_ref: str = field(description="核验主体信用代码或标识")
    entity_name: str = field(default="", description="核验企业名称")
    standing: str = field(description="工商存续状态")
    active: bool = field(description="是否正常存续")
    issuer_org: str = field(description="权威核验登记机关")
    verification_note: str = field(default="", description="核验结论说明")
    details: dict[str, Any] = field(default_factory=dict, description="工商核验明细")


class ArbAttestationRegistryProtocol(AttestationRegistryProtocol):
    """市场监管工商存续核验：只读核验企业统一社会信用代码与工商主体存续状态。"""

    @op(readonly=True)
    def verify_standing(
        self,
        subject_ref: Annotated[str, field(description="企业统一社会信用代码或机构标识")],
    ) -> ArbAttestationStandingDTO:
        """核验企业工商存续状态：只读查验申请人与被申请人是否正常存续。"""
        ...


class ArbClearingHouseProtocol(ClearingHouseProtocol):
    """担保托管清算行服务：对接担保托管清算行查询托管账户余额并执行强制划扣与原路退款。"""

    @op
    def lock_escrow(
        self,
        escrow_ref: Annotated[str, field(description="关联担保托管单号")],
        commitment_ref: Annotated[str, field(description="关联商业承诺号")],
        payer_org: Annotated[str, field(description="托管付款方机构")],
        payee_org: Annotated[str, field(description="托管收款方机构")],
        amount: Annotated[Decimal, field(description="托管锁定金额（元）")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> EscrowLockDTO:
        """冻结担保托管资金：锁定双方履约担保余额。"""
        ...

    @op
    def release_escrow(
        self,
        escrow_ref: Annotated[str, field(description="关联担保托管单号")],
        claim_amount: Annotated[Decimal, field(description="强制划扣金额（元）")],
        delivery_proof_ref: Annotated[str, field(default="", description="终局裁决书防伪执行凭证")] = "",
    ) -> EscrowLockDTO:
        """强制划扣托管资金至收款方：凭生效终局裁决书完成托管清算划转。"""
        ...

    @op
    def refund_escrow(
        self,
        escrow_ref: Annotated[str, field(description="关联担保托管单号")],
        refund_amount: Annotated[Decimal, field(description="原路退款金额（元）")],
        reason: Annotated[str, field(default="", description="原路退款依据")] = "",
    ) -> EscrowLockDTO:
        """原路退回托管资金至付款方：凭生效终局裁决书将托管资金退回付款方。"""
        ...

    @op
    def transfer_direct(
        self,
        transfer_ref: Annotated[str, field(description="清算划转流水号")],
        commitment_ref: Annotated[str, field(description="关联商业承诺号")],
        from_org: Annotated[str, field(description="付款机构名称")],
        to_org: Annotated[str, field(description="收款机构名称")],
        amount: Annotated[Decimal, field(description="划转金额（元）")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> ClearingTransferDTO:
        """执行清算直连划转：办理仲裁裁决配套资金划付。"""
        ...

    @op(readonly=True)
    def get_balance(
        self,
        org_id: Annotated[str, field(description="托管机构名称或清算账号")],
        currency: Annotated[str, field(default="CNY", description="结算币种")] = "CNY",
    ) -> Decimal:
        """查询担保托管清算账户余额：只读核验付款方或收款方可用清算余额。"""
        ...


class ArbitratorTerminal(AgentInterface):
    """外部实名仲裁员终端：独立提交本人回避自查声明与合议表决签认意见。"""

    @skill()
    def declare_recusal(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """仲裁员本人实名签报与案件当事人的利害关系回避声明。"""
        ...

    @skill()
    def sign_deliberation_vote(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """仲裁员本人实名签署合议庭表决意见并完成裁决核销签认。"""
        ...


class LitigantTerminal(AgentInterface):
    """外部当事人经办终端：仅接收立案、组庭、开庭、生效裁决与执行结案通知，物理隔离内部卷宗。"""

    @skill()
    def notify_arbitration_event(self, case_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向申请人或被申请人发送脱敏程序节点与裁决执行结果通知。"""
        ...


cn_arbitration.use(ArbAttestationRegistryProtocol, alias="AttestationRegistryProtocol")
cn_arbitration.use(ArbClearingHouseProtocol, alias="ClearingHouseProtocol")
cn_arbitration.use(ArbitratorTerminal, trust="organ")
cn_arbitration.use(LitigantTerminal, trust="counterparty")


# =====================================================================
# 1. 结构化值对象（公开核验凭证与协作待办回执）
# =====================================================================
class PublicAwardCertificateDTO(Value):
    """生效裁决书对外公开核验凭证（仅含核心执行要素，零评议秘密、零当事人隐私）。"""

    verified: bool = field(description="是否核验生效")
    award_ref: str = field(description="裁决书编号")
    escrow_ref: str = field(default="", description="关联托管单号")
    commitment_ref: str = field(default="", description="关联承诺号")
    award_to_payee: Decimal = field(default=_ZERO, description="判付收款方金额（元）")
    refund_to_payer: Decimal = field(default=_ZERO, description="退回付款方金额（元）")
    award_status: str = field(default="", description="裁决效力状态")
    seal_digest: str = field(default="", description="防伪签章摘要")
    note: str = field(default="", description="核验说明")


class ArbRecusalReceipt(Value):
    """仲裁员本人实名回避声明回执。"""

    declared_clear: bool = field(default=True, description="本人确认与本案双方及关联方无应回避利害关系")
    conflict_hit: bool = field(default=False, description="是否命中亲属、顾问、持股等法定回避情形")
    declaration_note: str = field(default="经本人实名核查，与案件双方及关联企业不存在利害关系", description="回避自查说明")


class ArbVoteSignoffReceipt(Value):
    """仲裁员本人实名合议表决与签认回执。"""

    support_majority: bool = field(default=True, description="是否赞成合议庭拟定资金分配方案")
    award_to_payee: Decimal = field(default=_ZERO, description="表决判付收款方金额（元）")
    refund_to_payer: Decimal = field(default=_ZERO, description="表决退回付款方金额（元）")
    deliberation_secret_notes: str = field(
        default="经合议庭审理查明履约与交割事实，同意按该比例分配托管资金",
        description="本人内部秘密评议与少数意见记录（严格保密）",
    )


class ArbExecutionReconReceipt(Value):
    """担保托管清算行执行回执三方对账回执。"""

    reconciled: bool = field(default=True, description="三方对账是否一致")
    clearing_receipt_ref: str = field(default="", description="清算行防伪回执流水号")
    receipt_digest: str = field(default="", description="清算行回执签章摘要")
    recon_note: str = field(default="已核对裁决书分配额、推送指令与清算行防伪回执完全一致", description="对账复核结论")


# =====================================================================
# 2. 核心业务对象（主档 / 单据 / 台账 / 机构前缀协作待办）
# =====================================================================
@cn_arbitration.entity(kind="master")
class ArbitrationRulePolicy(Entity):
    """商事仲裁规则与程序门槛参数：锁定简易独任与普通单数合议庭阈值、回避期限及受理费率。"""

    policy_id: str = field(primary_key=True, auto_generate=True, id_prefix="ARBP-", description="仲裁规则编号")
    name: str = field(description="仲裁规则名称")
    ordinary_threshold: Decimal = field(default=Decimal("5000000.00"), description="普通合议庭争议金额阈值（元）")
    summary_panel_size: int = field(default=1, description="简易程序独任人数（法定1人）")
    ordinary_panel_size: int = field(default=3, description="普通程序合议庭人数（3人及以上单数）")
    recusal_deadline_days: int = field(default=5, description="仲裁员回避声明提交期限（日）")
    fee_rate: Decimal = field(default=Decimal("0.0100"), description="仲裁受理费费率（如0.01）")
    version_no: str = field(default="V1", description="版本号")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "EFFECTIVE", "RETIRED"),
        choice_labels={"DRAFT": "草稿", "EFFECTIVE": "生效中", "RETIRED": "已废止"},
        description="规则状态",
    )
    effective_from: datetime | None = field(default=None, nullable=True, description="规则生效时间")
    retired_at: datetime | None = field(default=None, nullable=True, description="规则废止时间")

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


@cn_arbitration.entity(kind="master")
class ArbitrationCase(Entity):
    """托管争议商事仲裁案件主档：贯穿立案审查、实名组庭、开庭质证、合议终局裁决与强制执行全流程。"""

    case_id: str = field(primary_key=True, auto_generate=True, id_prefix="ARB-", description="仲裁案件编号")
    escrow_ref: str = field(index=True, description="关联托管单号")
    claimant_org: str = field(description="申请人企业名称")
    respondent_org: str = field(description="被申请人企业名称")
    disputed_escrow_amount: Decimal = field(default=_ZERO, description="争议托管锁定总额（元）")
    procedure_type: str = field(
        default="ORDINARY",
        choices=("SUMMARY", "ORDINARY"),
        choice_labels=_PROCEDURE_LABELS,
        description="适用仲裁程序",
    )
    required_arbitrators: int = field(default=3, description="法定组庭单数人数")
    created_at: datetime | None = field(default=None, nullable=True, description="立案申请登记时间")
    policy_id: Ref[ArbitrationRulePolicy] = field(index=True, description="仲裁规则编号")
    commitment_ref: str = field(index=True, description="关联商业承诺号")
    arbitration_clause_ref: str = field(description="有效仲裁协议凭证号")
    claimant_uscc: str = field(description="申请人统一社会信用代码")
    claimant_standing_verified: bool = field(default=False, description="申请人主体存续已核验")
    claimant_contact_secret: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="申请人敏感联系方式与隐私档案（强制脱敏）",
    )
    respondent_uscc: str = field(description="被申请人统一社会信用代码")
    respondent_standing_verified: bool = field(default=False, description="被申请人主体存续已核验")
    respondent_contact_secret: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="被申请人敏感联系方式与隐私档案（强制脱敏）",
    )
    standing_verify_note: str = field(default="", description="工商主体存续核验结论")
    payer_org: str = field(description="托管付款方机构")
    payee_org: str = field(description="托管收款方机构")
    principal_amount: Decimal = field(default=_ZERO, description="争议本金金额（元）")
    ancillary_amount: Decimal = field(default=_ZERO, description="违约金利息等附随主张金额（元）")
    fee_due: Decimal = field(default=_ZERO, description="应缴仲裁受理费（元）")
    fee_paid: Decimal = field(default=_ZERO, description="实缴仲裁受理费（元）")
    fee_receipt_no: str = field(default="", description="受理费缴费回单号")
    hearing_round: int = field(default=0, description="开庭质证轮次")
    hearing_held: bool = field(default=False, description="当前仲裁庭是否已完成开庭质证")
    hearing_at: datetime | None = field(default=None, nullable=True, description="最近一次有效开庭时间")
    extension_service_note: str = field(default="", description="审理期限延期批准与电子送达留痕")
    ledger_version: str = field(default="V0", description="台账流水版本号")
    suspended_from_status: str | None = field(
        default=None,
        nullable=True,
        choice_labels={
            "PANEL_FORMING": "组庭与回避审查中",
            "HEARING": "开庭与举证质证中",
            "DELIBERATING": "合议表决与签认中",
        },
        description="暂停前案件阶段",
    )
    suspend_reason: str = field(default="", description="暂停或程序中止原因说明")
    termination_reason: str = field(default="", description="不予受理或撤案终结说明")
    status: str = field(
        default="FILED",
        choices=(
            "FILED",
            "ACCEPTED",
            "PANEL_FORMING",
            "HEARING",
            "DELIBERATING",
            "SUSPENDED",
            "AWARD_ISSUED",
            "ENFORCING",
            "CLOSED",
            "REJECTED",
            "WITHDRAWN",
        ),
        choice_labels={
            "FILED": "已申请待审查",
            "ACCEPTED": "已立案待组庭",
            "PANEL_FORMING": "组庭与回避审查中",
            "HEARING": "开庭与举证质证中",
            "DELIBERATING": "合议表决与签认中",
            "SUSPENDED": "回避异议暂停审查",
            "AWARD_ISSUED": "终局裁决已生效",
            "ENFORCING": "强制执行划扣中",
            "CLOSED": "已执行结案",
            "REJECTED": "不予受理",
            "WITHDRAWN": "已撤案终结",
        },
        description="案件状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "FILED": ("ACCEPTED", "REJECTED", "WITHDRAWN"),
        "ACCEPTED": ("PANEL_FORMING", "WITHDRAWN"),
        "PANEL_FORMING": ("HEARING", "SUSPENDED", "WITHDRAWN"),
        "HEARING": ("DELIBERATING", "PANEL_FORMING", "SUSPENDED", "WITHDRAWN"),
        "DELIBERATING": ("AWARD_ISSUED", "PANEL_FORMING", "SUSPENDED", "WITHDRAWN"),
        "SUSPENDED": ("PANEL_FORMING", "HEARING", "DELIBERATING", "WITHDRAWN"),
        "AWARD_ISSUED": ("ENFORCING",),
        "ENFORCING": ("CLOSED",),
        "CLOSED": (),
        "REJECTED": (),
        "WITHDRAWN": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "FILED": "已申请待审查",
        "ACCEPTED": "已立案待组庭",
        "PANEL_FORMING": "组庭与回避审查中",
        "HEARING": "开庭与举证质证中",
        "DELIBERATING": "合议表决与签认中",
        "SUSPENDED": "回避异议暂停审查",
        "AWARD_ISSUED": "终局裁决已生效",
        "ENFORCING": "强制执行划扣中",
        "CLOSED": "已执行结案",
        "REJECTED": "不予受理",
        "WITHDRAWN": "已撤案终结",
    }


@cn_arbitration.entity(kind="document")
class TribunalSeat(Entity):
    """仲裁庭实名席位档案：锁定每位仲裁员唯一外部实名终端账号及回避退席替补轨迹。"""

    seat_id: str = field(primary_key=True, auto_generate=True, id_prefix="SEAT-", description="仲裁席位编号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    seat_role: str = field(
        default="CO_ARBITRATOR",
        choices=("SOLE", "PRESIDING", "CO_ARBITRATOR"),
        choice_labels={"SOLE": "独任仲裁员", "PRESIDING": "首席仲裁员", "CO_ARBITRATOR": "合议庭仲裁员"},
        description="仲裁庭席位职责",
    )
    arbitrator_name: str = field(description="仲裁员姓名")
    arbitrator_actor_id: str = field(
        index=True,
        choices=ARBITRATOR_ACTOR_IDS,
        choice_labels=ARBITRATOR_ACTOR_LABELS,
        description="仲裁员本人实名终端",
    )
    selection_source: str = field(default="机构指定", description="选定或指定来源")
    conflict_checked: bool = field(default=False, description="利益冲突核查库已核验无关联")
    recusal_cleared: bool = field(default=False, description="本人实名回避声明已核销无利害")
    note: str = field(default="", description="业务留痕说明")
    assigned_at: datetime | None = field(default=None, nullable=True, description="指定组庭时间")
    status: str = field(
        default="DESIGNATED",
        choices=("DESIGNATED", "ACTIVE", "DECLINED", "RECUSED", "REPLACED"),
        choice_labels={
            "DESIGNATED": "已指定待回避声明",
            "ACTIVE": "在岗履职中",
            "DECLINED": "拒单或超期未回应",
            "RECUSED": "利害回避退席",
            "REPLACED": "已替补改派",
        },
        description="席位状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DESIGNATED": ("ACTIVE", "DECLINED", "RECUSED"),
        "ACTIVE": ("RECUSED", "REPLACED"),
        "DECLINED": ("REPLACED",),
        "RECUSED": ("REPLACED",),
        "REPLACED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DESIGNATED": "已指定待回避声明",
        "ACTIVE": "在岗履职中",
        "DECLINED": "拒单或超期未回应",
        "RECUSED": "利害回避退席",
        "REPLACED": "已替补改派",
    }


@cn_arbitration.entity(kind="document")
class EvidenceRecord(Entity):
    """不可变证据链封存凭证：固化合同承诺、交割单据、第三方货损检验报告与余额变更回单。"""

    evidence_id: str = field(primary_key=True, auto_generate=True, id_prefix="EVD-", description="证据封存编号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    evidence_kind: str = field(
        default="DELIVERY_PROOF",
        choices=("CONTRACT", "DELIVERY_PROOF", "INSPECTION_REPORT", "ESCROW_ADJUSTMENT", "OTHER"),
        choice_labels={
            "CONTRACT": "合同与商业承诺文书",
            "DELIVERY_PROOF": "物流交割凭证",
            "INSPECTION_REPORT": "第三方货损检验报告",
            "ESCROW_ADJUSTMENT": "托管余额变动回单",
            "OTHER": "其他举证材料",
        },
        description="证据类别",
    )
    submitted_by_org: str = field(description="举证提交主体")
    document_ref: str = field(description="原始商业凭证编号")
    content_digest: str = field(description="不可变哈希存证摘要")
    hearing_round: int = field(default=1, description="开庭质证轮次")
    return_reason: str = field(default="", description="退回补正说明")
    sealed_at: datetime | None = field(default=None, nullable=True, description="入卷封存时间")
    status: str = field(
        default="SEALED",
        choices=("SEALED", "RETURNED"),
        choice_labels={"SEALED": "已封存入卷", "RETURNED": "退回补正"},
        description="证据状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SEALED": ("RETURNED",),
        "RETURNED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SEALED": "已封存入卷",
        "RETURNED": "退回补正",
    }


@cn_arbitration.entity(kind="document")
class DeliberationVote(Entity):
    """合议庭秘密评议与实名表决签认记录：按机构隔离且秘密评议内容强制脱敏。"""

    vote_id: str = field(primary_key=True, auto_generate=True, id_prefix="VOT-", description="表决签认编号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    seat_id: Ref[TribunalSeat] = field(index=True, description="仲裁席位编号")
    commission_org: str = field(default=DEFAULT_COMMISSION_ORG, rls_tag=True, description="所属仲裁机构")
    arbitrator_name: str = field(description="仲裁员姓名")
    arbitrator_actor_id: str = field(
        choice_labels=ARBITRATOR_ACTOR_LABELS,
        description="仲裁员本人实名终端",
    )
    round_no: int = field(default=1, description="合议轮次")
    support_majority: bool = field(default=True, description="是否赞成拟定分配方案")
    award_to_payee: Decimal = field(default=_ZERO, description="判付收款方金额（元）")
    refund_to_payer: Decimal = field(default=_ZERO, description="退回付款方金额（元）")
    deliberation_secret_notes: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="合议庭秘密评议与少数意见记录（强制脱敏保密）",
    )
    verified_by_actor_id: str = field(
        default="",
        description="表决核销记录人",
    )
    signed_at: datetime | None = field(default=None, nullable=True, description="本人实名签认时间")
    status: str = field(
        default="RECORDED",
        choices=("RECORDED", "VOIDED"),
        choice_labels={"RECORDED": "有效已实名签认", "VOIDED": "因回避或重评作废"},
        description="表决状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "RECORDED": ("VOIDED",),
        "VOIDED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "RECORDED": "有效已实名签认",
        "VOIDED": "因回避或重评作废",
    }


@cn_arbitration.entity(kind="document")
class ArbitrationAward(Entity):
    """一裁终局商事仲裁裁决书：签发生效后永久锁定不可撤销篡改，驱动托管强制划扣与退款。"""

    award_ref: str = field(primary_key=True, auto_generate=True, id_prefix="AWD-", description="裁决书编号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    escrow_ref: str = field(index=True, description="关联托管单号")
    commitment_ref: str = field(index=True, description="关联商业承诺号")
    payer_org: str = field(description="托管付款方机构")
    payee_org: str = field(description="托管收款方机构")
    disputed_escrow_amount: Decimal = field(default=_ZERO, description="争议托管锁定总额（元）")
    award_to_payee: Decimal = field(default=_ZERO, description="判付收款方金额（元）")
    refund_to_payer: Decimal = field(default=_ZERO, description="退回付款方金额（元）")
    deliberation_secret_summary: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="合议庭内部秘密评议纪要（强制脱敏，严禁对外公开）",
    )
    baseline_verifier_actor_id: str = field(
        default="",
        description="合议表决核销人",
    )
    issuer_reviewer_actor_id: str = field(
        default="",
        description="裁决书签发复核人",
    )
    seal_digest: str = field(default="", description="防伪签章摘要")
    void_reason: str = field(default="", description="签发前作废原因")
    issued_at: datetime | None = field(default=None, nullable=True, description="签发生效时间")
    closed_at: datetime | None = field(default=None, nullable=True, description="执行结案时间")
    status: str = field(
        default="DRAFT",
        choices=("DRAFT", "VOIDED", "EFFECTIVE", "ENFORCING", "CLOSED"),
        choice_labels={
            "DRAFT": "拟稿待复核签发",
            "VOIDED": "签发前已作废",
            "EFFECTIVE": "一裁终局已生效",
            "ENFORCING": "强制执行中",
            "CLOSED": "已执行结案",
        },
        description="裁决效力状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("EFFECTIVE", "VOIDED"),
        "VOIDED": (),
        "EFFECTIVE": ("ENFORCING",),
        "ENFORCING": ("CLOSED",),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "拟稿待复核签发",
        "VOIDED": "签发前已作废",
        "EFFECTIVE": "一裁终局已生效",
        "ENFORCING": "强制执行中",
        "CLOSED": "已执行结案",
    }


@cn_arbitration.entity(kind="document")
class ExecutionInstruction(Entity):
    """担保托管清算行强制执行指令单：承载划扣与退款幂等推送、原键重推及互斥三方回执对账。"""

    instruction_id: str = field(primary_key=True, auto_generate=True, id_prefix="EXE-", description="执行指令编号")
    award_ref: Ref[ArbitrationAward] = field(index=True, description="裁决书编号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    escrow_ref: str = field(index=True, description="关联托管单号")
    direction: str = field(
        default="RELEASE",
        choices=("RELEASE", "REFUND"),
        choice_labels={"RELEASE": "强制划扣至收款方", "REFUND": "原路退回付款方"},
        description="执行资金方向",
    )
    idempotency_key: str = field(index=True, description="防重幂等执行键")
    amount: Decimal = field(default=_ZERO, description="金额（元）")
    retry_count: int = field(default=0, description="原幂等键重推次数")
    pusher_actor_id: str = field(
        default="",
        description="执行指令推送人",
    )
    reconciler_actor_id: str = field(
        default="",
        description="回执对账复核人",
    )
    clearing_receipt_ref: str = field(default="", description="清算行防伪回执流水号")
    receipt_digest: str = field(default="", description="清算行防伪回执摘要")
    failure_reason: str = field(default="", description="执行失败或超时说明")
    pushed_at: datetime | None = field(default=None, nullable=True, description="指令推送时间")
    reconciled_at: datetime | None = field(default=None, nullable=True, description="三方回执核销时间")
    status: str = field(
        default="DISPATCHED",
        choices=("DISPATCHED", "FAILED", "RECONCILED"),
        choice_labels={
            "DISPATCHED": "已推送待回执",
            "FAILED": "清算行拒付待原键重推",
            "RECONCILED": "回执三方对账已核销",
        },
        description="执行指令状态",
    )

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DISPATCHED": ("RECONCILED", "FAILED"),
        "FAILED": ("DISPATCHED",),
        "RECONCILED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DISPATCHED": "已推送待回执",
        "FAILED": "清算行拒付待原键重推",
        "RECONCILED": "回执三方对账已核销",
    }


@cn_arbitration.entity(kind="ledger")
class ArbitrationLedger(Entity):
    """仲裁受理费与强制执行划扣台账：只增不改，守护费款非负、执行总额守恒与时序严格单调递增。"""

    entry_id: str = field(primary_key=True, auto_generate=True, id_prefix="ALG-", description="台账流水号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    entry_type: str = field(
        choices=("FEE_IN", "FEE_REFUND", "EXEC_RELEASE", "EXEC_REFUND"),
        choice_labels={
            "FEE_IN": "受理费实收",
            "FEE_REFUND": "撤案退费",
            "EXEC_RELEASE": "裁决强制划扣核销",
            "EXEC_REFUND": "裁决原路退款核销",
        },
        description="台账业务类型",
    )
    amount: Decimal = field(default=_ZERO, description="金额（元）")
    version_no: str = field(default="V1", description="版本号")
    voucher_ref: str = field(default="", description="关联商业凭证或清算回执号")
    note: str = field(default="", description="业务留痕说明")
    recorded_at: datetime | None = field(default=None, nullable=True, description="记账时间")


# =====================================================================
# 3. 跨岗位与仲裁员实名终端协作待办（全带 Arb 全局唯一前缀）
# =====================================================================
@cn_arbitration.entity
class ArbRecusalWorkItem(WorkItem):
    """仲裁员本人实名回避声明待办：定向投递至仲裁员实名终端，经二道防线核销无利害后解锁在岗资格。"""

    __result_model__ = ArbRecusalReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="AREC-", description="回避声明工单号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    seat_id: Ref[TribunalSeat] = field(index=True, description="仲裁席位编号")
    arbitrator_name: str = field(default="", description="仲裁员姓名")
    case_title: str = field(default="", description="争议案件摘要")
    escrow_ref: str = field(default="", description="关联托管单号")
    declared_clear: bool = field(default=False, description="已核验无利害关系")
    conflict_hit: bool = field(default=False, description="命中应回避利害关系")
    declaration_note: str = field(default="", description="回避核查结论")


@cn_arbitration.entity
class ArbDeliberationWorkItem(WorkItem):
    """仲裁员本人实名合议表决签认待办：定向投递至每位在岗仲裁员，全员实名核销后方可起草裁决书。"""

    __result_model__ = ArbVoteSignoffReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="AVOT-", description="合议签认工单号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    seat_id: Ref[TribunalSeat] = field(index=True, description="仲裁席位编号")
    arbitrator_name: str = field(default="", description="仲裁员姓名")
    case_title: str = field(default="", description="争议案件摘要")
    round_no: int = field(default=1, description="合议轮次")
    signed_off: bool = field(default=False, description="已完成本人实名签认")


@cn_arbitration.entity
class ArbExecutionReconWorkItem(WorkItem):
    """执行回执三方对账待办：推送强制执行指令后自动交接二道防线仲裁监督岗独立对账核销。"""

    __result_model__ = ArbExecutionReconReceipt
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待处理",
        "IN_PROGRESS": "处理中",
        "COMPLETED": "已完成",
        "REJECTED": "已驳回",
        "CANCELLED": "已取消",
    }
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="ARCN-", description="执行回执对账工单号")
    case_id: Ref[ArbitrationCase] = field(index=True, description="仲裁案件编号")
    award_ref: Ref[ArbitrationAward] = field(index=True, description="裁决书编号")
    instruction_id: Ref[ExecutionInstruction] = field(index=True, description="执行指令编号")
    direction_label: str = field(default="", description="执行方向")
    case_title: str = field(default="", description="争议案件摘要")
    escrow_ref: str = field(default="", description="关联托管单号")
    amount: Decimal = field(default=_ZERO, description="金额（元）")


# =====================================================================
# 4. 领域共用辅助校验函数
# =====================================================================
def _monotonic_ledger_now(tx: TxContext, case_id: str) -> datetime:
    cur = _as_utc(tx.now)
    prev_times = [
        _as_utc(lg.recorded_at)
        for lg in tx.query(ArbitrationLedger, case_id=case_id)
        if lg.recorded_at is not None
    ]
    return max([cur, *prev_times]) if prev_times else cur


def _append_ledger_entry(
    tx: TxContext,
    case: ArbitrationCase,
    *,
    entry_type: str,
    amount: Decimal,
    voucher_ref: str,
    note: str,
) -> ArbitrationLedger:
    case.ledger_version = _next_version_no(case.ledger_version)
    row = ArbitrationLedger(
        entry_id=tx.generate_id(ArbitrationLedger),
        case_id=case.case_id,
        entry_type=entry_type,
        amount=_q2(amount),
        version_no=case.ledger_version,
        voucher_ref=voucher_ref,
        note=note,
        recorded_at=_monotonic_ledger_now(tx, case.case_id),
    )
    tx.add(row)
    return row


def _validate_arbitrator_actor_binding(
    tx: TxContext,
    case_id: str,
    arbitrator_name: str,
    arbitrator_actor_id: str,
) -> str:
    actor = arbitrator_actor_id.strip()
    if not actor:
        raise InvariantError("必须绑定仲裁员本人实名终端账号，严禁无实名账号组庭", code="ARBITRATOR_ACTOR_REQUIRED")
    if not actor.startswith("organ:arb_"):
        raise InvariantError(
            "所选账号非外部实名仲裁员终端账号，严禁由内部工作人员或非实名账号充当仲裁员",
            code="ARBITRATOR_ACTOR_NOT_EXTERNAL",
        )
    active_seats = [
        s
        for s in tx.query(TribunalSeat, case_id=case_id)
        if s.status in ("DESIGNATED", "ACTIVE")
    ]
    if any(s.arbitrator_name == arbitrator_name for s in active_seats):
        raise InvariantError(f"仲裁员「{arbitrator_name}」已在本案在岗或待核查席位中，严禁一人分饰多席", code="DUPLICATE_ARBITRATOR_SEAT")
    if any(s.arbitrator_actor_id == actor for s in active_seats):
        raise InvariantError(
            "该仲裁员实名终端账号已占据本案另一席位，严禁同一账号一人分饰多席凑足法定人数",
            code="DUPLICATE_ARBITRATOR_ACTOR",
        )
    for seat in tx.query(TribunalSeat):
        if seat.arbitrator_actor_id == actor and seat.arbitrator_name != arbitrator_name:
            raise InvariantError(
                f"实名终端账号已归属仲裁员「{seat.arbitrator_name}」，严禁冒用并绑定给「{arbitrator_name}」",
                code="ARBITRATOR_IDENTITY_CONFLICT",
            )
        if seat.arbitrator_name == arbitrator_name and seat.arbitrator_actor_id and seat.arbitrator_actor_id != actor:
            raise InvariantError(
                f"仲裁员「{arbitrator_name}」已绑定固定实名终端账号，严禁擅自替换为其他账号",
                code="ARBITRATOR_IDENTITY_CONFLICT",
            )
    return actor


def _active_cleared_seats(ctx: ReadContext, case_id: str) -> list[TribunalSeat]:
    recused_seat_ids: set[str] = set()
    cleared_seat_ids: set[str] = set()
    for wi in ctx.query(ArbRecusalWorkItem, case_id=case_id):
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        if wi.status == "REJECTED" or wi.conflict_hit or bool(res.get("conflict_hit", False)):
            recused_seat_ids.add(wi.seat_id)
        elif wi.status == "COMPLETED" and wi.declared_clear and not wi.conflict_hit:
            cleared_seat_ids.add(wi.seat_id)
    out: list[TribunalSeat] = []
    for seat in ctx.query(TribunalSeat, case_id=case_id, status="ACTIVE"):
        if seat.seat_id in recused_seat_ids:
            continue
        if seat.conflict_checked and seat.recusal_cleared and seat.seat_id in cleared_seat_ids:
            out.append(seat)
    return out


def _validate_tribunal_quorum(ctx: ReadContext, case: ArbitrationCase) -> list[TribunalSeat]:
    if case.required_arbitrators < 1 or case.required_arbitrators % 2 == 0:
        raise InvariantError(
            f"案件 {case.case_id} 法定组庭人数 {case.required_arbitrators} 非法，必须为 1 人独任或 3 人以上单数合议庭",
            code="TRIBUNAL_EVEN_FORBIDDEN",
        )
    active = _active_cleared_seats(ctx, case.case_id)
    if len(active) != case.required_arbitrators:
        raise InvariantError(
            f"案件 {case.case_id} 当前已完成本人实名回避核销的在岗仲裁员为 {len(active)} 人，须满法定单数 {case.required_arbitrators} 人",
            code="TRIBUNAL_QUORUM_INCOMPLETE",
        )
    unique_actors = {s.arbitrator_actor_id for s in active}
    if len(unique_actors) != len(active):
        raise InvariantError("合议庭在岗仲裁员实名终端账号存在重复，严禁一人分饰多席", code="DUPLICATE_ARBITRATOR_ACTOR")
    if case.required_arbitrators == 1:
        if active[0].seat_role != "SOLE":
            raise InvariantError("简易程序独任仲裁庭席位职责必须为独任仲裁员", code="SOLE_ROLE_MISMATCH")
    else:
        presiding_cnt = sum(1 for s in active if s.seat_role == "PRESIDING")
        if presiding_cnt != 1:
            raise InvariantError("普通程序合议庭必须且仅能设立 1 名首席仲裁员", code="PRESIDING_COUNT_INVALID")
    return active


def _validate_votes_and_majority(
    ctx: ReadContext,
    case: ArbitrationCase,
    *,
    expected_award_to_payee: Decimal,
    expected_refund_to_payer: Decimal,
) -> list[DeliberationVote]:
    active_seats = _validate_tribunal_quorum(ctx, case)
    active_seat_ids = {s.seat_id for s in active_seats}
    valid_votes = [
        v
        for v in ctx.query(DeliberationVote, case_id=case.case_id, status="RECORDED")
        if v.seat_id in active_seat_ids
    ]
    voted_seat_ids = {v.seat_id for v in valid_votes}
    if voted_seat_ids != active_seat_ids:
        raise InvariantError(
            f"合议庭尚有在岗仲裁员未完成本人实名表决签认核销（已签认 {len(voted_seat_ids)}/{len(active_seat_ids)} 人），严禁起草或签发裁决书",
            code="FULL_PANEL_SIGNOFF_REQUIRED",
        )
    exp_payee = _q2(expected_award_to_payee)
    exp_payer = _q2(expected_refund_to_payer)
    if exp_payee < _ZERO or exp_payer < _ZERO:
        raise InvariantError("判付收款方金额与退回付款方金额均不得为负数", code="AWARD_NEGATIVE_AMOUNT")
    if _q2(exp_payee + exp_payer) != _q2(case.disputed_escrow_amount):
        raise InvariantError(
            f"裁决分配额违背严格资金守恒：判付收款方 {exp_payee} 元与退回付款方 {exp_payer} 元之和不等于托管锁定总额 {case.disputed_escrow_amount} 元",
            code="ESCROW_CONSERVATION_VIOLATION",
        )
    matching_majority = [
        v
        for v in valid_votes
        if v.support_majority
        and _q2(v.award_to_payee) == exp_payee
        and _q2(v.refund_to_payer) == exp_payer
    ]
    if len(matching_majority) * 2 <= len(active_seats):
        raise InvariantError(
            "裁决书资金分配方案未获得在岗仲裁庭过半数有效实名表决通过，或偏离已锁定合议表决基准，严禁签发",
            code="DELIBERATION_BASELINE_MISMATCH",
        )
    return valid_votes


def _void_draft_awards_and_open_delib_items(tx: TxContext, case_id: str, reason: str) -> None:
    for aw in tx.query(ArbitrationAward, case_id=case_id, status="DRAFT"):
        aw.status = "VOIDED"
        aw.void_reason = reason
    for wi in tx.query(ArbDeliberationWorkItem, case_id=case_id):
        if wi.status in ("OPEN", "IN_PROGRESS"):
            wi.status = "CANCELLED"
            wi.resolution = reason


# =====================================================================
# 5. 全局法定仲裁业务红线（@invariant）
# =====================================================================
@cn_arbitration.invariant
def inv_policy_statutory_bounds(ctx: ReadContext) -> None:
    """仲裁规则法定门槛红线：简易独任必为1人、普通合议庭必为3人及以上单数，阈值与费率合法。"""
    for pol in ctx.query(ArbitrationRulePolicy):
        if pol.summary_panel_size != 1:
            raise InvariantError("简易程序独任仲裁庭法定人数必须固定为 1 人", code="POLICY_SUMMARY_SIZE_INVALID")
        if pol.ordinary_panel_size < 3 or pol.ordinary_panel_size % 2 == 0:
            raise InvariantError("普通程序合议庭法定人数必须为不少于 3 人的单数（严禁偶数）", code="POLICY_ORDINARY_PARITY_INVALID")
        if pol.ordinary_threshold <= _ZERO:
            raise InvariantError("普通程序争议金额阈值必须大于零", code="POLICY_THRESHOLD_INVALID")
        if pol.recusal_deadline_days < 1:
            raise InvariantError("回避声明提交期限不得少于 1 日", code="POLICY_RECUSAL_DAYS_INVALID")
        if pol.fee_rate <= _ZERO or pol.fee_rate >= Decimal("1.0000"):
            raise InvariantError("仲裁受理费费率必须位于 0 与 1 之间", code="POLICY_FEE_RATE_INVALID")


@cn_arbitration.invariant
def inv_tribunal_odd_parity_and_realname_integrity(ctx: ReadContext) -> None:
    """组庭单数、全员实名绑定与利害回避红线：严禁偶数庭、严禁一人分饰多席、回避者零有效表决。"""
    for case in ctx.query(ArbitrationCase):
        if case.disputed_escrow_amount <= _ZERO:
            raise InvariantError(f"案件 {case.case_id} 争议托管锁定总额必须大于零", code="DISPUTED_AMOUNT_INVALID")
        if case.principal_amount < _ZERO or case.ancillary_amount < _ZERO or case.fee_due < _ZERO or case.fee_paid < _ZERO:
            raise InvariantError(f"案件 {case.case_id} 争议本金、附随主张或受理费不得为负数", code="CASE_AMOUNT_NEGATIVE")
        if case.required_arbitrators < 1 or case.required_arbitrators % 2 == 0:
            raise InvariantError(f"案件 {case.case_id} 组庭人数 {case.required_arbitrators} 严禁为偶数", code="TRIBUNAL_EVEN_FORBIDDEN")
        if case.procedure_type == "SUMMARY" and case.required_arbitrators != 1:
            raise InvariantError(f"简易程序案件 {case.case_id} 必须由 1 名独任仲裁员审理", code="SUMMARY_MUST_BE_ONE")
        if case.procedure_type == "ORDINARY" and (case.required_arbitrators < 3 or case.required_arbitrators % 2 == 0):
            raise InvariantError(f"普通程序案件 {case.case_id} 必须由 3 名及以上单数合议庭审理", code="ORDINARY_MUST_BE_ODD_3")
        pol = ctx.get(ArbitrationRulePolicy, case.policy_id)
        if pol is not None and case.status not in ("FILED", "REJECTED", "WITHDRAWN"):
            total_claim = max(_q2(case.disputed_escrow_amount), _q2(case.principal_amount + case.ancillary_amount))
            if total_claim > pol.ordinary_threshold and case.procedure_type == "SUMMARY":
                raise InvariantError(
                    f"案件 {case.case_id} 合计争议金额 {total_claim} 超过普通程序阈值 {pol.ordinary_threshold}，严禁规避 3 人合议庭",
                    code="ORDINARY_THRESHOLD_EVASION",
                )

        live_seats = [
            s
            for s in ctx.query(TribunalSeat, case_id=case.case_id)
            if s.status in ("DESIGNATED", "ACTIVE")
        ]
        if len(live_seats) > case.required_arbitrators:
            raise InvariantError(f"案件 {case.case_id} 有效仲裁席位数量超过法定单数上限", code="TRIBUNAL_SEAT_OVERFLOW")
        seen_actors: set[str] = set()
        seen_names: set[str] = set()
        for s in live_seats:
            if not s.arbitrator_actor_id.startswith("organ:arb_"):
                raise InvariantError(f"席位 {s.seat_id} 未绑定有效外部实名仲裁员终端账号", code="ARBITRATOR_ACTOR_NOT_EXTERNAL")
            if s.arbitrator_actor_id in seen_actors or s.arbitrator_name in seen_names:
                raise InvariantError(f"案件 {case.case_id} 存在同一仲裁员重复占席违规", code="DUPLICATE_ARBITRATOR_ACTOR")
            seen_actors.add(s.arbitrator_actor_id)
            seen_names.add(s.arbitrator_name)
            if s.status == "ACTIVE" and (not s.conflict_checked or not s.recusal_cleared):
                raise InvariantError(f"席位 {s.seat_id} 未完成冲突核查与本人实名回避核销，严禁在岗履职", code="RECUSAL_NOT_CLEARED")

        # 命中回避退席的仲裁员严禁保留任何有效表决记录
        recused_ids = {s.seat_id for s in ctx.query(TribunalSeat, case_id=case.case_id, status="RECUSED")}
        if recused_ids:
            for v in ctx.query(DeliberationVote, case_id=case.case_id, status="RECORDED"):
                if v.seat_id in recused_ids:
                    raise InvariantError(
                        f"已回避退席仲裁员（席位 {v.seat_id}）仍存在未作废有效表决记录 {v.vote_id}",
                        code="RECUSED_VOTE_NOT_VOIDED",
                    )

        if case.status in ("HEARING", "DELIBERATING", "AWARD_ISSUED", "ENFORCING", "CLOSED"):
            _validate_tribunal_quorum(ctx, case)


@cn_arbitration.invariant
def inv_award_conservation_uniqueness_and_finality(ctx: ReadContext) -> None:
    """裁决分配资金严格守恒、同一托管单唯一生效裁决与一裁终局不可逆红线。"""
    effective_by_escrow: dict[str, str] = {}
    for aw in ctx.query(ArbitrationAward):
        if aw.disputed_escrow_amount <= _ZERO:
            raise InvariantError(f"裁决书 {aw.award_ref} 争议托管锁定总额必须大于零", code="AWARD_ESCROW_INVALID")
        if aw.award_to_payee < _ZERO or aw.refund_to_payer < _ZERO:
            raise InvariantError(f"裁决书 {aw.award_ref} 判付金额或退款金额不得为负数", code="AWARD_NEGATIVE_AMOUNT")
        if _q2(aw.award_to_payee + aw.refund_to_payer) != _q2(aw.disputed_escrow_amount):
            raise InvariantError(
                f"裁决书 {aw.award_ref} 违背资金守恒：判付 {aw.award_to_payee} 元与退款 {aw.refund_to_payer} 元之和不等于托管总额 {aw.disputed_escrow_amount} 元",
                code="ESCROW_CONSERVATION_VIOLATION",
            )
        if aw.status in ("EFFECTIVE", "ENFORCING", "CLOSED"):
            if aw.escrow_ref in effective_by_escrow:
                raise InvariantError(
                    f"托管锁定单 {aw.escrow_ref} 已存在生效裁决书 {effective_by_escrow[aw.escrow_ref]}，严禁重复签发第二份生效裁决",
                    code="DUPLICATE_EFFECTIVE_AWARD",
                )
            effective_by_escrow[aw.escrow_ref] = aw.award_ref
            if not aw.seal_digest:
                raise InvariantError(f"生效裁决书 {aw.award_ref} 缺少防伪签章摘要", code="AWARD_SEAL_MISSING")
            if (
                aw.baseline_verifier_actor_id
                and aw.issuer_reviewer_actor_id
                and aw.baseline_verifier_actor_id == aw.issuer_reviewer_actor_id
            ):
                raise InvariantError(
                    f"裁决书 {aw.award_ref} 违背职责分离：合议核销员与签发复核员不得为同一实名主体",
                    code="AWARD_ISSUER_SOD_VIOLATION",
                )
            case = ctx.get(ArbitrationCase, aw.case_id)
            if case is not None and case.status not in ("AWARD_ISSUED", "ENFORCING", "CLOSED"):
                raise InvariantError(
                    f"生效裁决书 {aw.award_ref} 关联案件 {case.case_id} 处于非终局状态 {case.status}，违背一裁终局不可逆原则",
                    code="FINALITY_VIOLATION",
                )


@cn_arbitration.invariant
def inv_execution_and_ledger_conservation(ctx: ReadContext) -> None:
    """台账受理费非负、时间单调递增、强制执行不超裁决分配额与互斥三方对账结案红线。"""
    fee_net: dict[str, Decimal] = {}
    exec_sum: dict[str, Decimal] = {}
    by_case_ts: dict[str, list[tuple[int, datetime, str]]] = {}

    for lg in ctx.query(ArbitrationLedger):
        if lg.amount <= _ZERO:
            raise InvariantError(f"台账流水 {lg.entry_id} 金额必须大于零", code="LEDGER_AMOUNT_INVALID")
        if lg.entry_type == "FEE_IN":
            fee_net[lg.case_id] = _q2(fee_net.get(lg.case_id, _ZERO) + lg.amount)
        elif lg.entry_type == "FEE_REFUND":
            fee_net[lg.case_id] = _q2(fee_net.get(lg.case_id, _ZERO) - lg.amount)
        elif lg.entry_type in ("EXEC_RELEASE", "EXEC_REFUND"):
            exec_sum[lg.case_id] = _q2(exec_sum.get(lg.case_id, _ZERO) + lg.amount)
        if lg.recorded_at is not None:
            ver_s = str(lg.version_no or "").removeprefix("V")
            if ver_s.isdigit():
                by_case_ts.setdefault(lg.case_id, []).append((int(ver_s), _as_utc(lg.recorded_at), lg.entry_id))

    for cid, bal in fee_net.items():
        if bal < _ZERO:
            raise InvariantError(f"案件 {cid} 仲裁受理费台账净额出现负值 {bal}", code="FEE_LEDGER_NEGATIVE")

    for cid, total_exec in exec_sum.items():
        case = ctx.get(ArbitrationCase, cid)
        if case is not None and total_exec > _q2(case.disputed_escrow_amount):
            raise InvariantError(
                f"案件 {cid} 台账累计强制执行核销总额 {total_exec} 超过托管锁定总额 {case.disputed_escrow_amount}",
                code="LEDGER_EXECUTION_OVERFLOW",
            )

    for cid, entries in by_case_ts.items():
        entries.sort(key=lambda item: item[0])
        for idx in range(1, len(entries)):
            prev_ver, prev_dt, prev_id = entries[idx - 1]
            cur_ver, cur_dt, cur_id = entries[idx]
            if cur_dt < prev_dt:
                raise InvariantError(
                    f"案件 {cid} 台账 {cur_id}(V{cur_ver}) 记账时间早于前置台账 {prev_id}(V{prev_ver})，违背账簿单调时序原则",
                    code="LEDGER_TIMESTAMP_REGRESSION",
                )

    rel_by_award: dict[str, Decimal] = {}
    ref_by_award: dict[str, Decimal] = {}
    rec_rel_by_award: dict[str, Decimal] = {}
    rec_ref_by_award: dict[str, Decimal] = {}

    for inst in ctx.query(ExecutionInstruction):
        if inst.amount <= _ZERO:
            raise InvariantError(f"执行指令 {inst.instruction_id} 金额必须大于零", code="EXEC_AMOUNT_INVALID")
        if inst.status == "RECONCILED":
            if not inst.clearing_receipt_ref or not inst.receipt_digest:
                raise InvariantError(f"已核销执行指令 {inst.instruction_id} 缺少清算行防伪回执凭证", code="EXEC_RECEIPT_MISSING")
            if inst.pusher_actor_id and inst.reconciler_actor_id and inst.pusher_actor_id == inst.reconciler_actor_id:
                raise InvariantError(
                    f"执行指令 {inst.instruction_id} 违背职责分离：指令推送员与回执对账员不得为同一实名主体",
                    code="EXEC_RECON_SOD_VIOLATION",
                )
        if inst.status in ("DISPATCHED", "RECONCILED"):
            if inst.direction == "RELEASE":
                rel_by_award[inst.award_ref] = _q2(rel_by_award.get(inst.award_ref, _ZERO) + inst.amount)
            else:
                ref_by_award[inst.award_ref] = _q2(ref_by_award.get(inst.award_ref, _ZERO) + inst.amount)
        if inst.status == "RECONCILED":
            if inst.direction == "RELEASE":
                rec_rel_by_award[inst.award_ref] = _q2(rec_rel_by_award.get(inst.award_ref, _ZERO) + inst.amount)
            else:
                rec_ref_by_award[inst.award_ref] = _q2(rec_ref_by_award.get(inst.award_ref, _ZERO) + inst.amount)

    for aw in ctx.query(ArbitrationAward):
        if rel_by_award.get(aw.award_ref, _ZERO) > _q2(aw.award_to_payee):
            raise InvariantError(f"裁决书 {aw.award_ref} 累计强制划扣指令额超出判付收款方金额", code="EXEC_RELEASE_OVERFLOW")
        if ref_by_award.get(aw.award_ref, _ZERO) > _q2(aw.refund_to_payer):
            raise InvariantError(f"裁决书 {aw.award_ref} 累计原路退款指令额超出退回付款方金额", code="EXEC_REFUND_OVERFLOW")
        if aw.status == "CLOSED":
            if rec_rel_by_award.get(aw.award_ref, _ZERO) != _q2(aw.award_to_payee) or rec_ref_by_award.get(
                aw.award_ref, _ZERO
            ) != _q2(aw.refund_to_payer):
                raise InvariantError(
                    f"裁决书 {aw.award_ref} 尚未完成全额回执三方对账，严禁提前或减额结案",
                    code="PREMATURE_CLOSURE_FORBIDDEN",
                )


@cn_arbitration.invariant
def inv_deliberation_secrecy_and_operator_display(ctx: ReadContext) -> None:
    """合议秘密评议全链路脱敏与经办人中文实名留痕红线：严禁已核销表决待办残留明文秘密评议或写入英文机器前缀。"""
    for dwi in ctx.query(ArbDeliberationWorkItem):
        if dwi.signed_off and isinstance(dwi.result_payload, dict):
            for key in ("deliberation_secret_notes", "support_majority", "award_to_payee", "refund_to_payer"):
                val = dwi.result_payload.get(key)
                if val not in (None, "", "***"):
                    raise InvariantError(
                        f"合议签认待办 {dwi.item_id} 核销后回执仍残留明文秘密评议或少数意见明细，违反商事仲裁保密底线",
                        code="DELIBERATION_SECRET_LEAK_BLOCKED",
                    )
    for vote in ctx.query(DeliberationVote):
        if vote.verified_by_actor_id and _has_machine_actor_prefix(vote.verified_by_actor_id):
            raise InvariantError(
                f"表决记录 {vote.vote_id} 核销记录人严禁落盘机器英文标识",
                code="OPERATOR_MACHINE_PREFIX_FORBIDDEN",
            )
    for aw in ctx.query(ArbitrationAward):
        for op_val in (aw.baseline_verifier_actor_id, aw.issuer_reviewer_actor_id):
            if op_val and _has_machine_actor_prefix(op_val):
                raise InvariantError(
                    f"裁决书 {aw.award_ref} 复核签发经办人严禁落盘机器英文标识",
                    code="OPERATOR_MACHINE_PREFIX_FORBIDDEN",
                )
    for inst in ctx.query(ExecutionInstruction):
        for op_val in (inst.pusher_actor_id, inst.reconciler_actor_id):
            if op_val and _has_machine_actor_prefix(op_val):
                raise InvariantError(
                    f"执行指令 {inst.instruction_id} 经办复核人严禁落盘机器英文标识",
                    code="OPERATOR_MACHINE_PREFIX_FORBIDDEN",
                )


# =====================================================================
# 6. 内部治理岗位（一线经办与二道防线仲裁监督严格职责分离）
# =====================================================================
@cn_arbitration.role
class IntakeRole(Role):
    """仲裁立案受理岗：负责仲裁规则版本维护、当事人主体存续核验、立案受理、缴费记账与裁决前撤案。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "ArbitrationService.create_rule_policy",
        "ArbitrationService.update_rule_policy",
        "ArbitrationService.publish_rule_policy",
        "ArbitrationService.retire_rule_policy",
        "ArbitrationService.file_arbitration_case",
        "ArbitrationService.verify_parties_standing",
        "ArbitrationService.confirm_fee_and_accept_case",
        "ArbitrationService.reject_arbitration_case",
        "ArbitrationService.withdraw_case",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "SecretariatRole",
        "SupervisionRole",
        "AttestationRegistryProtocol",
        "LitigantTerminal",
    )

    @sop(trigger="仲裁立案受理与规则维护操作指引")
    def guide(self) -> str:
        """1）发布生效仲裁规则并锁定普通合议庭争议金额阈值；2）立案前通过主体资质核验接口核查申请人与被申请人存续状态，排除同一托管锁定单重复立案；3）按本金与附随主张合计判定适用简易独任或普通3人合议庭，严禁拆单规避；4）核对受理费缴费回单入账后正式立案，严禁介入组庭、合议表决或裁决签发。"""
        return "严格核验当事人存续资格、防重复立案及程序阈值后办理立案受理。"


@cn_arbitration.role
class SecretariatRole(Role):
    """案件秘书与组庭管理岗：负责实名组庭、定向派发回避与合议签认待办、证据封存、开庭记录与裁决拟稿。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "ArbitrationService.begin_tribunal_formation",
        "ArbitrationService.designate_arbitrator",
        "ArbitrationService.dispatch_recusal_declaration",
        "ArbitrationService.mark_seat_declined",
        "ArbitrationService.replace_arbitrator",
        "ArbitrationService.seal_evidence",
        "ArbitrationService.return_defective_evidence",
        "ArbitrationService.open_hearing",
        "ArbitrationService.approve_deadline_extension",
        "ArbitrationService.dispatch_deliberation_vote",
        "ArbitrationService.record_deliberation_vote",
        "ArbitrationService.draft_final_award",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "SupervisionRole",
        "TribunalIssuanceRole",
        "ArbitratorTerminal",
        "LitigantTerminal",
    )

    @sop(trigger="案件秘书与组庭审理操作指引")
    def guide(self) -> str:
        """1）按简易1人或普通3人单数指定仲裁员并绑定唯一外部实名终端账号，严禁一人分饰多席；2）向每位仲裁员本人定向派发回避自查声明待办，严禁跨人代签；3）遇拒单或回避退席及时替补改派并重新开庭；4）封存交割凭证与检验报告，组织开庭与全员实名合议表决签认，核验过半数分配基准后拟稿裁决书移交签发复核岗。"""
        return "规范组织实名组庭、回避派单、证据封存、开庭质证与合议表决核销。"


@cn_arbitration.role
class TribunalIssuanceRole(Role):
    """开庭与裁决审核签发岗：独立复核锁定合议基准、最新托管余额守恒与全员签认，签发不可逆终局裁决书。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "ArbitrationService.refresh_escrow_balance",
        "ArbitrationService.void_draft_award",
        "ArbitrationService.issue_final_award",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "ExecutionRole",
        "SupervisionRole",
        "LitigantTerminal",
    )

    @sop(trigger="裁决审核复核与终局签发操作指引")
    def guide(self) -> str:
        """1）独立于合议表决核销员履行复核职责，严禁同一实名主体既核销表决又签发裁决；2）签发前核对托管锁定单最新可分配余额，如有部分释放先刷新余额并作废旧拟稿退回重评；3）核验判付收款方与退回付款方之和零分误差等于托管锁定总额、且同一托管单无重复生效裁决后签发生效，一经签发永久不可撤销修改。"""
        return "独立复核资金守恒、全员实名签认与唯一性后签发一裁终局裁决书。"


@cn_arbitration.role
class ExecutionRole(Role):
    """裁决执行与归档岗：凭生效裁决书向担保托管清算行幂等推送强制划扣/退款指令，待独立对账核销后结案归档。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "ArbitrationService.push_execution_instruction",
        "ArbitrationService.record_execution_failure",
        "ArbitrationService.retry_execution_instruction",
        "ArbitrationService.close_arbitration_case",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "SupervisionRole",
        "ClearingHouseProtocol",
        "LitigantTerminal",
    )

    @sop(trigger="终局裁决强制执行与归档操作指引")
    def guide(self) -> str:
        """1）仅凭已生效终局裁决书向担保托管清算行发起强制划扣或原路退款指令，严禁修改裁决分配额或受理减额结案；2）推送遇余额不足或超时失败时仅允许按原幂等键重推，严禁新键重发导致双倍退款；3）执行回执交由二道防线仲裁监督岗独立三方对账，全部指令核销守恒后方可办理结案归档。"""
        return "严格依生效裁决书幂等推送托管执行指令并在三方对账闭合后结案。"


@cn_arbitration.role
class SupervisionRole(Role):
    """仲裁监督与回避审查岗：二道防线独立监督岗，负责回避回执核销、利害关系退席查处、程序暂停与执行回执独立对账。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "ArbitrationService.apply_recusal_receipt",
        "ArbitrationService.disqualify_arbitrator",
        "ArbitrationService.suspend_case_for_review",
        "ArbitrationService.resume_suspended_case",
        "ArbitrationService.reconcile_execution_receipt",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = (
        "IntakeRole",
        "SecretariatRole",
        "TribunalIssuanceRole",
        "ExecutionRole",
        "AttestationRegistryProtocol",
        "ClearingHouseProtocol",
    )

    @sop(trigger="二道防线仲裁监督与回避审查操作指引")
    def guide(self) -> str:
        """与立案受理、组庭秘书、裁决签发及指令推送严格职责分离：1）独立核验仲裁员本人实名终端签报的回避声明回执，拦截跨人代签，命中利害关系立即退席剥夺表决权并作废已投意见；2）受理签发前回避异议立即冻结程序并责令替补重审；3）独立核验担保托管清算行防伪执行回执与金额守恒，完成三方对账核销。"""
        return "独立履行回避审查、利益冲突查处与清算执行回执三方对账监督职责。"


# =====================================================================
# 7. 核心商事仲裁受控业务服务（全中文表单与 Ref.where 智能筛选）
# =====================================================================
@cn_arbitration.service
class ArbitrationService(Service):
    """商事仲裁核心业务服务：覆盖规则发布、立案、组庭、合议、终局裁决与强制执行全生命周期。"""

    # ---------- 规则治理域 ----------
    @op(readonly=False, roles=("IntakeRole", "admin"))
    def create_rule_policy(
        self,
        tx: TxContext,
        *,
        name: Annotated[str, field(default="商事仲裁与托管争议裁决规则", description="仲裁规则名称")] = "商事仲裁与托管争议裁决规则",
        ordinary_threshold: Annotated[Decimal, field(default=Decimal("5000000.00"), description="普通合议庭争议金额阈值（元）")] = Decimal("5000000.00"),
        ordinary_panel_size: Annotated[int, field(default=3, description="普通程序合议庭人数（3人及以上单数）")] = 3,
        recusal_deadline_days: Annotated[int, field(default=5, description="回避声明提交期限（日）")] = 5,
        fee_rate: Annotated[Decimal, field(default=Decimal("0.0100"), description="仲裁受理费费率（如0.01）")] = Decimal("0.0100"),
    ) -> dict[str, Any]:
        """起草仲裁规则参数：初始化简易独任与普通单数合议庭门槛。"""
        clean_name = name.strip()
        if not clean_name:
            raise InvariantError("仲裁规则名称不能为空", code="POLICY_NAME_REQUIRED")
        pol = ArbitrationRulePolicy(
            policy_id=tx.generate_id(ArbitrationRulePolicy),
            name=clean_name,
            ordinary_threshold=_q2(ordinary_threshold),
            summary_panel_size=1,
            ordinary_panel_size=ordinary_panel_size,
            recusal_deadline_days=recusal_deadline_days,
            fee_rate=_q4(fee_rate),
            version_no="V1",
        )
        tx.add(pol)
        return {"policy_id": pol.policy_id, "name": pol.name, "status": pol.status}

    @op(readonly=False, roles=("IntakeRole", "admin"))
    def update_rule_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ArbitrationRulePolicy, status="DRAFT"), field(description="草稿状态的仲裁规则")],
        ordinary_threshold: Annotated[Decimal, field(description="普通合议庭争议金额阈值（元）")],
        ordinary_panel_size: Annotated[int, field(description="普通程序合议庭人数（3人及以上单数）")],
        fee_rate: Annotated[Decimal | None, field(default=None, description="仲裁受理费费率（留空不变）")] = None,
    ) -> dict[str, Any]:
        """修订草稿仲裁规则：生效或废止后参数永久锁定防溯及既往。"""
        pol = tx.require(ArbitrationRulePolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("仲裁规则生效或废止后参数已永久锁定，严禁篡改", code="POLICY_LOCKED")
        pol.ordinary_threshold = _q2(ordinary_threshold)
        pol.ordinary_panel_size = ordinary_panel_size
        if fee_rate is not None:
            pol.fee_rate = _q4(fee_rate)
        pol.version_no = _next_version_no(pol.version_no)
        return {
            "policy_id": pol.policy_id,
            "ordinary_threshold": str(pol.ordinary_threshold),
            "ordinary_panel_size": pol.ordinary_panel_size,
            "version_no": pol.version_no,
        }

    @op(readonly=False, roles=("IntakeRole", "admin"))
    def publish_rule_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ArbitrationRulePolicy, status="DRAFT"), field(description="待发布的草稿仲裁规则")],
    ) -> dict[str, Any]:
        """发布仲裁规则生效：锁定阈值参数供新受理争议适用。"""
        pol = tx.require(ArbitrationRulePolicy, policy_id)
        if pol.status != "DRAFT":
            raise InvariantError("仅草稿状态的仲裁规则可发布生效", code="POLICY_NOT_DRAFT")
        pol.status = "EFFECTIVE"
        pol.effective_from = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    @op(readonly=False, roles=("IntakeRole", "admin"), requires_confirm=True)
    def retire_rule_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ArbitrationRulePolicy, status="EFFECTIVE"), field(description="待废止的生效仲裁规则")],
    ) -> dict[str, Any]:
        """废止生效仲裁规则：停止新立案继续引用该旧版规则。"""
        pol = tx.require(ArbitrationRulePolicy, policy_id)
        if pol.status != "EFFECTIVE":
            raise InvariantError("仅生效中的仲裁规则可执行废止", code="POLICY_NOT_EFFECTIVE")
        pol.status = "RETIRED"
        pol.retired_at = _as_utc(tx.now)
        return {"policy_id": pol.policy_id, "status": pol.status}

    # ---------- 申请登记与立案受理域 ----------
    @op(readonly=False, roles=("IntakeRole", "admin"))
    def file_arbitration_case(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(ArbitrationRulePolicy, status="EFFECTIVE"), field(description="适用的生效仲裁规则")],
        escrow_ref: Annotated[str, field(description="关联担保托管单号")],
        commitment_ref: Annotated[str, field(description="关联商业承诺单号")],
        arbitration_clause_ref: Annotated[str, field(description="有效仲裁协议或合同条款编号")],
        claimant_org: Annotated[str, field(description="申请人企业名称")],
        claimant_uscc: Annotated[str, field(description="申请人统一社会信用代码")],
        respondent_org: Annotated[str, field(description="被申请人企业名称")],
        respondent_uscc: Annotated[str, field(description="被申请人统一社会信用代码")],
        payer_org: Annotated[str, field(description="托管付款方机构名称")],
        payee_org: Annotated[str, field(description="托管收款方机构名称")],
        disputed_escrow_amount: Annotated[Decimal, field(description="争议托管锁定总额（元）")],
        principal_amount: Annotated[Decimal | None, field(default=None, description="争议本金金额（元，留空同托管总额）")] = None,
        ancillary_amount: Annotated[Decimal, field(default=_ZERO, description="违约金利息等附随主张金额（元）")] = _ZERO,
        requested_procedure: Annotated[
            Literal["按争议金额自动判定", "简易程序（独任1人）", "普通程序（合议庭3人）"],
            field(default="按争议金额自动判定", description="申请适用程序"),
        ] = "按争议金额自动判定",
        claimant_contact_secret: Annotated[str, field(default="", description="申请人敏感联系方式（强制脱敏保密）")] = "",
        respondent_contact_secret: Annotated[str, field(default="", description="被申请人敏感联系方式（强制脱敏保密）")] = "",
    ) -> dict[str, Any]:
        """登记仲裁申请立案：校验防重托管单号与合并附随主张后判定法定程序。"""
        pol = tx.require(ArbitrationRulePolicy, policy_id)
        if pol.status != "EFFECTIVE":
            raise InvariantError("所选仲裁规则未生效或已废止，无法用于立案登记", code="POLICY_NOT_EFFECTIVE")
        escrow = escrow_ref.strip()
        commit = commitment_ref.strip()
        clause = arbitration_clause_ref.strip()
        c_org = claimant_org.strip()
        r_org = respondent_org.strip()
        c_uscc = claimant_uscc.strip().upper()
        r_uscc = respondent_uscc.strip().upper()
        payer = payer_org.strip()
        payee = payee_org.strip()
        if not all([escrow, commit, clause, c_org, r_org, c_uscc, r_uscc, payer, payee]):
            raise InvariantError("托管单号、承诺号、仲裁协议、双方主体名称及信用代码均为必填项", code="FILING_INPUT_REQUIRED")
        if c_org == r_org or c_uscc == r_uscc:
            raise InvariantError("申请人与被申请人不得为同一市场主体", code="SAME_PARTY_DISPUTE_FORBIDDEN")

        # 同一托管锁定单号防重复立案与防重复裁决硬拦截
        existing_cases = [
            c
            for c in tx.query(ArbitrationCase, escrow_ref=escrow)
            if c.status not in ("REJECTED", "WITHDRAWN")
        ]
        if existing_cases:
            raise InvariantError(
                f"托管锁定单「{escrow}」已存在在审或已裁决案件 {existing_cases[0].case_id}，严禁重复立案或重复扣划",
                code="DUPLICATE_ESCROW_FILING",
            )
        existing_awards = [
            a
            for a in tx.query(ArbitrationAward, escrow_ref=escrow)
            if a.status in ("EFFECTIVE", "ENFORCING", "CLOSED")
        ]
        if existing_awards:
            raise InvariantError(
                f"托管锁定单「{escrow}」已存在生效裁决书 {existing_awards[0].award_ref}，严禁二次立案分配",
                code="DUPLICATE_EFFECTIVE_AWARD",
            )

        esc_amt = _q2(disputed_escrow_amount)
        if esc_amt <= _ZERO:
            raise InvariantError("争议托管锁定总额必须大于零", code="DISPUTED_AMOUNT_INVALID")
        prin_amt = _q2(principal_amount) if principal_amount is not None else esc_amt
        anc_amt = _q2(ancillary_amount)
        if prin_amt < _ZERO or anc_amt < _ZERO:
            raise InvariantError("争议本金与附随主张金额不得为负数", code="CASE_AMOUNT_NEGATIVE")

        # 争议金额须合并计算本金、违约金及其他附随主张，严禁拆单规避普通程序 3 人合议庭阈值
        total_claim = max(esc_amt, _q2(prin_amt + anc_amt))
        raw_req_proc = str(requested_procedure or "").strip()
        req_proc = _REQUESTED_PROCEDURE_MAP.get(raw_req_proc, _REQUESTED_PROCEDURE_MAP.get(raw_req_proc.upper(), "AUTO"))
        if total_claim > pol.ordinary_threshold:
            if req_proc == "SUMMARY":
                raise InvariantError(
                    f"合计争议金额 {total_claim} 元超过普通程序法定阈值 {pol.ordinary_threshold} 元，严禁拆单或另案保留附随主张以规避 3 人合议庭",
                    code="ORDINARY_THRESHOLD_EVASION",
                )
            proc = "ORDINARY"
        elif req_proc == "SUMMARY":
            proc = "SUMMARY"
        elif req_proc == "ORDINARY":
            proc = "ORDINARY"
        else:
            proc = "SUMMARY" if total_claim <= pol.ordinary_threshold else "ORDINARY"

        req_arbs = pol.summary_panel_size if proc == "SUMMARY" else pol.ordinary_panel_size
        fee_due = _q2(max(Decimal("1000.00"), total_claim * pol.fee_rate))

        case = ArbitrationCase(
            case_id=tx.generate_id(ArbitrationCase),
            policy_id=pol.policy_id,
            escrow_ref=escrow,
            commitment_ref=commit,
            arbitration_clause_ref=clause,
            claimant_org=c_org,
            claimant_uscc=c_uscc,
            claimant_contact_secret=claimant_contact_secret.strip() or None,
            respondent_org=r_org,
            respondent_uscc=r_uscc,
            respondent_contact_secret=respondent_contact_secret.strip() or None,
            payer_org=payer,
            payee_org=payee,
            principal_amount=prin_amt,
            ancillary_amount=anc_amt,
            disputed_escrow_amount=esc_amt,
            procedure_type=proc,
            required_arbitrators=req_arbs,
            fee_due=fee_due,
            created_at=_as_utc(tx.now),
        )
        tx.add(case)
        return {
            "case_id": case.case_id,
            "escrow_ref": case.escrow_ref,
            "procedure_type": _PROCEDURE_LABELS.get(case.procedure_type, case.procedure_type),
            "required_arbitrators": case.required_arbitrators,
            "fee_due": str(case.fee_due),
            "status": case.status,
        }

    @op(readonly=False, roles=("IntakeRole", "admin"))
    def verify_parties_standing(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="FILED"), field(description="待审查的仲裁案件")],
        claimant_active: Annotated[bool, field(description="工商核验申请人主体是否存续有效")],
        respondent_active: Annotated[bool, field(description="工商核验被申请人主体是否存续有效")],
        standing_note: Annotated[str, field(default="已通过标准主体资格核验协议查明双方主体均处于存续状态", description="工商主体存续核验结论")] = "已通过标准主体资格核验协议查明双方主体均处于存续状态",
    ) -> dict[str, Any]:
        """登记双方主体资格核验结论：核查申请人与被申请人存续状态。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "FILED":
            raise InvariantError("仅已申请待审查阶段允许登记立案前主体存续核验结果", code="STANDING_STAGE_INVALID")
        if not claimant_active or not respondent_active:
            raise InvariantError(
                "申请人或被申请人主体资格非存续状态（未登记、已吊销或已注销），不满足仲裁立案主体资格要求",
                code="PARTY_STANDING_INACTIVE",
            )
        case.claimant_standing_verified = True
        case.respondent_standing_verified = True
        case.standing_verify_note = standing_note.strip()
        return {
            "case_id": case.case_id,
            "claimant_standing_verified": True,
            "respondent_standing_verified": True,
            "standing_verify_note": case.standing_verify_note,
        }

    @op(readonly=False, roles=("IntakeRole", "admin"))
    def confirm_fee_and_accept_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="FILED"), field(description="待审查立案的仲裁案件")],
        fee_paid: Annotated[Decimal, field(description="实缴仲裁受理费金额（元）")],
        fee_receipt_no: Annotated[str, field(description="受理费缴费银行回单号")],
    ) -> dict[str, Any]:
        """确认缴费并正式立案受理：强制核验双方主体存续与足额唯一回单。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "FILED":
            raise InvariantError("仅已申请待审查状态的案件可办理立案受理", code="ACCEPT_STAGE_INVALID")
        if not (case.claimant_standing_verified and case.respondent_standing_verified):
            raise InvariantError("尚未完成申请人与被申请人主体资格存续核验，严禁立案受理", code="STANDING_NOT_VERIFIED")
        receipt = fee_receipt_no.strip()
        if not receipt:
            raise InvariantError("必须填写唯一受理费缴费回单号，严禁无凭证立案", code="FEE_RECEIPT_REQUIRED")
        if tx.query(ArbitrationCase, fee_receipt_no=receipt):
            raise InvariantError(f"受理费回单号「{receipt}」已用于其他案件，严禁重复核销", code="DUPLICATE_FEE_RECEIPT")
        paid = _q2(fee_paid)
        if paid < case.fee_due:
            raise InvariantError(
                f"实缴受理费 {paid} 元低于本案应缴标准 {case.fee_due} 元，不予立案",
                code="FEE_INSUFFICIENT",
            )
        case.fee_paid = paid
        case.fee_receipt_no = receipt
        case.status = "ACCEPTED"
        _append_ledger_entry(
            tx,
            case,
            entry_type="FEE_IN",
            amount=paid,
            voucher_ref=receipt,
            note=f"案件 {case.case_id} 实收仲裁受理费并正式立案受理",
        )
        return {"case_id": case.case_id, "fee_paid": str(case.fee_paid), "status": case.status}

    @op(readonly=False, roles=("IntakeRole", "admin"))
    def reject_arbitration_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="FILED"), field(description="待审查的仲裁案件")],
        reason: Annotated[str, field(default="仲裁协议无效或主体资格不符合法定受理条件", description="不予受理法定理由")] = "仲裁协议无效或主体资格不符合法定受理条件",
    ) -> dict[str, Any]:
        """作出不予受理决定：驳回不符合法定立案条件的仲裁申请。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "FILED":
            raise InvariantError("仅已申请待审查状态的案件可作出不予受理决定", code="REJECT_STAGE_INVALID")
        if not reason.strip():
            raise InvariantError("不予受理必须注明法定理由", code="REJECT_REASON_REQUIRED")
        case.termination_reason = reason.strip()
        case.status = "REJECTED"
        return {
            "case_id": case.case_id,
            "案件状态": ArbitrationCase.__state_labels__.get(case.status, case.status),
        }

    @op(readonly=False, roles=("IntakeRole", "admin"), requires_confirm=True)
    def withdraw_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[
            Ref.where(ArbitrationCase, status__in=("FILED", "ACCEPTED", "PANEL_FORMING", "HEARING", "DELIBERATING", "SUSPENDED")),
            field(description="裁决签发前申请撤案的案件"),
        ],
        reason: Annotated[str, field(default="双方达成书面和解或申请人撤回仲裁申请", description="撤案依据说明")] = "双方达成书面和解或申请人撤回仲裁申请",
        refund_fee_amount: Annotated[Decimal, field(default=_ZERO, description="按规定退还受理费金额（元）")] = _ZERO,
        refund_voucher_ref: Annotated[str, field(default="", description="退费决定文书编号")] = "",
    ) -> dict[str, Any]:
        """裁决前撤案终结：仅终局裁决签发前可撤案，已生效裁决永久不可撤销。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status in ("AWARD_ISSUED", "ENFORCING", "CLOSED"):
            raise InvariantError(
                "一裁终局裁决书已签发生效，永久锁定不可撤销或撤案，仅能依法推进强制执行",
                code="FINAL_AWARD_IRREVERSIBLE",
            )
        if case.status in ("REJECTED", "WITHDRAWN"):
            raise InvariantError("案件已终结，无法重复撤案", code="CASE_ALREADY_TERMINAL")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("撤案终结必须填写书面撤案依据", code="WITHDRAW_REASON_REQUIRED")
        refund = _q2(refund_fee_amount)
        if refund < _ZERO or refund > case.fee_paid:
            raise InvariantError("退还受理费金额不得为负且不得超过实缴受理费总额", code="FEE_REFUND_OVERFLOW")
        if refund > _ZERO:
            voucher = refund_voucher_ref.strip() or f"WDR-{case.case_id}"
            _append_ledger_entry(
                tx,
                case,
                entry_type="FEE_REFUND",
                amount=refund,
                voucher_ref=voucher,
                note=f"撤案退还仲裁受理费：{clean_reason}",
            )
        _void_draft_awards_and_open_delib_items(tx, case.case_id, f"案件撤案终结：{clean_reason}")
        for wi in tx.query(ArbRecusalWorkItem, case_id=case.case_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = f"案件撤案终结：{clean_reason}"
        case.termination_reason = clean_reason
        case.status = "WITHDRAWN"
        return {"case_id": case.case_id, "退还受理费金额（元）": str(refund), "status": case.status}

    # ---------- 实名组庭、回避核查与替补改派域 ----------
    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def begin_tribunal_formation(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="ACCEPTED"), field(description="已立案待组庭案件")],
    ) -> dict[str, Any]:
        """启动仲裁庭组庭程序：转入实名指定仲裁员与回避审查阶段。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "ACCEPTED":
            raise InvariantError("仅已立案待组庭状态的案件可启动组庭程序", code="FORMATION_STAGE_INVALID")
        case.status = "PANEL_FORMING"
        return {
            "case_id": case.case_id,
            "procedure_type": _PROCEDURE_LABELS.get(case.procedure_type, case.procedure_type),
            "required_arbitrators": case.required_arbitrators,
            "status": case.status,
        }

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def designate_arbitrator(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="组庭或暂停补抽中的仲裁案件")],
        seat_role: Annotated[
            str,
            field(
                choices=("SOLE", "PRESIDING", "CO_ARBITRATOR"),
                choice_labels=_SEAT_ROLE_LABELS,
                description="仲裁庭席位职责",
            ),
        ],
        arbitrator_name: Annotated[str, field(description="仲裁员真实中文姓名")],
        arbitrator_actor_id: Annotated[str, field(description="仲裁员本人实名终端")],
        selection_source: Annotated[str, field(default="机构指定", description="选定或指定来源")] = "机构指定",
        conflict_checked: Annotated[bool, field(default=True, description="利益冲突核查库实时核验是否无关联")] = True,
    ) -> dict[str, Any]:
        """实名指定组庭仲裁员：强制核验冲突库、单数席位结构与唯一外部实名账号。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status not in ("PANEL_FORMING", "SUSPENDED"):
            raise InvariantError("仅组庭审查中或暂停补抽阶段允许指定仲裁员", code="DESIGNATE_STAGE_INVALID")
        if not conflict_checked:
            raise InvariantError(
                "候选仲裁员命中利益冲突或未通过关联关系核查库实时核验，严禁进入仲裁庭",
                code="CONFLICT_CHECK_FAILED",
            )
        name = arbitrator_name.strip()
        if not name:
            raise InvariantError("仲裁员姓名不能为空", code="ARBITRATOR_NAME_REQUIRED")
        role_code = seat_role.strip().upper()
        if case.required_arbitrators == 1 and role_code != "SOLE":
            raise InvariantError("简易程序 1 人独任庭仅允许指定独任仲裁员席位", code="SOLE_ROLE_MISMATCH")
        if case.required_arbitrators > 1 and role_code == "SOLE":
            raise InvariantError("普通程序 3 人合议庭必须指定 1 名首席仲裁员与 2 名合议庭仲裁员", code="ORDINARY_ROLE_MISMATCH")
        live_seats = [
            s
            for s in tx.query(TribunalSeat, case_id=case.case_id)
            if s.status in ("DESIGNATED", "ACTIVE")
        ]
        if len(live_seats) >= case.required_arbitrators:
            raise InvariantError(
                f"本案席位已满法定单数 {case.required_arbitrators} 人，如需更换请先登记退席并执行替补改派",
                code="TRIBUNAL_SEAT_FULL",
            )
        if role_code == "PRESIDING" and any(s.seat_role == "PRESIDING" for s in live_seats):
            raise InvariantError("本案合议庭已存在首席仲裁员席位，严禁重复设立首席", code="DUPLICATE_PRESIDING")
        if role_code == "CO_ARBITRATOR":
            max_co = case.required_arbitrators - 1
            if sum(1 for s in live_seats if s.seat_role == "CO_ARBITRATOR") >= max_co:
                raise InvariantError("普通合议庭需保留 1 席首席仲裁员，普通席位已满", code="PRESIDING_SLOT_REQUIRED")

        bound_actor = _validate_arbitrator_actor_binding(tx, case.case_id, name, arbitrator_actor_id)
        seat = TribunalSeat(
            seat_id=tx.generate_id(TribunalSeat),
            case_id=case.case_id,
            seat_role=role_code,
            arbitrator_name=name,
            arbitrator_actor_id=bound_actor,
            selection_source=selection_source.strip() or "机构指定",
            conflict_checked=True,
            recusal_cleared=False,
            note="已通过利益冲突核查库初核并实名指定入席，待本人提交回避自查声明",
            assigned_at=_as_utc(tx.now),
        )
        tx.add(seat)
        return {
            "seat_id": seat.seat_id,
            "seat_role": _SEAT_ROLE_LABELS.get(seat.seat_role, seat.seat_role),
            "arbitrator_name": seat.arbitrator_name,
            "arbitrator_actor_id": ARBITRATOR_ACTOR_LABELS.get(seat.arbitrator_actor_id, seat.arbitrator_name),
            "status": seat.status,
        }

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def dispatch_recusal_declaration(
        self,
        tx: TxContext,
        *,
        seat_id: Annotated[Ref.where(TribunalSeat, status="DESIGNATED"), field(description="待提交回避声明的仲裁席位")],
        arbitrator_actor_id: Annotated[str, field(description="仲裁员本人实名终端")],
    ) -> dict[str, Any]:
        """定向派发实名回避声明：严禁跨人指派给其他仲裁员代签。"""
        seat = tx.require(TribunalSeat, seat_id)
        if seat.status != "DESIGNATED":
            raise InvariantError("仅已指定待回避声明状态的席位可派发回避声明待办", code="SEAT_NOT_DESIGNATED")
        case = tx.require(ArbitrationCase, seat.case_id)
        if case.status not in ("PANEL_FORMING", "SUSPENDED"):
            raise InvariantError("当前案件阶段不允许派发回避自查声明", code="RECUSAL_STAGE_INVALID")
        assignee = arbitrator_actor_id.strip()
        if not assignee or assignee != seat.arbitrator_actor_id:
            raise InvariantError(
                f"回避声明必须定向派发给仲裁员「{seat.arbitrator_name}」本人实名终端账号，严禁跨人指派代签",
                code="ARBITRATOR_ACTOR_MISMATCH",
            )
        existing = [
            w
            for w in tx.query(ArbRecusalWorkItem, seat_id=seat.seat_id)
            if w.status in ("OPEN", "IN_PROGRESS", "COMPLETED")
        ]
        if existing:
            raise InvariantError(f"席位 {seat.seat_id} 已存在有效回避声明待办，请勿重复派发", code="DUPLICATE_RECUSAL_WORKITEM")
        wi = ArbRecusalWorkItem(
            item_id=tx.generate_id(ArbRecusalWorkItem),
            case_id=case.case_id,
            seat_id=seat.seat_id,
            arbitrator_name=seat.arbitrator_name,
            case_title=f"{case.claimant_org}诉{case.respondent_org}托管争议",
            escrow_ref=case.escrow_ref,
            from_role=tx.actor.role,
            to_target="ArbitratorTerminal",
            reply_role="SupervisionRole",
            assignee_actor_id=assignee,
            operation="declare_recusal",
            summary=f"【实名回避声明】案件 {case.case_id}（托管单 {case.escrow_ref}）· 请仲裁员「{seat.arbitrator_name}」本人签报",
            payload={
                "仲裁案件编号": case.case_id,
                "关联托管单号": case.escrow_ref,
                "申请人企业": case.claimant_org,
                "被申请人企业": case.respondent_org,
                "席位编号": seat.seat_id,
                "仲裁员姓名": seat.arbitrator_name,
                "席位职责": _SEAT_ROLE_LABELS.get(seat.seat_role, seat.seat_role),
            },
        )
        tx.add(wi)
        return {"item_id": wi.item_id, "seat_id": seat.seat_id, "仲裁员姓名": seat.arbitrator_name}

    @op(readonly=False, roles=("SupervisionRole", "admin"))
    def apply_recusal_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[
            Ref.where(ArbRecusalWorkItem, status__in=("COMPLETED", "REJECTED")),
            field(description="已办结的仲裁员回避声明待办"),
        ],
    ) -> dict[str, Any]:
        """核销仲裁员回避声明回执：拦截跨人代签，命中利害关系立即退席并作废已投意见。"""
        wi = tx.require(ArbRecusalWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("仲裁员回避声明尚未办结，无法核销回执", code="RECUSAL_NOT_COMPLETED")
        seat = tx.require(TribunalSeat, wi.seat_id)
        expected_actor = seat.arbitrator_actor_id or wi.assignee_actor_id
        if wi.claimed_by and expected_actor and wi.claimed_by != expected_actor:
            raise InvariantError(
                f"回避声明实际签报人与仲裁员「{seat.arbitrator_name}」本人实名终端账号不一致，严禁核销跨人代签回执",
                code="ARBITRATOR_SIGNER_MISMATCH",
            )
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        hit = wi.status == "REJECTED" or bool(res.get("conflict_hit", False)) or not bool(res.get("declared_clear", True))
        if hit:
            wi.declared_clear = False
            wi.conflict_hit = True
            wi.declaration_note = str(
                res.get("declaration_note") or wi.resolution or "仲裁员申报命中利害关系或拒签声明，立即退席剥夺审理表决权"
            )
            seat.recusal_cleared = False
            if seat.status in ("DESIGNATED", "ACTIVE"):
                seat.status = "RECUSED"
            seat.note = f"【利害回避退席】{wi.declaration_note}"
            self._strip_seat_voting_rights(tx, seat, f"仲裁员「{seat.arbitrator_name}」回避退席：{wi.declaration_note}")
        else:
            wi.declared_clear = True
            wi.conflict_hit = False
            wi.declaration_note = str(res.get("declaration_note") or wi.resolution or "经本人实名签报无利害关系，核销通过")
            seat.recusal_cleared = True
            if seat.status == "DESIGNATED":
                seat.status = "ACTIVE"
            seat.note = f"【回避审查通过】{wi.declaration_note}"
        return {
            "item_id": wi.item_id,
            "seat_id": seat.seat_id,
            "declared_clear": wi.declared_clear,
            "conflict_hit": wi.conflict_hit,
            "席位当前状态": TribunalSeat.__state_labels__.get(seat.status, seat.status),
        }

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def mark_seat_declined(
        self,
        tx: TxContext,
        *,
        seat_id: Annotated[Ref.where(TribunalSeat, status="DESIGNATED"), field(description="超期未回应或拒单的仲裁席位")],
        reason: Annotated[str, field(default="逾期未提交本人实名回避声明，依法视为拒绝接受选定", description="拒单或超期留痕原因")] = "逾期未提交本人实名回避声明，依法视为拒绝接受选定",
    ) -> dict[str, Any]:
        """登记仲裁员拒单或超期：终止原席位待替补改派。"""
        seat = tx.require(TribunalSeat, seat_id)
        if seat.status != "DESIGNATED":
            raise InvariantError("仅已指定待回避声明状态的席位可登记拒单或超期", code="DECLINE_STAGE_INVALID")
        if not reason.strip():
            raise InvariantError("登记仲裁员拒单必须填写说明", code="DECLINE_REASON_REQUIRED")
        seat.status = "DECLINED"
        seat.note = f"【拒单/超期】{reason.strip()}"
        for wi in tx.query(ArbRecusalWorkItem, seat_id=seat.seat_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "CANCELLED"
                wi.resolution = seat.note
        return {"seat_id": seat.seat_id, "status": seat.status}

    @op(readonly=False, roles=("SupervisionRole", "admin"), requires_confirm=True)
    def disqualify_arbitrator(
        self,
        tx: TxContext,
        *,
        seat_id: Annotated[Ref[TribunalSeat], field(description="查实存在利害冲突的仲裁席位")],
        evidence_note: Annotated[str, field(description="利害关系核查实据说明")],
    ) -> dict[str, Any]:
        """查实利害冲突强制退席：剥夺表决权、作废已投意见与草稿并暂停程序。"""
        seat = tx.require(TribunalSeat, seat_id)
        note = evidence_note.strip()
        if not note:
            raise InvariantError("强制仲裁员回避退席必须写明利益冲突核查实据", code="DISQUALIFY_EVIDENCE_REQUIRED")
        case = tx.require(ArbitrationCase, seat.case_id)
        if case.status in ("AWARD_ISSUED", "ENFORCING", "CLOSED"):
            raise InvariantError("一裁终局裁决书已签发生效，无法再对历史仲裁席位变更状态", code="FINAL_AWARD_IRREVERSIBLE")
        if seat.status not in ("DESIGNATED", "ACTIVE"):
            raise InvariantError("该席位已非在岗或待审状态，无需重复退席", code="SEAT_ALREADY_INACTIVE")
        seat.recusal_cleared = False
        seat.status = "RECUSED"
        seat.note = f"【监督查实利害回避】{note}"
        voided_votes = self._strip_seat_voting_rights(tx, seat, f"监督查实仲裁员「{seat.arbitrator_name}」存在利害关系：{note}")
        return {
            "seat_id": seat.seat_id,
            "case_id": case.case_id,
            "作废表决条数": voided_votes,
            "当前案件状态": ArbitrationCase.__state_labels__.get(case.status, case.status),
        }

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def replace_arbitrator(
        self,
        tx: TxContext,
        *,
        seat_id: Annotated[Ref[TribunalSeat], field(description="需替补改派的原仲裁席位")],
        new_arbitrator_name: Annotated[str, field(description="替补仲裁员真实中文姓名")],
        arbitrator_actor_id: Annotated[str, field(description="替补仲裁员本人实名终端")],
        reason: Annotated[str, field(description="替补改派留痕原因")],
    ) -> dict[str, Any]:
        """替补改派仲裁员：作废原席位意见并重置开庭要求，向替补仲裁员发放新席位。"""
        old = tx.require(TribunalSeat, seat_id)
        case = tx.require(ArbitrationCase, old.case_id)
        if case.status in ("AWARD_ISSUED", "ENFORCING", "CLOSED", "REJECTED", "WITHDRAWN"):
            raise InvariantError("当前案件阶段不允许替补改派仲裁员", code="REPLACE_STAGE_INVALID")
        if old.status not in ("ACTIVE", "DECLINED", "RECUSED"):
            raise InvariantError("仅在岗、拒单或利害回避退席的席位可执行替补改派", code="REPLACE_STATE_INVALID")
        new_name = new_arbitrator_name.strip()
        clean_reason = reason.strip()
        if not new_name or new_name == old.arbitrator_name:
            raise InvariantError("替补仲裁员姓名不能为空且不得与原仲裁员相同", code="REPLACE_ARBITRATOR_INVALID")
        if not clean_reason:
            raise InvariantError("替补改派必须填写留痕原因", code="REPLACE_REASON_REQUIRED")
        bound_actor = _validate_arbitrator_actor_binding(tx, case.case_id, new_name, arbitrator_actor_id)
        if bound_actor == old.arbitrator_actor_id:
            raise InvariantError("替补仲裁员实名终端账号不得与原仲裁员相同", code="REPLACE_ARBITRATOR_INVALID")

        old.status = "REPLACED"
        old.note = f"{old.note}；已替补改派为「{new_name}」：{clean_reason}".strip("；")
        for v in tx.query(DeliberationVote, case_id=case.case_id, status="RECORDED"):
            v.status = "VOIDED"
        _void_draft_awards_and_open_delib_items(tx, case.case_id, f"合议庭替补改派为「{new_name}」，原表决与拟稿全部作废")
        case.hearing_held = False
        case.status = "PANEL_FORMING"
        case.suspended_from_status = None
        new_seat = TribunalSeat(
            seat_id=tx.generate_id(TribunalSeat),
            case_id=case.case_id,
            seat_role=old.seat_role,
            arbitrator_name=new_name,
            arbitrator_actor_id=bound_actor,
            selection_source=f"替补「{old.arbitrator_name}」改派",
            conflict_checked=True,
            recusal_cleared=False,
            note=f"替补原席位 {old.seat_id}：{clean_reason}",
            assigned_at=_as_utc(tx.now),
        )
        tx.add(new_seat)
        return {
            "原席位编号": old.seat_id,
            "替补席位编号": new_seat.seat_id,
            "替补仲裁员": new_seat.arbitrator_name,
            "替补实名终端": ARBITRATOR_ACTOR_LABELS.get(new_seat.arbitrator_actor_id, new_seat.arbitrator_name),
            "案件当前状态": ArbitrationCase.__state_labels__.get(case.status, case.status),
        }

    # ---------- 证据链封存、开庭审理与合议表决域 ----------
    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def seal_evidence(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="在审仲裁案件")],
        evidence_kind: Annotated[
            str,
            field(
                choices=("CONTRACT", "DELIVERY_PROOF", "INSPECTION_REPORT", "ESCROW_ADJUSTMENT", "OTHER"),
                choice_labels={
                    "CONTRACT": "合同与商业承诺文书",
                    "DELIVERY_PROOF": "物流交割凭证",
                    "INSPECTION_REPORT": "第三方货损检验报告",
                    "ESCROW_ADJUSTMENT": "托管余额变动回单",
                    "OTHER": "其他举证材料",
                },
                description="证据类别",
            ),
        ],
        submitted_by_org: Annotated[str, field(description="举证提交主体名称")],
        document_ref: Annotated[str, field(description="原始商业凭证编号")],
        content_digest: Annotated[str, field(description="不可变哈希存证摘要")],
    ) -> dict[str, Any]:
        """入卷封存不可变证据链：固化交割单、检验报告或合同承诺摘要。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status not in ("ACCEPTED", "PANEL_FORMING", "HEARING", "DELIBERATING", "SUSPENDED"):
            raise InvariantError("仅裁决签发前的在审阶段允许入卷封存证据", code="EVIDENCE_STAGE_INVALID")
        sub_org = submitted_by_org.strip()
        doc_ref = document_ref.strip()
        digest = content_digest.strip()
        if not all([sub_org, doc_ref, digest]):
            raise InvariantError("提交主体、商业凭证编号与哈希存证摘要均为必填项", code="EVIDENCE_INPUT_REQUIRED")
        evd = EvidenceRecord(
            evidence_id=tx.generate_id(EvidenceRecord),
            case_id=case.case_id,
            evidence_kind=evidence_kind,
            submitted_by_org=sub_org,
            document_ref=doc_ref,
            content_digest=digest,
            hearing_round=max(1, case.hearing_round + (0 if case.hearing_held else 1)),
            sealed_at=_as_utc(tx.now),
        )
        tx.add(evd)
        return {"evidence_id": evd.evidence_id, "document_ref": evd.document_ref, "status": evd.status}

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def return_defective_evidence(
        self,
        tx: TxContext,
        *,
        evidence_id: Annotated[Ref.where(EvidenceRecord, status="SEALED"), field(description="待退回补正的证据记录")],
        reason: Annotated[str, field(description="退回补正理由（如出具方资质过期）")],
    ) -> dict[str, Any]:
        """退回瑕疵证据补正：排除资质过期或验真失败的证据材料。"""
        evd = tx.require(EvidenceRecord, evidence_id)
        if evd.status != "SEALED":
            raise InvariantError("该证据已退回补正", code="EVIDENCE_ALREADY_RETURNED")
        if not reason.strip():
            raise InvariantError("退回证据补正必须写明审核理由", code="RETURN_REASON_REQUIRED")
        evd.return_reason = reason.strip()
        evd.status = "RETURNED"
        return {"evidence_id": evd.evidence_id, "status": evd.status}

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def open_hearing(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="PANEL_FORMING"), field(description="组庭完成待开庭的案件")],
    ) -> dict[str, Any]:
        """组织正式开庭质证：强制核验法定单数全员回避核销通过后方可开庭。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "PANEL_FORMING":
            raise InvariantError("仅组庭与回避审查完成状态可进入开庭质证", code="HEARING_STAGE_INVALID")
        _validate_tribunal_quorum(tx, case)
        case.hearing_round += 1
        case.hearing_held = True
        case.hearing_at = _as_utc(tx.now)
        case.status = "HEARING"
        return {"case_id": case.case_id, "hearing_round": case.hearing_round, "status": case.status}

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def approve_deadline_extension(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="需批准延期并电子送达的在审案件")],
        extension_days: Annotated[int, field(description="批准延长审理天数")],
        service_receipt_ref: Annotated[str, field(description="延期决定双方电子送达凭证号")],
    ) -> dict[str, Any]:
        """登记审理期限延期批准与送达：须具备批准天数与双方电子送达双重凭证。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status not in ("PANEL_FORMING", "HEARING", "DELIBERATING", "SUSPENDED"):
            raise InvariantError("仅在审阶段案件允许登记审理期限延期", code="EXTENSION_STAGE_INVALID")
        if extension_days < 1 or extension_days > 180:
            raise InvariantError("批准延长审理天数须在 1 至 180 日之间", code="EXTENSION_DAYS_INVALID")
        receipt = service_receipt_ref.strip()
        if not receipt:
            raise InvariantError("延期决定未经电子送达双方当事人不生效力，必须填写送达凭证号", code="EXTENSION_SERVICE_REQUIRED")
        case.extension_service_note = f"批准延期 {extension_days} 日（送达凭证：{receipt}）"
        return {"case_id": case.case_id, "extension_service_note": case.extension_service_note}

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def dispatch_deliberation_vote(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="已开庭待合议表决的案件")],
        proposed_award_to_payee: Annotated[Decimal, field(description="拟合议判付收款方金额（元）")],
        proposed_refund_to_payer: Annotated[Decimal, field(description="拟合议退回付款方金额（元）")],
    ) -> dict[str, Any]:
        """向全部在岗仲裁员派发实名合议表决待办：严禁超额或漏额拟定分配方案。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status not in ("HEARING", "DELIBERATING"):
            raise InvariantError("仅已开庭质证或合议中案件可发起合议表决签认", code="DELIB_STAGE_INVALID")
        if not case.hearing_held:
            raise InvariantError("当前合议庭尚未完成有效开庭质证，严禁跳过开庭直接合议表决", code="HEARING_REQUIRED")
        p_payee = _q2(proposed_award_to_payee)
        p_payer = _q2(proposed_refund_to_payer)
        if p_payee < _ZERO or p_payer < _ZERO:
            raise InvariantError("拟定判付金额与退回金额均不得为负数", code="AWARD_NEGATIVE_AMOUNT")
        if _q2(p_payee + p_payer) != _q2(case.disputed_escrow_amount):
            raise InvariantError(
                f"拟定合议分配方案违背资金守恒：拟判付 {p_payee} 元与拟退回 {p_payer} 元之和不等于托管锁定总额 {case.disputed_escrow_amount} 元",
                code="ESCROW_CONSERVATION_VIOLATION",
            )
        active_seats = _validate_tribunal_quorum(tx, case)
        case.status = "DELIBERATING"
        dispatched_items: list[str] = []
        for seat in active_seats:
            existing = [
                w
                for w in tx.query(ArbDeliberationWorkItem, case_id=case.case_id, seat_id=seat.seat_id)
                if w.round_no == case.hearing_round and w.status in ("OPEN", "IN_PROGRESS", "COMPLETED")
            ]
            if existing:
                dispatched_items.append(existing[0].item_id)
                continue
            wi = ArbDeliberationWorkItem(
                item_id=tx.generate_id(ArbDeliberationWorkItem),
                case_id=case.case_id,
                seat_id=seat.seat_id,
                arbitrator_name=seat.arbitrator_name,
                case_title=f"{case.claimant_org}诉{case.respondent_org}托管争议",
                round_no=case.hearing_round,
                from_role=tx.actor.role,
                to_target="ArbitratorTerminal",
                reply_role="SecretariatRole",
                assignee_actor_id=seat.arbitrator_actor_id,
                operation="sign_deliberation_vote",
                summary=f"【合议表决签认】案件 {case.case_id} 第{case.hearing_round}轮 · 请仲裁员「{seat.arbitrator_name}」本人实名签认",
                payload={
                    "仲裁案件编号": case.case_id,
                    "关联托管单号": case.escrow_ref,
                    "托管锁定总额（元）": str(case.disputed_escrow_amount),
                    "拟判付收款方（元）": str(p_payee),
                    "拟退回付款方（元）": str(p_payer),
                    "席位编号": seat.seat_id,
                    "仲裁员姓名": seat.arbitrator_name,
                },
            )
            tx.add(wi)
            dispatched_items.append(wi.item_id)
        return {"case_id": case.case_id, "已派发合议签认工单": dispatched_items, "status": case.status}

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def record_deliberation_vote(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref.where(ArbDeliberationWorkItem, status="COMPLETED"), field(description="已办结的仲裁员合议表决待办")],
    ) -> dict[str, Any]:
        """核销仲裁员本人实名表决回执：拦截跨人代签并全链路脱敏封存秘密评议与少数意见。"""
        wi = tx.require(ArbDeliberationWorkItem, item_id)
        if wi.status != "COMPLETED":
            raise InvariantError("仲裁员合议表决签认待办尚未完成，无法核销表决记录", code="DELIB_NOT_COMPLETED")
        case = tx.require(ArbitrationCase, wi.case_id)
        if case.status != "DELIBERATING":
            raise InvariantError("当前案件非合议表决阶段，无法核销表决记录", code="DELIB_STAGE_INVALID")
        seat = tx.require(TribunalSeat, wi.seat_id)
        if seat.status != "ACTIVE" or not seat.recusal_cleared:
            raise InvariantError(f"仲裁员「{seat.arbitrator_name}」已退席或未通过回避审查，无表决权", code="SEAT_NOT_ELIGIBLE_TO_VOTE")
        expected_actor = seat.arbitrator_actor_id or wi.assignee_actor_id
        if wi.claimed_by and expected_actor and wi.claimed_by != expected_actor:
            raise InvariantError(
                f"合议表决签认人与仲裁员「{seat.arbitrator_name}」本人实名终端账号不一致，严禁跨人代签表决",
                code="ARBITRATOR_SIGNER_MISMATCH",
            )
        verifier_name = _resolve_actor_display_name(tx.actor)
        masked_receipt_payload = {
            "support_majority": "***",
            "award_to_payee": "***",
            "refund_to_payer": "***",
            "deliberation_secret_notes": "***",
        }
        masked_resolution_text = "已完成本人实名合议表决签认（秘密评议与少数意见已强制脱敏保密）"

        existing = [
            v
            for v in tx.query(DeliberationVote, case_id=case.case_id, seat_id=seat.seat_id, status="RECORDED")
            if v.round_no == wi.round_no
        ]
        if existing:
            vote_row = existing[0]
            if vote_row.verified_by_actor_id == _AUTO_RELAY_VERIFIER_LABEL and verifier_name != _AUTO_RELAY_VERIFIER_LABEL:
                vote_row.verified_by_actor_id = verifier_name
            wi.result_payload = masked_receipt_payload
            wi.resolution = masked_resolution_text
            wi.signed_off = True
            return {
                "vote_id": vote_row.vote_id,
                "seat_id": seat.seat_id,
                "表决核销记录人": vote_row.verified_by_actor_id,
                "复核状态": "已人工复核确认归档",
            }

        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        v_payee = _q2(res.get("award_to_payee", _ZERO))
        v_payer = _q2(res.get("refund_to_payer", _ZERO))
        if v_payee < _ZERO or v_payer < _ZERO or _q2(v_payee + v_payer) != _q2(case.disputed_escrow_amount):
            raise InvariantError(
                "仲裁员表决分配金额违背严格守恒（判付额与退款额之和必须精确等于托管锁定总额）",
                code="ESCROW_CONSERVATION_VIOLATION",
            )
        secret_note = str(res.get("deliberation_secret_notes") or wi.resolution or "合议表决已实名签认").strip()
        comm_org = str(tx.actor.rls_tags.get("commission_org") or DEFAULT_COMMISSION_ORG)
        vote = DeliberationVote(
            vote_id=tx.generate_id(DeliberationVote),
            case_id=case.case_id,
            seat_id=seat.seat_id,
            commission_org=comm_org,
            arbitrator_name=seat.arbitrator_name,
            arbitrator_actor_id=seat.arbitrator_actor_id,
            round_no=wi.round_no,
            support_majority=bool(res.get("support_majority", True)),
            award_to_payee=v_payee,
            refund_to_payer=v_payer,
            deliberation_secret_notes=secret_note,
            verified_by_actor_id=verifier_name,
            signed_at=_as_utc(tx.now),
        )
        tx.add(vote)
        # 原子脱敏清洗关联待办回执与处理结论，彻底阻断非评议岗位旁路读取秘密评议全文与少数派金额
        wi.result_payload = masked_receipt_payload
        wi.resolution = masked_resolution_text
        wi.signed_off = True
        return {
            "vote_id": vote.vote_id,
            "seat_id": seat.seat_id,
            "support_majority": vote.support_majority,
            "表决核销记录人": vote.verified_by_actor_id,
        }

    @op(readonly=False, roles=("SecretariatRole", "admin"))
    def draft_final_award(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="DELIBERATING"), field(description="已完成全员签认的合议案件")],
        award_to_payee: Annotated[Decimal, field(description="裁决判付收款方金额（元）")],
        refund_to_payer: Annotated[Decimal, field(description="裁决退回付款方金额（元）")],
        deliberation_secret_summary: Annotated[str, field(default="合议庭按多数意见形成终局分配裁决（内部秘密评议，严禁对外披露）", description="合议庭内部秘密评议纪要（强制脱敏）")] = "合议庭按多数意见形成终局分配裁决（内部秘密评议，严禁对外披露）",
    ) -> dict[str, Any]:
        """起草终局裁决书并锁定表决基准：校验全员实名签认与资金零分误差守恒。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "DELIBERATING":
            raise InvariantError("仅合议表决与签认中阶段的案件可起草终局裁决书", code="DRAFT_STAGE_INVALID")
        if [a for a in tx.query(ArbitrationAward, case_id=case.case_id) if a.status in ("DRAFT", "EFFECTIVE", "ENFORCING", "CLOSED")]:
            raise InvariantError("本案已存在在审拟稿或已生效裁决书，请勿重复起草", code="DUPLICATE_AWARD_DRAFT")
        if [a for a in tx.query(ArbitrationAward, escrow_ref=case.escrow_ref) if a.status in ("EFFECTIVE", "ENFORCING", "CLOSED")]:
            raise InvariantError(f"托管锁定单 {case.escrow_ref} 已存在生效分配裁决，严禁重复起草裁决书", code="DUPLICATE_EFFECTIVE_AWARD")

        p_payee = _q2(award_to_payee)
        p_payer = _q2(refund_to_payer)
        _validate_votes_and_majority(
            tx,
            case,
            expected_award_to_payee=p_payee,
            expected_refund_to_payer=p_payer,
        )
        aw = ArbitrationAward(
            award_ref=tx.generate_id(ArbitrationAward),
            case_id=case.case_id,
            escrow_ref=case.escrow_ref,
            commitment_ref=case.commitment_ref,
            payer_org=case.payer_org,
            payee_org=case.payee_org,
            disputed_escrow_amount=_q2(case.disputed_escrow_amount),
            award_to_payee=p_payee,
            refund_to_payer=p_payer,
            deliberation_secret_summary=deliberation_secret_summary.strip() or None,
            baseline_verifier_actor_id=_resolve_actor_display_name(tx.actor),
            status="DRAFT",
        )
        tx.add(aw)
        return {
            "award_ref": aw.award_ref,
            "disputed_escrow_amount": str(aw.disputed_escrow_amount),
            "award_to_payee": str(aw.award_to_payee),
            "refund_to_payer": str(aw.refund_to_payer),
            "裁决效力状态": ArbitrationAward.__state_labels__.get(aw.status, aw.status),
        }

    # ---------- 裁决独立复核与一裁终局签发域 ----------
    @op(readonly=False, roles=("TribunalIssuanceRole", "admin"))
    def refresh_escrow_balance(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[
            Ref.where(ArbitrationCase, status__in=("FILED", "ACCEPTED", "PANEL_FORMING", "HEARING", "DELIBERATING", "SUSPENDED")),
            field(description="裁决签发前需刷新托管余额的案件"),
        ],
        verified_escrow_amount: Annotated[Decimal, field(description="清算行最新核验可分配托管余额（元）")],
        adjustment_voucher_ref: Annotated[str, field(description="部分释放通知单或反担保回单编号")],
    ) -> dict[str, Any]:
        """签发前动态刷新托管余额基准：余额变动时自动作废旧拟稿并退回合议庭重评。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status in ("AWARD_ISSUED", "ENFORCING", "CLOSED", "REJECTED", "WITHDRAWN"):
            raise InvariantError("终局裁决已签发或案件已终结，严禁更改裁决托管余额基准", code="FINAL_AWARD_IRREVERSIBLE")
        voucher = adjustment_voucher_ref.strip()
        if not voucher:
            raise InvariantError("刷新托管余额必须绑定不可变余额变动回单编号", code="ADJUSTMENT_VOUCHER_REQUIRED")
        new_amt = _q2(verified_escrow_amount)
        if new_amt <= _ZERO:
            raise InvariantError("最新可分配托管余额必须大于零（若已归零请依法撤案）", code="DISPUTED_AMOUNT_INVALID")
        old_amt = _q2(case.disputed_escrow_amount)
        case.disputed_escrow_amount = new_amt
        evd = EvidenceRecord(
            evidence_id=tx.generate_id(EvidenceRecord),
            case_id=case.case_id,
            evidence_kind="ESCROW_ADJUSTMENT",
            submitted_by_org="担保托管清算行",
            document_ref=voucher,
            content_digest="ADJ-" + hashlib.sha256(f"{case.escrow_ref}|{voucher}|{new_amt:.2f}".encode("utf-8")).hexdigest()[:16].upper(),
            hearing_round=max(1, case.hearing_round),
            sealed_at=_as_utc(tx.now),
        )
        tx.add(evd)
        voided_drafts = 0
        if new_amt != old_amt:
            for aw in tx.query(ArbitrationAward, case_id=case.case_id, status="DRAFT"):
                aw.status = "VOIDED"
                aw.void_reason = f"托管锁定余额由 {old_amt} 变更为 {new_amt}（回单 {voucher}），原拟稿作废退回重评"
                voided_drafts += 1
            for v in tx.query(DeliberationVote, case_id=case.case_id, status="RECORDED"):
                v.status = "VOIDED"
            for wi in tx.query(ArbDeliberationWorkItem, case_id=case.case_id):
                if wi.status in ("OPEN", "IN_PROGRESS"):
                    wi.status = "CANCELLED"
                    wi.resolution = f"托管锁定余额变更（回单 {voucher}），原合议待办作废"
            if case.status == "DELIBERATING":
                case.hearing_round = max(1, case.hearing_round) + 1
        return {
            "case_id": case.case_id,
            "原锁定总额": str(old_amt),
            "最新可分配余额": str(new_amt),
            "作废旧拟稿数": voided_drafts,
            "入卷凭证号": evd.evidence_id,
        }

    @op(readonly=False, roles=("TribunalIssuanceRole", "admin"))
    def void_draft_award(
        self,
        tx: TxContext,
        *,
        award_ref: Annotated[Ref.where(ArbitrationAward, status="DRAFT"), field(description="待作废的裁决书拟稿")],
        reason: Annotated[str, field(description="退回或作废拟稿的法定复核理由")],
    ) -> dict[str, Any]:
        """签发前作废裁决书拟稿：仅未签发草稿可退回，已生效裁决永久不可撤销。"""
        aw = tx.require(ArbitrationAward, award_ref)
        if aw.status != "DRAFT":
            raise InvariantError("一裁终局裁决书已签发生效，永久不可作废或撤销", code="FINAL_AWARD_IRREVERSIBLE")
        if not reason.strip():
            raise InvariantError("作废裁决书拟稿必须注明复核理由", code="VOID_REASON_REQUIRED")
        aw.void_reason = reason.strip()
        aw.status = "VOIDED"
        return {
            "award_ref": aw.award_ref,
            "裁决效力状态": ArbitrationAward.__state_labels__.get(aw.status, aw.status),
        }

    @op(readonly=False, roles=("TribunalIssuanceRole", "admin"), requires_confirm=True)
    def issue_final_award(
        self,
        tx: TxContext,
        *,
        award_ref: Annotated[Ref.where(ArbitrationAward, status="DRAFT"), field(description="待独立复核签发的终局裁决书拟稿")],
    ) -> dict[str, Any]:
        """复核签发一裁终局裁决书：锁定防伪签章、严格职责分离与资金守恒，生效后永久不可逆。"""
        aw = tx.require(ArbitrationAward, award_ref)
        if aw.status != "DRAFT":
            raise InvariantError("仅拟稿待复核签发状态的裁决书可执行终局签发", code="AWARD_NOT_DRAFT")
        case = tx.require(ArbitrationCase, aw.case_id)
        if case.status != "DELIBERATING":
            raise InvariantError("关联案件未处于合议表决完成阶段，严禁签发终局裁决书", code="ISSUE_STAGE_INVALID")
        issuer_name = _resolve_actor_display_name(tx.actor)
        if tx.actor.role != "admin" and (
            tx.actor.actor_id == aw.baseline_verifier_actor_id
            or issuer_name == aw.baseline_verifier_actor_id
        ):
            raise InvariantError(
                "裁决书签发复核员与合议表决核销员不得为同一实名主体，严禁跨岗自审自批",
                code="AWARD_ISSUER_SOD_VIOLATION",
            )
        case_seats = tx.query(TribunalSeat, case_id=case.case_id)
        seat_actors = {s.arbitrator_actor_id for s in case_seats}
        seat_names = {s.arbitrator_name for s in case_seats}
        if tx.actor.actor_id in seat_actors or issuer_name in seat_names:
            raise InvariantError("本案仲裁员不得兼任裁决书签发复核员", code="AWARD_ISSUER_SOD_VIOLATION")
        if _q2(aw.disputed_escrow_amount) != _q2(case.disputed_escrow_amount):
            raise InvariantError(
                f"裁决书拟稿基准额 {aw.disputed_escrow_amount} 与托管单最新可分配余额 {case.disputed_escrow_amount} 不一致，禁止签发",
                code="STALE_ESCROW_SNAPSHOT",
            )
        if [a for a in tx.query(ArbitrationAward, escrow_ref=aw.escrow_ref) if a.status in ("EFFECTIVE", "ENFORCING", "CLOSED")]:
            raise InvariantError(f"托管单 {aw.escrow_ref} 已存在生效裁决书，严禁重复签发", code="DUPLICATE_EFFECTIVE_AWARD")

        _validate_votes_and_majority(
            tx,
            case,
            expected_award_to_payee=aw.award_to_payee,
            expected_refund_to_payer=aw.refund_to_payer,
        )
        aw.seal_digest = _compute_award_seal_digest(
            award_ref=aw.award_ref,
            case_id=aw.case_id,
            escrow_ref=aw.escrow_ref,
            commitment_ref=aw.commitment_ref,
            payer_org=aw.payer_org,
            payee_org=aw.payee_org,
            disputed_escrow_amount=aw.disputed_escrow_amount,
            award_to_payee=aw.award_to_payee,
            refund_to_payer=aw.refund_to_payer,
        )
        aw.issuer_reviewer_actor_id = issuer_name
        aw.issued_at = _as_utc(tx.now)
        aw.status = "EFFECTIVE"
        case.status = "AWARD_ISSUED"
        return {
            "award_ref": aw.award_ref,
            "escrow_ref": aw.escrow_ref,
            "award_to_payee": str(aw.award_to_payee),
            "refund_to_payer": str(aw.refund_to_payer),
            "seal_digest": aw.seal_digest,
            "裁决效力状态": ArbitrationAward.__state_labels__.get(aw.status, aw.status),
        }

    # ---------- 强制执行推送、原键重推、独立对账与结案域 ----------
    @op(readonly=False, roles=("ExecutionRole", "admin"), requires_confirm=True)
    def push_execution_instruction(
        self,
        tx: TxContext,
        *,
        award_ref: Annotated[Ref.where(ArbitrationAward, status="EFFECTIVE"), field(description="已生效待强制执行的终局裁决书")],
    ) -> dict[str, Any]:
        """向清算行推送强制执行指令：按裁决守恒分配异步外发托管划扣与原路退款。"""
        aw = tx.require(ArbitrationAward, award_ref)
        if aw.status != "EFFECTIVE":
            raise InvariantError("仅一裁终局已生效状态的裁决书可执行首次强制推送", code="AWARD_NOT_EFFECTIVE")
        case = tx.require(ArbitrationCase, aw.case_id)
        if case.status != "AWARD_ISSUED":
            raise InvariantError("关联案件状态非终局裁决已生效，无法发起执行推送", code="EXEC_STAGE_INVALID")
        if _q2(aw.award_to_payee + aw.refund_to_payer) != _q2(aw.disputed_escrow_amount):
            raise InvariantError("裁决分配金额不守恒，阻断执行推送", code="ESCROW_CONSERVATION_VIOLATION")

        aw.status = "ENFORCING"
        case.status = "ENFORCING"
        created_ids: list[str] = []
        now_utc = _as_utc(tx.now)
        pusher_name = _resolve_actor_display_name(tx.actor)

        if aw.award_to_payee > _ZERO:
            idem_rel = f"EXEC-REL-{aw.award_ref}-{aw.escrow_ref}"
            inst_rel = ExecutionInstruction(
                instruction_id=tx.generate_id(ExecutionInstruction),
                award_ref=aw.award_ref,
                case_id=case.case_id,
                escrow_ref=aw.escrow_ref,
                direction="RELEASE",
                idempotency_key=idem_rel,
                amount=_q2(aw.award_to_payee),
                pusher_actor_id=pusher_name,
                pushed_at=now_utc,
                status="DISPATCHED",
            )
            tx.add(inst_rel)
            created_ids.append(inst_rel.instruction_id)
            tx.add(
                ArbExecutionReconWorkItem(
                    item_id=tx.generate_id(ArbExecutionReconWorkItem),
                    case_id=case.case_id,
                    award_ref=aw.award_ref,
                    instruction_id=inst_rel.instruction_id,
                    direction_label="强制划扣至收款方",
                    case_title=f"{case.claimant_org}诉{case.respondent_org}托管争议",
                    escrow_ref=aw.escrow_ref,
                    amount=inst_rel.amount,
                    from_role=tx.actor.role,
                    to_target="SupervisionRole",
                    reply_role="ExecutionRole",
                    operation="reconcile_execution_receipt",
                    summary=f"【执行回执对账】裁决 {aw.award_ref} 强制划扣 {inst_rel.amount:,.2f} 元至收款方",
                    payload={
                        "裁决书编号": aw.award_ref,
                        "执行指令编号": inst_rel.instruction_id,
                        "关联托管单号": aw.escrow_ref,
                        "执行方向": "强制划扣至收款方",
                        "执行金额（元）": str(inst_rel.amount),
                        "幂等执行键": idem_rel,
                    },
                )
            )
            tx.emit_service_call(
                ClearingHouseProtocol,
                "release_escrow",
                params={
                    "escrow_ref": aw.escrow_ref,
                    "claim_amount": str(inst_rel.amount),
                    "delivery_proof_ref": f"{aw.award_ref}:{aw.seal_digest[:12]}",
                },
                idempotency_key=idem_rel,
                dead_letter_role="SupervisionRole",
            )

        if aw.refund_to_payer > _ZERO:
            idem_ref = f"EXEC-REF-{aw.award_ref}-{aw.escrow_ref}"
            inst_ref = ExecutionInstruction(
                instruction_id=tx.generate_id(ExecutionInstruction),
                award_ref=aw.award_ref,
                case_id=case.case_id,
                escrow_ref=aw.escrow_ref,
                direction="REFUND",
                idempotency_key=idem_ref,
                amount=_q2(aw.refund_to_payer),
                pusher_actor_id=pusher_name,
                pushed_at=now_utc,
                status="DISPATCHED",
            )
            tx.add(inst_ref)
            created_ids.append(inst_ref.instruction_id)
            tx.add(
                ArbExecutionReconWorkItem(
                    item_id=tx.generate_id(ArbExecutionReconWorkItem),
                    case_id=case.case_id,
                    award_ref=aw.award_ref,
                    instruction_id=inst_ref.instruction_id,
                    direction_label="原路退回付款方",
                    case_title=f"{case.claimant_org}诉{case.respondent_org}托管争议",
                    escrow_ref=aw.escrow_ref,
                    amount=inst_ref.amount,
                    from_role=tx.actor.role,
                    to_target="SupervisionRole",
                    reply_role="ExecutionRole",
                    operation="reconcile_execution_receipt",
                    summary=f"【执行回执对账】裁决 {aw.award_ref} 原路退款 {inst_ref.amount:,.2f} 元至付款方",
                    payload={
                        "裁决书编号": aw.award_ref,
                        "执行指令编号": inst_ref.instruction_id,
                        "关联托管单号": aw.escrow_ref,
                        "执行方向": "原路退回付款方",
                        "执行金额（元）": str(inst_ref.amount),
                        "幂等执行键": idem_ref,
                    },
                )
            )
            tx.emit_service_call(
                ClearingHouseProtocol,
                "refund_escrow",
                params={
                    "escrow_ref": aw.escrow_ref,
                    "refund_amount": str(inst_ref.amount),
                    "reason": f"终局裁决书{aw.award_ref}原路退款",
                },
                idempotency_key=idem_ref,
                dead_letter_role="SupervisionRole",
            )

        return {
            "award_ref": aw.award_ref,
            "执行指令列表": created_ids,
            "裁决效力状态": ArbitrationAward.__state_labels__.get(aw.status, aw.status),
            "案件当前状态": ArbitrationCase.__state_labels__.get(case.status, case.status),
        }

    @op(readonly=False, roles=("ExecutionRole", "admin"))
    def record_execution_failure(
        self,
        tx: TxContext,
        *,
        instruction_id: Annotated[Ref.where(ExecutionInstruction, status="DISPATCHED"), field(description="待回执的强制执行指令")],
        failure_reason: Annotated[str, field(description="清算行拒付或异步超时说明")],
    ) -> dict[str, Any]:
        """登记执行失败或超时：原样入卷阻断结案，等待按原幂等键重推。"""
        inst = tx.require(ExecutionInstruction, instruction_id)
        if inst.status != "DISPATCHED":
            raise InvariantError("仅已推送待回执的执行指令可登记失败挂起", code="EXEC_NOT_DISPATCHED")
        if not failure_reason.strip():
            raise InvariantError("登记执行失败必须写明清算行返回原因", code="FAILURE_REASON_REQUIRED")
        inst.failure_reason = failure_reason.strip()
        inst.status = "FAILED"
        return {"instruction_id": inst.instruction_id, "status": inst.status}

    @op(readonly=False, roles=("ExecutionRole", "admin"))
    def retry_execution_instruction(
        self,
        tx: TxContext,
        *,
        instruction_id: Annotated[Ref.where(ExecutionInstruction, status="FAILED"), field(description="待原幂等键重推的失败指令")],
    ) -> dict[str, Any]:
        """按原幂等键重推执行指令：严禁变更金额或生成新幂等键重复扣划。"""
        inst = tx.require(ExecutionInstruction, instruction_id)
        if inst.status != "FAILED":
            raise InvariantError("仅失败待重推状态的执行指令可执行原键重推", code="EXEC_NOT_FAILED")
        aw = tx.require(ArbitrationAward, inst.award_ref)
        inst.retry_count += 1
        inst.status = "DISPATCHED"
        inst.pushed_at = _as_utc(tx.now)
        retry_outbox_key = f"{inst.idempotency_key}:R{inst.retry_count}"
        if inst.direction == "RELEASE":
            tx.emit_service_call(
                ClearingHouseProtocol,
                "release_escrow",
                params={
                    "escrow_ref": aw.escrow_ref,
                    "claim_amount": str(inst.amount),
                    "delivery_proof_ref": f"{aw.award_ref}:{aw.seal_digest[:12]}",
                },
                idempotency_key=retry_outbox_key,
                dead_letter_role="SupervisionRole",
            )
        else:
            tx.emit_service_call(
                ClearingHouseProtocol,
                "refund_escrow",
                params={
                    "escrow_ref": aw.escrow_ref,
                    "refund_amount": str(inst.amount),
                    "reason": f"终局裁决书{aw.award_ref}原路退款",
                },
                idempotency_key=retry_outbox_key,
                dead_letter_role="SupervisionRole",
            )
        return {
            "instruction_id": inst.instruction_id,
            "idempotency_key": inst.idempotency_key,
            "retry_count": inst.retry_count,
            "status": inst.status,
        }

    @op(readonly=False, roles=("SupervisionRole", "admin"))
    def reconcile_execution_receipt(
        self,
        tx: TxContext,
        *,
        instruction_id: Annotated[Ref.where(ExecutionInstruction, status="DISPATCHED"), field(description="待三方对账核销的执行指令")],
        clearing_receipt_ref: Annotated[str, field(description="清算行防伪执行回执流水号")],
        receipt_digest: Annotated[str, field(description="清算行回执数字签章摘要")],
        verified_amount: Annotated[Decimal, field(description="清算行防伪回执实付金额（元）")],
        recon_note: Annotated[str, field(default="三方对账核验清算回执流水、签章与裁决金额完全一致", description="对账复核结论")] = "三方对账核验清算回执流水、签章与裁决金额完全一致",
    ) -> dict[str, Any]:
        """独立三方对账核销执行回执：强制推送与对账互斥，严禁减额或伪造回执核销。"""
        inst = tx.require(ExecutionInstruction, instruction_id)
        if inst.status != "DISPATCHED":
            raise InvariantError("仅已推送待回执状态的执行指令可办理回执对账核销", code="EXEC_NOT_DISPATCHED")
        reconciler_name = _resolve_actor_display_name(tx.actor)
        if tx.actor.role != "admin" and (
            tx.actor.actor_id == inst.pusher_actor_id
            or reconciler_name == inst.pusher_actor_id
        ):
            raise InvariantError(
                "执行指令推送员与执行回执对账员不得为同一实名主体，严禁自推自核",
                code="EXEC_RECON_SOD_VIOLATION",
            )
        receipt = clearing_receipt_ref.strip()
        digest = receipt_digest.strip()
        if not receipt or not digest:
            raise InvariantError("必须核验清算行真实防伪回执流水号与签章摘要，严禁无凭证手工核销", code="EXEC_RECEIPT_MISSING")
        if tx.query(ExecutionInstruction, clearing_receipt_ref=receipt):
            raise InvariantError(f"清算行回执流水号「{receipt}」已核销，严禁重复冒用", code="DUPLICATE_CLEARING_RECEIPT")
        amt = _q2(verified_amount)
        if amt != _q2(inst.amount):
            raise InvariantError(
                f"回执实付金额 {amt} 与裁决指令金额 {inst.amount} 不一致，严禁减额核销或部分结案",
                code="EXEC_AMOUNT_MISMATCH",
            )
        case = tx.require(ArbitrationCase, inst.case_id)
        inst.clearing_receipt_ref = receipt
        inst.receipt_digest = digest
        inst.reconciler_actor_id = reconciler_name
        inst.reconciled_at = _as_utc(tx.now)
        inst.status = "RECONCILED"

        entry_type = "EXEC_RELEASE" if inst.direction == "RELEASE" else "EXEC_REFUND"
        _append_ledger_entry(
            tx,
            case,
            entry_type=entry_type,
            amount=inst.amount,
            voucher_ref=receipt,
            note=f"三方对账核销：{recon_note.strip()}",
        )
        for wi in tx.query(ArbExecutionReconWorkItem, instruction_id=inst.instruction_id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = recon_note.strip() or "清算行防伪回执三方对账核销通过"
                wi.result_payload = {
                    "reconciled": True,
                    "clearing_receipt_ref": receipt,
                    "receipt_digest": digest,
                    "recon_note": wi.resolution,
                }
        return {
            "instruction_id": inst.instruction_id,
            "clearing_receipt_ref": receipt,
            "amount": str(inst.amount),
            "status": inst.status,
        }

    @op(readonly=False, roles=("ExecutionRole", "admin"), requires_confirm=True)
    def close_arbitration_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="ENFORCING"), field(description="执行中待核销结案的案件")],
    ) -> dict[str, Any]:
        """执行完毕结案归档：强制校验全部划扣与退款回执已独立对账守恒。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "ENFORCING":
            raise InvariantError("仅强制执行中状态的案件可办理结案归档", code="CLOSE_STAGE_INVALID")
        awards = [a for a in tx.query(ArbitrationAward, case_id=case.case_id) if a.status == "ENFORCING"]
        if len(awards) != 1:
            raise InvariantError("未找到唯一处于执行中的生效裁决书，禁止结案", code="ENFORCING_AWARD_NOT_FOUND")
        aw = awards[0]
        instructions = tx.query(ExecutionInstruction, award_ref=aw.award_ref)
        if not instructions or any(inst.status != "RECONCILED" for inst in instructions):
            raise InvariantError(
                "尚有强制执行指令未完成清算行防伪回执独立三方对账，严禁提前或部分结案",
                code="PREMATURE_CLOSURE_FORBIDDEN",
            )
        open_wis = [
            w
            for w in tx.query(ArbExecutionReconWorkItem, award_ref=aw.award_ref)
            if w.status in ("OPEN", "IN_PROGRESS")
        ]
        if open_wis:
            raise InvariantError("尚有未销项的执行回执对账待办，严禁结案", code="OPEN_RECON_WORKITEM")
        rel_total = _q2(sum((inst.amount for inst in instructions if inst.direction == "RELEASE"), _ZERO))
        ref_total = _q2(sum((inst.amount for inst in instructions if inst.direction == "REFUND"), _ZERO))
        if rel_total != _q2(aw.award_to_payee) or ref_total != _q2(aw.refund_to_payer):
            raise InvariantError(
                f"已核销回执总额（划扣 {rel_total} + 退款 {ref_total}）与裁决书分配额不守恒，严禁结案",
                code="ESCROW_CONSERVATION_VIOLATION",
            )
        aw.closed_at = _as_utc(tx.now)
        aw.status = "CLOSED"
        case.status = "CLOSED"
        return {
            "case_id": case.case_id,
            "award_ref": aw.award_ref,
            "已核销判付收款方": str(rel_total),
            "已核销退回付款方": str(ref_total),
            "status": case.status,
        }

    # ---------- 二道防线回避异议暂停与恢复 ----------
    @op(readonly=False, roles=("SupervisionRole", "admin"))
    def suspend_case_for_review(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="需暂停审查的在审案件")],
        reason: Annotated[str, field(description="回避异议或程序合规审查暂停原因")],
    ) -> dict[str, Any]:
        """签发前回避异议暂停：冻结裁决签发并作废拟稿，已生效终局裁决不可暂停。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status in ("AWARD_ISSUED", "ENFORCING", "CLOSED"):
            raise InvariantError("一裁终局裁决书已签发生效，不可暂停或撤销，仅能推进强制执行", code="FINAL_AWARD_IRREVERSIBLE")
        if case.status not in ("PANEL_FORMING", "HEARING", "DELIBERATING"):
            raise InvariantError("当前案件状态不支持回避异议暂停操作", code="SUSPEND_STAGE_INVALID")
        clean_reason = reason.strip()
        if not clean_reason:
            raise InvariantError("暂停案件审查必须填写明确理由", code="SUSPEND_REASON_REQUIRED")
        case.suspended_from_status = case.status
        case.suspend_reason = clean_reason
        case.status = "SUSPENDED"
        return {"case_id": case.case_id, "status": case.status}

    @op(readonly=False, roles=("SupervisionRole", "admin"))
    def resume_suspended_case(
        self,
        tx: TxContext,
        *,
        case_id: Annotated[Ref.where(ArbitrationCase, status="SUSPENDED"), field(description="暂停审查中的仲裁案件")],
        conclusion: Annotated[str, field(default="经二道防线核查程序合规，恢复审理进程", description="复核结案与恢复说明")] = "经二道防线核查程序合规，恢复审理进程",
    ) -> dict[str, Any]:
        """解除回避异议暂停：核验法定单数仲裁庭完备后恢复原审理阶段。"""
        case = tx.require(ArbitrationCase, case_id)
        if case.status != "SUSPENDED":
            raise InvariantError("仅处于暂停审查状态的案件可解除暂停", code="RESUME_NOT_SUSPENDED")
        if not conclusion.strip():
            raise InvariantError("解除暂停必须填写复核结论", code="RESUME_CONCLUSION_REQUIRED")
        prev = case.suspended_from_status or "PANEL_FORMING"
        if prev == "HEARING":
            _validate_tribunal_quorum(tx, case)
            case.status = "HEARING"
        elif prev == "DELIBERATING":
            _validate_tribunal_quorum(tx, case)
            case.status = "DELIBERATING"
        else:
            case.status = "PANEL_FORMING"
        case.suspended_from_status = None
        case.suspend_reason = f"已恢复：{conclusion.strip()}"
        return {"case_id": case.case_id, "status": case.status}

    # ---------- 内部只读案件全景看板（零秘密评议明文泄露） ----------
    @op(
        readonly=True,
        roles=(
            "IntakeRole",
            "SecretariatRole",
            "TribunalIssuanceRole",
            "ExecutionRole",
            "SupervisionRole",
            "admin",
        ),
    )
    def inspect_case_overview(
        self,
        ctx: ReadContext,
        *,
        case_id: Annotated[Ref[ArbitrationCase], field(description="仲裁案件")],
    ) -> dict[str, Any]:
        """案件全景看板：只读汇总组庭人数、回避核销、裁决状态与强制执行进度。"""
        case = ctx.get(ArbitrationCase, case_id)
        if case is None:
            raise InvariantError(f"未找到仲裁案件 {case_id}", code="CASE_NOT_FOUND")
        active_seats = _active_cleared_seats(ctx, case.case_id)
        awards = ctx.query(ArbitrationAward, case_id=case.case_id)
        eff_award = next((a for a in awards if a.status in ("EFFECTIVE", "ENFORCING", "CLOSED")), None)
        insts = ctx.query(ExecutionInstruction, case_id=case.case_id)
        reconciled_cnt = sum(1 for i in insts if i.status == "RECONCILED")
        return {
            "仲裁案件编号": case.case_id,
            "关联托管单号": case.escrow_ref,
            "关联商业承诺号": case.commitment_ref,
            "申请人": case.claimant_org,
            "被申请人": case.respondent_org,
            "适用程序": "简易程序（独任1人）" if case.procedure_type == "SUMMARY" else "普通程序（合议庭3人）",
            "法定组庭人数": case.required_arbitrators,
            "在岗已核销仲裁员数": len(active_seats),
            "争议托管锁定总额": str(case.disputed_escrow_amount),
            "当前案件阶段": ArbitrationCase.__state_labels__.get(case.status, case.status),
            "生效裁决书编号": eff_award.award_ref if eff_award else "尚未签发",
            "已核销执行指令数": reconciled_cnt,
            "执行指令总数": len(insts),
        }

    # ---------- 内部辅助：剥夺退席仲裁员表决权并自动回滚拟稿 ----------
    def _strip_seat_voting_rights(self, tx: TxContext, seat: TribunalSeat, reason: str) -> int:
        voided_votes = 0
        for v in tx.query(DeliberationVote, case_id=seat.case_id, status="RECORDED"):
            v.status = "VOIDED"
            voided_votes += 1
        _void_draft_awards_and_open_delib_items(tx, seat.case_id, reason)
        case = tx.get(ArbitrationCase, seat.case_id)
        if case is not None and case.status in ("HEARING", "DELIBERATING"):
            case.hearing_held = False
            case.suspended_from_status = "PANEL_FORMING"
            case.suspend_reason = reason
            case.status = "SUSPENDED"
        return voided_votes


# =====================================================================
# 8. 对外公开只读生效裁决核验门户（public=True · 零评议秘密、零草稿、零隐私泄露）
# =====================================================================
@cn_arbitration.service
class ArbitrationPublicPortal(Service):
    """生效裁决公开核验门户：供外部担保托管清算行与当事人核验生效裁决核心执行要素。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_public_awards(self, ctx: ReadContext) -> list[PublicAwardCertificateDTO]:
        """查询全部已生效终局裁决公开核验列表：未决草稿、秘密评议与当事人隐私严格不可见。"""
        out: list[PublicAwardCertificateDTO] = []
        for aw in ctx.query(ArbitrationAward):
            if aw.status not in ("EFFECTIVE", "ENFORCING", "CLOSED"):
                continue
            out.append(
                PublicAwardCertificateDTO(
                    verified=True,
                    award_ref=aw.award_ref,
                    escrow_ref=aw.escrow_ref,
                    commitment_ref=aw.commitment_ref,
                    award_to_payee=_q2(aw.award_to_payee),
                    refund_to_payer=_q2(aw.refund_to_payer),
                    award_status=ArbitrationAward.__state_labels__.get(aw.status, aw.status),
                    seal_digest=aw.seal_digest,
                    note="一裁终局裁决书已签发生效，可凭此核验要素依法执行托管划扣或退款",
                )
            )
        return out

    @op(readonly=True)
    def verify_award_certificate(
        self,
        ctx: ReadContext,
        award_ref: Annotated[str, field(description="待核验的生效裁决书编号")],
    ) -> PublicAwardCertificateDTO:
        """核验单份生效裁决书核心执行要素：仅返回脱敏执行凭证，严禁泄露草稿与秘密评议。"""
        ref = award_ref.strip()
        aw = ctx.get(ArbitrationAward, ref) if ref else None
        if aw is None or aw.status not in ("EFFECTIVE", "ENFORCING", "CLOSED"):
            return PublicAwardCertificateDTO(
                verified=False,
                award_ref=ref,
                escrow_ref="",
                commitment_ref="",
                award_to_payee=_ZERO,
                refund_to_payer=_ZERO,
                award_status="未生效或不存在",
                seal_digest="",
                note="未查询到对应已生效终局裁决书（未决拟稿与已作废文书不对外公示）",
            )
        return PublicAwardCertificateDTO(
            verified=True,
            award_ref=aw.award_ref,
            escrow_ref=aw.escrow_ref,
            commitment_ref=aw.commitment_ref,
            award_to_payee=_q2(aw.award_to_payee),
            refund_to_payer=_q2(aw.refund_to_payer),
            award_status=ArbitrationAward.__state_labels__.get(aw.status, aw.status),
            seal_digest=aw.seal_digest,
            note="核验通过：防伪签章与托管分配守恒要素完整有效",
        )


cn_arbitration.flow(
    "arbitration_escrow_dispute_flow",
    title="商事仲裁与托管争议裁决主流程",
    description="规则发布、主体核验立案、实名组庭与回避审查、开庭质证、全员签认终局裁决及托管强制执行结案闭环",
    entities=(
        ArbitrationRulePolicy,
        ArbitrationCase,
        TribunalSeat,
        EvidenceRecord,
        DeliberationVote,
        ArbitrationAward,
        ExecutionInstruction,
        ArbitrationLedger,
    ),
    work_items=(
        ArbRecusalWorkItem,
        ArbDeliberationWorkItem,
        ArbExecutionReconWorkItem,
    ),
    roles=(
        IntakeRole,
        SecretariatRole,
        TribunalIssuanceRole,
        ExecutionRole,
        SupervisionRole,
    ),
)
