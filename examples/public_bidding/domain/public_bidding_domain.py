"""政府与国企工程招投标与暗标评标治理（纯业务领域模型 · Pure PIM）。

本模块严守纯领域蓝图边界：零数据库驱动、零网络 IO、零外部系统同步技术字段。
"""

from __future__ import annotations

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

DEFAULT_AGENCY_ORG = "城建招标中心"
_ZERO = Decimal("0.00")
_TWO_DP = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _pack_sealed_envelope(proj_id: str, submitter_org: str, quote: Decimal) -> str:
    return f"SEALED::{proj_id}::{submitter_org}::{_q2(quote):.2f}"


def _unpack_sealed_envelope(payload: str | None) -> tuple[str, str, Decimal]:
    if not payload or not payload.startswith("SEALED::"):
        raise InvariantError("密封标袋已解封或数据缺失", code="SEALED_ENVELOPE_EMPTY")
    parts = payload.split("::", 3)
    if len(parts) != 4:
        raise InvariantError("密封标袋格式损坏", code="SEALED_ENVELOPE_CORRUPT")
    return parts[1], parts[2], _q2(Decimal(parts[3]))


def _validate_committee_and_scores_for_decision(tx: TxContext, proj: TenderProject) -> None:
    """公示/授标前双重法定合规硬门禁：评委会人数达标且奇偶合规 + 全部有效投标人均已完成评分。"""
    policy = tx.require(BiddingPolicy, proj.policy_id)
    recusals = tx.query(RecusalDeclarationWorkItem, proj_id=proj.id)
    conflicted_experts: set[str] = set()
    for w in recusals:
        res = w.result_payload if isinstance(w.result_payload, dict) else {}
        if w.status == "REJECTED" or w.relation_hit or bool(res.get("relation_hit", False)):
            conflicted_experts.add(w.expert_id)
    active_committee = [
        ea
        for ea in tx.query(ExpertAssignment, proj_id=proj.id, status="ACCEPTED")
        if ea.expert_id not in conflicted_experts
    ]
    if len(active_committee) < policy.min_evaluation_committee_members:
        raise InvariantError(
            f"当前有效在岗评标专家仅 {len(active_committee)} 人，低于政策规定的评委会最少 {policy.min_evaluation_committee_members} 人法定下限，禁止进入中标公示或授标",
            code="INSUFFICIENT_COMMITTEE_MEMBERS",
        )
    if policy.committee_parity == "odd" and len(active_committee) % 2 == 0:
        raise InvariantError(
            f"当前有效在岗评标专家为 {len(active_committee)} 人（偶数），违反单数评委会法定要求，须补抽至单数后再定标",
            code="COMMITTEE_PARITY_VIOLATION",
        )
    valid_opened = [ob for ob in tx.query(OpenedBid, proj_id=proj.id) if not ob.exceeds_control_price]
    if not valid_opened:
        raise InvariantError("本项目无未超限价的有效公开标书，无法公示或授标", code="NO_VALID_OPENED_BIDS")
    valid_scores = [s for s in tx.query(ExpertScore, proj_id=proj.id) if s.expert_id not in conflicted_experts]
    scored_orgs = {s.bidder_org for s in valid_scores}
    unscored = [ob.bidder_org for ob in valid_opened if ob.bidder_org not in scored_orgs]
    if unscored:
        raise InvariantError(
            f"有效投标人「{'、'.join(unscored)}」尚无任何评标得分记录，严禁漏评有效投标人直接公示或授标",
            code="UNSCORED_VALID_BIDDERS",
        )


public_bidding = Ontology(
    "public_bidding",
    description="政府与国企工程招投标暗标评标治理",
)


# =====================================================================
# 1. 外部确定性系统接口（由系统接线层绑定，领域层保持纯声明）
# =====================================================================
class BankEscrowApi(ServiceInterface):
    """银行保证金托管接口：执行资金冻结、原路退还与依法没收划转。"""

    @op(readonly=False, description="冻结投标保证金")
    def freeze(
        self,
        ledger_id: Annotated[str, field(description="保证金台账编号")],
        amount: Annotated[Decimal, field(description="冻结金额（元）")],
        account_no: Annotated[str, field(description="投标人单位账户")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="原路退还投标保证金")
    def refund(
        self,
        ledger_id: Annotated[str, field(description="保证金台账编号")],
        amount: Annotated[Decimal, field(description="退还金额（元）")],
        account_no: Annotated[str, field(description="投标人单位账户")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...

    @op(readonly=False, description="依法没收并划转投标保证金")
    def forfeit(
        self,
        ledger_id: Annotated[str, field(description="保证金台账编号")],
        amount: Annotated[Decimal, field(description="没收金额（元）")],
        idem_key: Annotated[str, field(description="防重交易流水号")],
    ) -> dict[str, Any]: ...


class GuaranteeApi(ServiceInterface):
    """电子保函核验与注销接口：释放未中标或流标项目保函额度。"""

    @op(readonly=False, description="注销电子保函")
    def cancel(
        self,
        ledger_id: Annotated[str, field(description="保证金台账编号")],
        guarantee_no: Annotated[str, field(description="电子保函编号")],
    ) -> dict[str, Any]: ...


class PublicPlatformApi(ServiceInterface):
    """公共交易服务平台公示接口：发布招标公告、中标候选人公示、授标与流标公告。"""

    @op(readonly=False, description="发布公共交易公示")
    def publish(
        self,
        project_id: Annotated[str, field(description="招标项目编号")],
        kind: Annotated[str, field(description="公示类别")],
        payload: Annotated[dict[str, Any], field(description="公示详情")],
    ) -> dict[str, Any]: ...


# =====================================================================
# 2. 外部协作者与人工终端（收件箱与零信任对手方）
# =====================================================================
class ExpertTerminal(AgentInterface):
    """评标专家终端：接收回避声明待办并提交个人利害关系核查回执。"""

    @skill()
    def submit_recusal_declaration(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """评标专家在评标前签报利害关系回避声明。"""
        ...


class SupervisorTerminal(AgentInterface):
    """纪检监管终端：接收保证金锁定、依法没收、缺口预警与质疑投诉监督工单。"""

    @skill()
    def review_supervision_alert(self, summary: str, detail: dict[str, Any]) -> dict[str, Any]:
        """阅知并登记招投标重大合规监管事项。"""
        ...


class BidderTerminal(AgentInterface):
    """外部投标人终端：仅接收公开公告与结果通知，物理隔离内部账套。"""

    @skill()
    def notify_bidding_event(self, project_id: str, event_type: str, message: str) -> dict[str, Any]:
        """向外部投标人发送开标、流标或结果通知。"""
        ...


public_bidding.use(BankEscrowApi)
public_bidding.use(GuaranteeApi)
public_bidding.use(PublicPlatformApi)
public_bidding.use(ExpertTerminal, trust="organ")
public_bidding.use(SupervisorTerminal, trust="organ")
public_bidding.use(BidderTerminal, trust="counterparty")


# =====================================================================
# 3. 结构化回执值对象（用于收件箱协作表单）
# =====================================================================
class RecusalDeclarationReceipt(Value):
    """评标专家回避声明回执。"""

    declared_clear: bool = field(default=True, description="本人确认与所有投标人无利害关系")
    relation_hit: bool = field(default=False, description="是否命中亲属/任职/持股等应回避情形")
    relation_note: str = field(default="经自查无应回避利害关系", description="回避核查说明")


class ComplaintReviewReceipt(Value):
    """投诉质疑复核回执。"""

    upheld: bool = field(default=False, description="质疑是否成立")
    conclusion: str = field(default="经核查异议不成立，维持原评标流程", description="复核结论意见")


class SupervisionAckReceipt(Value):
    """纪检监管阅知回执。"""

    acknowledged: bool = field(default=True, description="已阅知并记入监管台账")
    directive: str = field(default="按法定程序合规推进并留痕", description="监管处置意见")


# =====================================================================
# 4. 核心业务对象（主档 / 单据 / 台账 / 协作待办）
# =====================================================================
@public_bidding.entity(kind="master")
class BiddingPolicy(Entity):
    """招标评标政策参数：锁定最低 3 家投标人与 5 人以上单数评委会法定红线。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="POL-", description="政策编号")
    policy_name: str = field(default="默认国企工程招投标规则", description="政策名称")
    min_valid_bidders: int = field(default=3, description="最低有效投标人家数")
    legal_floor: int = field(default=3, description="法定最低家数下限")
    min_evaluation_committee_members: int = field(default=5, description="评标委员会最少人数")
    committee_parity: str = field(
        default="odd",
        choices=("odd", "any"),
        choice_labels={"odd": "单数", "any": "不限"},
        description="评委会人数奇偶要求",
    )
    statutory_lock: bool = field(default=True, description="法定红线锁定")
    allow_manual_continue_open: bool = field(default=False, description="允许人工强行开标")
    effective_from: datetime | None = field(default=None, nullable=True, description="生效时间")
    effective_to: datetime | None = field(default=None, nullable=True, description="失效时间")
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


@public_bidding.entity(kind="master")
class TenderProject(Entity):
    """招标项目主档：承载从立项公告、暗标开标、评标公示到授标或流标的全生命周期。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="PRJ-", description="项目编号")
    name: str = field(description="项目名称")
    control_price: Decimal = field(default=_ZERO, description="最高投标限价（元）")
    open_at: datetime = field(description="法定开标时间")
    policy_id: Ref[BiddingPolicy] = field(index=True, description="适用招投标政策")
    winner_org: str | None = field(default=None, nullable=True, description="拟中标/中标单位")
    award_price: Decimal | None = field(default=None, nullable=True, description="中标金额（元）")
    paused_from_status: str | None = field(default=None, nullable=True, description="质疑暂停前阶段")
    status: str = field(
        default="DRAFT",
        choices=(
            "DRAFT",
            "PUBLISHED",
            "BIDDING",
            "OPENED",
            "EVALUATING",
            "PUBLIC_NOTICE",
            "AWARDED",
            "STREAMED",
            "DISPUTE_PAUSE",
        ),
        choice_labels={
            "DRAFT": "立项草稿",
            "PUBLISHED": "已发公告",
            "BIDDING": "投标中",
            "OPENED": "已开标",
            "EVALUATING": "评标中",
            "PUBLIC_NOTICE": "中标公示中",
            "AWARDED": "已授标",
            "STREAMED": "已流标",
            "DISPUTE_PAUSE": "质疑暂停",
        },
        description="项目阶段",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "DRAFT": ("PUBLISHED",),
        "PUBLISHED": ("BIDDING", "STREAMED"),
        "BIDDING": ("OPENED", "STREAMED", "DISPUTE_PAUSE"),
        "OPENED": ("EVALUATING", "STREAMED", "DISPUTE_PAUSE"),
        "EVALUATING": ("PUBLIC_NOTICE", "AWARDED", "STREAMED", "DISPUTE_PAUSE"),
        "PUBLIC_NOTICE": ("AWARDED", "EVALUATING", "STREAMED", "DISPUTE_PAUSE"),
        "AWARDED": ("DISPUTE_PAUSE",),
        "DISPUTE_PAUSE": ("BIDDING", "OPENED", "EVALUATING", "PUBLIC_NOTICE", "AWARDED", "STREAMED"),
        "STREAMED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "DRAFT": "立项草稿",
        "PUBLISHED": "已发公告",
        "BIDDING": "投标中",
        "OPENED": "已开标",
        "EVALUATING": "评标中",
        "PUBLIC_NOTICE": "中标公示中",
        "AWARDED": "已授标",
        "STREAMED": "已流标",
        "DISPUTE_PAUSE": "质疑暂停",
    }


@public_bidding.entity(kind="document")
class SealedBid(Entity):
    """暗标密封标书：开标前机构行级隔离且标袋内容强制脱敏，解封后销毁密文并原子转入公开标书。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="SB-", description="密封标书编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    agency_org: str = field(default=DEFAULT_AGENCY_ORG, rls_tag=True, description="受理招标机构")
    sealed_payload: str | None = field(
        default=None,
        nullable=True,
        masked=True,
        description="加密密封标袋（含投标人与报价，开标前强制脱敏隐藏）",
    )
    sealed: bool = field(default=True, description="是否密封")
    status: str = field(
        default="SEALED",
        choices=("SEALED", "OPENED", "WITHDRAWN"),
        choice_labels={"SEALED": "已密封", "OPENED": "已解封", "WITHDRAWN": "已撤回"},
        description="密封状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "SEALED": ("OPENED", "WITHDRAWN"),
        "OPENED": (),
        "WITHDRAWN": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "SEALED": "已密封",
        "OPENED": "已解封",
        "WITHDRAWN": "已撤回",
    }


@public_bidding.entity(kind="document")
class OpenedBid(Entity):
    """开标后公开标书：仅在法定开标时间后凭双人授权令牌原子解封生成。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="OB-", description="公开标书编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    sealed_bid_id: Ref[SealedBid] = field(index=True, description="来源密封标书")
    bidder_org: str = field(description="投标人名称")
    quote: Decimal = field(default=_ZERO, description="公开报价（元）")
    exceeds_control_price: bool = field(default=False, description="是否超最高限价（废标标记）")
    opened_at: datetime | None = field(default=None, nullable=True, description="开标解封时间")


@public_bidding.entity(kind="ledger")
class BidBondLedger(Entity):
    """投标保证金台账：严格遵守冻结、退还、没收守恒与终态唯一性。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="BD-", description="保证金台账编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    bidder_org: str = field(description="投标人名称")
    instrument_type: str = field(
        default="CASH",
        choices=("CASH", "E_GUARANTEE"),
        choice_labels={"CASH": "银行现金托管", "E_GUARANTEE": "电子保函"},
        description="缴纳方式",
    )
    frozen_amount: Decimal = field(default=_ZERO, description="原冻结金额（元）")
    refunded_amount: Decimal = field(default=_ZERO, description="累计退还金额（元）")
    forfeited_amount: Decimal = field(default=_ZERO, description="累计没收金额（元）")
    lock_reason: str = field(default="", description="锁定或处置说明")
    status: str = field(
        default="FROZEN",
        choices=("FROZEN", "LOCKED", "REFUNDED", "FORFEITED"),
        choice_labels={
            "FROZEN": "已冻结",
            "LOCKED": "锁定待核查",
            "REFUNDED": "已退还",
            "FORFEITED": "已没收",
        },
        description="台账状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "FROZEN": ("LOCKED", "REFUNDED", "FORFEITED"),
        "LOCKED": ("FROZEN", "REFUNDED", "FORFEITED"),
        "REFUNDED": (),
        "FORFEITED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "FROZEN": "已冻结",
        "LOCKED": "锁定待核查",
        "REFUNDED": "已退还",
        "FORFEITED": "已没收",
    }


@public_bidding.entity(kind="document")
class ExpertAssignment(Entity):
    """评标专家抽取与改派留痕：完整记录邀请、接受、拒单、超期与替补改派。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="EA-", description="专家抽取编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    expert_id: str = field(description="评标专家编号/姓名")
    note: str = field(default="", description="响应或改派说明")
    status: str = field(
        default="INVITED",
        choices=("INVITED", "ACCEPTED", "DECLINED", "EXPIRED", "REASSIGNED"),
        choice_labels={
            "INVITED": "已邀请",
            "ACCEPTED": "已接受",
            "DECLINED": "已拒单",
            "EXPIRED": "超期未响应",
            "REASSIGNED": "已改派",
        },
        description="邀请状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "INVITED": ("ACCEPTED", "DECLINED", "EXPIRED"),
        "ACCEPTED": ("REASSIGNED",),
        "DECLINED": ("REASSIGNED",),
        "EXPIRED": ("REASSIGNED",),
        "REASSIGNED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "INVITED": "已邀请",
        "ACCEPTED": "已接受",
        "DECLINED": "已拒单",
        "EXPIRED": "超期未响应",
        "REASSIGNED": "已改派",
    }


@public_bidding.entity(kind="document")
class ExpertScore(Entity):
    """评标专家评分记录：入账前强制核验开标结果与已通过回避声明。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="ES-", description="评分记录编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    expert_id: str = field(description="评标专家")
    bidder_org: str = field(description="被评投标人")
    score: Decimal = field(default=_ZERO, description="评审得分（0-100）")
    comment: str = field(default="", description="评审意见")
    recusal_declared: bool = field(default=True, description="已核验无利害关系声明")


@public_bidding.entity(kind="document")
class Complaint(Entity):
    """质疑投诉单：受理后强制经历复核中并留存结案意见，未结案前阻断授标。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="CP-", description="质疑投诉编号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    complainant_org: str = field(description="提出质疑单位")
    reason: str = field(description="质疑理由")
    conclusion: str = field(default="", description="复核结案结论")
    status: str = field(
        default="OPEN",
        choices=("OPEN", "REVIEWING", "CLOSED"),
        choice_labels={"OPEN": "待受理", "REVIEWING": "复核中", "CLOSED": "已结案"},
        description="处理状态",
    )
    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "OPEN": ("REVIEWING",),
        "REVIEWING": ("CLOSED",),
        "CLOSED": (),
    }
    __state_labels__: ClassVar[dict[str, str]] = {
        "OPEN": "待受理",
        "REVIEWING": "复核中",
        "CLOSED": "已结案",
    }


@public_bidding.entity(kind="document")
class BondShortageNotice(Entity):
    """保证金不足追缴通知单：应扣划金额高于可用托管余额时自动生成差额留痕。"""

    id: str = field(primary_key=True, auto_generate=True, id_prefix="BSN-", description="追缴通知单号")
    ledger_id: Ref[BidBondLedger] = field(index=True, description="关联保证金台账")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    required_amount: Decimal = field(default=_ZERO, description="应扣划金额（元）")
    available_amount: Decimal = field(default=_ZERO, description="当前可用余额（元）")
    shortfall_amount: Decimal = field(default=_ZERO, description="差额缺口（元）")
    voucher: str = field(description="弃标/串标认定书编号")
    created_at: datetime | None = field(default=None, nullable=True, description="生成时间")


# =====================================================================
# 5. 跨岗位与外部终端协作待办（WorkItem 子类）
# =====================================================================
@public_bidding.entity
class RecusalDeclarationWorkItem(WorkItem):
    """评标专家回避声明待办：发送至评标专家终端收件箱，办结无利害关系后解锁打分。"""

    __result_model__ = RecusalDeclarationReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="REC-", description="回避声明工单号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    expert_id: str = field(description="评标专家")
    declared_clear: bool = field(default=False, description="已确认无利害关系")
    relation_hit: bool = field(default=False, description="命中应回避利害关系")
    relation_note: str = field(default="", description="回避核查说明")


@public_bidding.entity
class ComplaintReviewWorkItem(WorkItem):
    """投诉复核协同待办：投递至评标与投诉专员收件箱跟进受理和复核。"""

    __result_model__ = ComplaintReviewReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="CRW-", description="投诉复核工单号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    complaint_id: Ref[Complaint] = field(index=True, description="关联质疑投诉单")


@public_bidding.entity
class SupervisionAlertWorkItem(WorkItem):
    """纪检监管预警待办：在质疑暂停、保证金锁定/没收或差额追缴时自动抄送监管终端。"""

    __result_model__ = SupervisionAckReceipt
    item_id: str = field(primary_key=True, auto_generate=True, id_prefix="SUP-", description="监管预警工单号")
    proj_id: Ref[TenderProject] = field(index=True, description="所属招标项目")
    alert_type: str = field(
        default="COMPLAINT_FILED",
        choices=("COMPLAINT_FILED", "BOND_LOCKED", "BOND_FORFEITED", "SHORTAGE_NOTICE"),
        choice_labels={
            "COMPLAINT_FILED": "质疑暂停预警",
            "BOND_LOCKED": "保证金锁定核查",
            "BOND_FORFEITED": "保证金依法没收",
            "SHORTAGE_NOTICE": "保证金差额追缴",
        },
        description="预警类别",
    )
    detail_note: str = field(default="", description="预警详情")


# =====================================================================
# 6. 全局业务红线（@invariant）
# =====================================================================
@public_bidding.invariant
def inv_bond_conservation(ctx: ReadContext) -> None:
    """保证金资金守恒：累计退还与没收均不得为负、合计不得超过原冻结金额，且退还与没收互斥。"""
    for row in ctx.query(BidBondLedger):
        if row.frozen_amount <= _ZERO or row.refunded_amount < _ZERO or row.forfeited_amount < _ZERO:
            raise InvariantError("保证金金额不得为负数或零冻结", code="BOND_AMOUNT_INVALID")
        if row.refunded_amount + row.forfeited_amount > row.frozen_amount:
            raise InvariantError("保证金累计退还与没收之和不得超过原冻结金额", code="BOND_OVERFLOW")
        if row.refunded_amount > _ZERO and row.forfeited_amount > _ZERO:
            raise InvariantError("同一笔保证金不得同时退还与没收", code="BOND_TERMINAL_UNIQUE")


@public_bidding.invariant
def inv_policy_floor(ctx: ReadContext) -> None:
    """政策法定下限锁定：最低有效投标人不少于 3 家、评委会不少于 5 人且单数、禁止人工强行开标。"""
    for p in ctx.query(BiddingPolicy):
        if p.legal_floor < 3 or p.min_valid_bidders < p.legal_floor:
            raise InvariantError("最低有效投标人家数不得低于法定 3 家下限", code="POLICY_FLOOR")
        if p.min_evaluation_committee_members < 5:
            raise InvariantError("评标委员会人数不得低于法定 5 人下限", code="POLICY_COMMITTEE_FLOOR")
        if p.committee_parity == "odd" and p.min_evaluation_committee_members % 2 == 0:
            raise InvariantError("评标委员会人数必须为单数（5/7/9人等）", code="POLICY_COMMITTEE_PARITY")
        if p.allow_manual_continue_open:
            raise InvariantError("法定红线禁止开启人工强行继续开标开关", code="POLICY_MANUAL_OPEN")


@public_bidding.invariant
def inv_no_award_under_complaint(ctx: ReadContext) -> None:
    """存在未结案质疑投诉的项目严禁处于已授标状态。"""
    for c in ctx.query(Complaint):
        if c.status != "CLOSED":
            proj = ctx.get(TenderProject, c.proj_id)
            if proj is not None and proj.status == "AWARDED":
                raise InvariantError("存在未结案的质疑投诉，严禁授标", code="AWARD_BLOCKED_BY_COMPLAINT")


@public_bidding.invariant
def inv_award_price_within_control(ctx: ReadContext) -> None:
    """拟中标或中标金额必须大于零且不得高于项目最高投标限价。"""
    for proj in ctx.query(TenderProject):
        if proj.award_price is not None:
            if proj.award_price <= _ZERO or proj.award_price > proj.control_price:
                raise InvariantError("中标金额必须大于零且不得超过最高投标限价", code="AWARD_EXCEEDS_CONTROL")


# =====================================================================
# 7. 内部业务岗位（职责分离 + 中文岗位操作指引）
# =====================================================================
@public_bidding.role
class TenderOwnerRole(Role):
    """招标项目负责人：负责政策配置、项目立项公告、启动投标与评标、抽取专家、中标公示及最终授标。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.create_policy",
        "BiddingService.update_policy",
        "BiddingService.retire_policy",
        "BiddingService.create_project",
        "BiddingService.publish_project",
        "BiddingService.start_bidding",
        "BiddingService.start_evaluation",
        "BiddingService.invite_expert",
        "BiddingService.reassign_expert",
        "BiddingService.start_public_notice",
        "BiddingService.award",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole", "OpenHostRole")

    @sop(trigger="招标项目负责人操作指引")
    def guide(self) -> str:
        """按序推进项目全周期：1）配置招投标政策（法定不少于3家投标人、5人以上单数评委会）；2）立项并设定最高投标限价与法定开标时间；3）发布招标公告并启动投标；4）待开标主持人完成原子开标后，启动评标并抽取/改派评标专家；5）评标完成后发布中标候选人公示；6）确认无未结案质疑后办理正式授标。本岗位严禁越权解封暗标或操作保证金出账。"""
        return "按序推进项目立项、公告、评标、公示与授标。"


@public_bidding.role
class BidderAgentRole(Role):
    """投标受理专员：代表外部投标人登记密封标书、开标前撤回标书及提出质疑投诉。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.submit_sealed_bid",
        "BiddingService.withdraw_sealed_bid",
        "BiddingService.file_complaint",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplaintOfficerRole",)

    @sop(trigger="投标受理专员操作指引")
    def guide(self) -> str:
        """1）仅在项目处于投标中阶段受理暗标密封标书，系统自动加密隐藏投标人名称与报价；2）同一投标人对同一项目仅保留一份有效密封标书，重投须先在开标截止前核验原单位名撤回；3）对评标或公示结果存在异议时提交质疑投诉，系统自动暂停授标与保证金退还并抄送监管。"""
        return "仅在投标阶段受理或撤回暗标，异议期间及时登记质疑。"


@public_bidding.role
class BondCustodianRole(Role):
    """保证金托管专员：负责保证金登记冻结与合规原路退还/保函注销。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.deposit_bond",
        "BiddingService.refund_bond",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole",)

    @sop(trigger="保证金托管专员操作指引")
    def guide(self) -> str:
        """1）项目发公告或投标中阶段登记投标保证金：银行现金自动联动银行冻结，电子保函登记托管台账；2）退还时现金自动原路退回、电子保函自动注销；3）项目处于质疑暂停期或保证金被合规岗锁定时严禁退还，已终态台账二次退还将被硬拦截。"""
        return "合规登记冻结与原路退还保证金，严守暂停与锁定红线。"


@public_bidding.role
class OpenHostRole(Role):
    """开标主持人：在法定开标时间后凭双人授权令牌原子解封暗标，家数不足则执行流标。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.open_bids",
        "BiddingService.stream_project",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole",)

    @sop(trigger="开标主持人操作指引")
    def guide(self) -> str:
        """1）核验是否已到达法定开标时间，未到点严禁解封；2）输入双人授权开标令牌执行原子开标，系统自动校验有效投标人不少于法定家数并标出超最高限价废标单位；3）若有效投标人不足法定下限，立即执行流标并自动全额退还已冻结保证金与注销电子保函。"""
        return "到点凭双人令牌原子开标，家数不足依法流标退还保证金。"


@public_bidding.role
class ComplaintOfficerRole(Role):
    """评标与投诉专员：负责登记专家接拒单、发起专家回避声明、录入评标得分及受理复核质疑投诉。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.accept_expert_invitation",
        "BiddingService.decline_expert_invitation",
        "BiddingService.create_recusal_declaration",
        "BiddingService.apply_recusal_receipt",
        "BiddingService.submit_score",
        "BiddingService.file_complaint",
        "BiddingService.start_review",
        "BiddingService.close_complaint",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("ComplianceRole",)

    @sop(trigger="评标与投诉专员操作指引")
    def guide(self) -> str:
        """1）登记评标专家接受或拒单响应；2）评标打分前先为参评专家发起回避声明待办，等待专家在评标专家终端收件箱签报无利害关系后再录入评分（超最高限价废标单位禁止打分）；3）收到质疑投诉待办后先点击开始复核，查实后填写结论结案。"""
        return "严守先回避后打分红线，按序受理并复核质疑投诉。"


@public_bidding.role
class ComplianceRole(Role):
    """合规复核专员：独立执行保证金锁定/解锁/依法没收与差额追缴、标记专家超期及投诉复核终审。"""

    allowed_actions: ClassVar[tuple[str, ...]] = (
        "BiddingService.lock_bond",
        "BiddingService.unlock_bond",
        "BiddingService.forfeit_bond",
        "BiddingService.forfeit_bond_with_shortage",
        "BiddingService.expire_expert_invitation",
        "BiddingService.apply_recusal_receipt",
        "BiddingService.close_complaint",
    )
    can_delegate_to: ClassVar[tuple[str, ...]] = ("BondCustodianRole",)

    @sop(trigger="合规复核专员操作指引")
    def guide(self) -> str:
        """与招标制单、专家接拒单和评标打分严格职责分离（二道防线）：1）发现串标、弃标线索时先锁定保证金阻断退还，核查排除嫌疑后再解锁；2）凭《弃标/串标认定书》依法没收保证金，余额不足时自动出具差额追缴通知单并抄送纪检监管终端；3）标记超期未响应专家、核销回避回执与复核终审质疑结案。"""
        return "独立履行二道防线合规复核与保证金处置权责，不兼办一线经办与打分授标。"


# =====================================================================
# 8. 核心业务服务（中文表单描述 + Ref 下拉选择器）
# =====================================================================
@public_bidding.service
class BiddingService(Service):
    """招投标全生命周期受控业务服务。"""

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def create_policy(
        self,
        tx: TxContext,
        *,
        policy_name: Annotated[str, field(default="国企工程公开招标标准政策", description="政策名称")] = "国企工程公开招标标准政策",
        min_valid_bidders: Annotated[int, field(default=3, description="最低有效投标人家数（法定不少于3家）")] = 3,
        min_evaluation_committee_members: Annotated[int, field(default=5, description="评标委员会最少人数（法定不少于5人且为单数）")] = 5,
    ) -> dict[str, Any]:
        """创建招投标政策参数：默认锁定最低 3 家投标人与 5 人单数评委会。"""
        p = BiddingPolicy(
            policy_name=policy_name.strip() or "国企工程公开招标标准政策",
            min_valid_bidders=min_valid_bidders,
            legal_floor=3,
            min_evaluation_committee_members=min_evaluation_committee_members,
            committee_parity="odd",
            statutory_lock=True,
            allow_manual_continue_open=False,
            effective_from=_as_utc(tx.now),
        )
        tx.add(p)
        return {"policy_id": p.id, "policy_name": p.policy_name}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def update_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(BiddingPolicy, status="ACTIVE"), field(description="招投标政策")],
        min_valid_bidders: Annotated[int, field(default=3, description="调整后最低有效投标人家数")] = 3,
        min_evaluation_committee_members: Annotated[int, field(default=5, description="调整后评标委员会最少人数")] = 5,
        allow_manual_continue_open: Annotated[bool, field(default=False, description="是否尝试开启人工强行开标（红线禁止）")] = False,
    ) -> dict[str, Any]:
        """调整招投标政策参数：严守法定红线下限，违规调整自动阻断。"""
        p = tx.require(BiddingPolicy, policy_id)
        if p.status != "ACTIVE":
            raise InvariantError("已废止的政策不可修改", code="POLICY_RETIRED")
        p.min_valid_bidders = min_valid_bidders
        p.min_evaluation_committee_members = min_evaluation_committee_members
        p.allow_manual_continue_open = allow_manual_continue_open
        return {
            "policy_id": p.id,
            "min_valid_bidders": p.min_valid_bidders,
            "min_evaluation_committee_members": p.min_evaluation_committee_members,
        }

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def retire_policy(
        self,
        tx: TxContext,
        *,
        policy_id: Annotated[Ref.where(BiddingPolicy, status="ACTIVE"), field(description="待废止的招投标政策")],
    ) -> dict[str, Any]:
        """废止历史招投标政策，禁止新项目继续引用。"""
        p = tx.require(BiddingPolicy, policy_id)
        if p.status != "ACTIVE":
            raise InvariantError("该政策已处于废止状态", code="POLICY_ALREADY_RETIRED")
        p.status = "RETIRED"
        p.effective_to = _as_utc(tx.now)
        return {"policy_id": p.id, "status": p.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def create_project(
        self,
        tx: TxContext,
        *,
        name: Annotated[str, field(description="招标项目名称")],
        control_price: Annotated[Decimal, field(description="最高投标限价（元）")],
        open_at: Annotated[datetime, field(description="法定开标时间")],
        policy_id: Annotated[Ref.where(BiddingPolicy, status="ACTIVE"), field(description="适用招投标政策")],
    ) -> dict[str, Any]:
        """立项创建招标项目。"""
        if not name.strip():
            raise InvariantError("项目名称不能为空", code="PROJECT_NAME_REQUIRED")
        price = _q2(control_price)
        if price <= _ZERO:
            raise InvariantError("最高投标限价必须大于零", code="CONTROL_PRICE_INVALID")
        policy = tx.require(BiddingPolicy, policy_id)
        if policy.status != "ACTIVE":
            raise InvariantError("所选政策已废止，无法用于立项", code="POLICY_NOT_ACTIVE")
        proj = TenderProject(
            name=name.strip(),
            control_price=price,
            open_at=_as_utc(open_at),
            policy_id=policy_id,
        )
        tx.add(proj)
        return {"project_id": proj.id, "name": proj.name, "status": proj.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def publish_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="DRAFT"), field(description="待发布招标项目")],
    ) -> dict[str, Any]:
        """发布招标公告并推送至公共交易平台。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "DRAFT":
            raise InvariantError("仅立项草稿状态的项目可发布招标公告", code="PUBLISH_NOT_DRAFT")
        proj.status = "PUBLISHED"
        tx.emit_service_call(
            PublicPlatformApi,
            "publish",
            params={
                "project_id": proj.id,
                "kind": "招标公告",
                "payload": {"项目名称": proj.name, "最高投标限价（元）": str(proj.control_price)},
            },
            idempotency_key=f"pub-{proj.id}",
            dead_letter_role="ComplianceRole",
        )
        return {"project_id": proj.id, "status": proj.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def start_bidding(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="PUBLISHED"), field(description="已发公告的招标项目")],
    ) -> dict[str, Any]:
        """启动投标受理阶段。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "PUBLISHED":
            raise InvariantError("仅已发公告的项目可启动投标", code="START_BIDDING_INVALID_STAGE")
        proj.status = "BIDDING"
        return {"project_id": proj.id, "status": proj.status}

    @op(readonly=False, roles=("BondCustodianRole", "admin"))
    def deposit_bond(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        bidder_org: Annotated[str, field(description="投标人单位名称")],
        amount: Annotated[Decimal, field(description="保证金金额（元）")],
        instrument_type: Annotated[
            str,
            field(
                default="CASH",
                choices=("CASH", "E_GUARANTEE"),
                choice_labels={"CASH": "银行现金托管", "E_GUARANTEE": "电子保函"},
                description="缴纳方式",
            ),
        ] = "CASH",
    ) -> dict[str, Any]:
        """登记投标保证金：现金自动联动银行托管冻结，电子保函登记台账。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("PUBLISHED", "BIDDING"):
            raise InvariantError("仅已发公告或投标中阶段允许缴纳保证金", code="DEPOSIT_STAGE_INVALID")
        org = bidder_org.strip()
        if not org:
            raise InvariantError("投标人单位名称不能为空", code="BIDDER_ORG_REQUIRED")
        amt = _q2(amount)
        if amt <= _ZERO:
            raise InvariantError("保证金金额必须大于零", code="BOND_AMOUNT_INVALID")
        existing = [
            row
            for row in tx.query(BidBondLedger, proj_id=proj.id, bidder_org=org)
            if row.status in ("FROZEN", "LOCKED")
        ]
        if existing:
            raise InvariantError(f"投标人「{org}」已在本项目存在有效托管保证金，不可重复缴纳", code="DUPLICATE_ACTIVE_BOND")
        ledger = BidBondLedger(
            proj_id=proj.id,
            bidder_org=org,
            instrument_type=instrument_type,
            frozen_amount=amt,
        )
        tx.add(ledger)
        if instrument_type == "CASH":
            tx.emit_service_call(
                BankEscrowApi,
                "freeze",
                params={"ledger_id": ledger.id, "amount": amt, "account_no": org},
                idempotency_key=f"frz-{ledger.id}",
                dead_letter_role="ComplianceRole",
            )
        return {"ledger_id": ledger.id, "status": ledger.status, "frozen_amount": str(ledger.frozen_amount)}

    @op(readonly=False, roles=("BidderAgentRole", "admin"))
    def submit_sealed_bid(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="BIDDING"), field(description="投标中的招标项目")],
        submitter_org: Annotated[str, field(description="投标人单位名称")],
        quote: Annotated[Decimal, field(description="密封投标报价（元）")],
    ) -> dict[str, Any]:
        """提交暗标密封标书：自动加密隐藏投标人名称与报价。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "BIDDING":
            raise InvariantError("仅投标中阶段允许提交密封标书", code="BID_STAGE_INVALID")
        org = submitter_org.strip()
        if not org:
            raise InvariantError("投标人单位名称不能为空", code="BIDDER_ORG_REQUIRED")
        if "::" in org:
            raise InvariantError("投标人单位名称不得包含保留分隔符", code="BIDDER_ORG_INVALID")
        q = _q2(quote)
        if q <= _ZERO:
            raise InvariantError("投标报价必须大于零", code="BID_QUOTE_INVALID")
        active_bids = tx.query(SealedBid, proj_id=proj.id, status="SEALED")
        if any(_unpack_sealed_envelope(b.sealed_payload)[1] == org for b in active_bids):
            raise InvariantError(f"投标人「{org}」已提交有效密封标书，请先撤回原标书后再重投", code="DUPLICATE_SEALED_BID")
        agency = str(tx.actor.rls_tags.get("agency_org") or DEFAULT_AGENCY_ORG)
        sb = SealedBid(
            proj_id=proj.id,
            agency_org=agency,
            sealed_payload=_pack_sealed_envelope(proj.id, org, q),
            sealed=True,
        )
        tx.add(sb)
        return {"sealed_bid_id": sb.id, "status": sb.status}

    @op(readonly=False, roles=("BidderAgentRole", "admin"))
    def withdraw_sealed_bid(
        self,
        tx: TxContext,
        *,
        sealed_bid_id: Annotated[Ref.where(SealedBid, status="SEALED"), field(description="已密封的标书编号")],
        submitter_org: Annotated[str, field(description="原投标单位名称（核验身份）")],
    ) -> dict[str, Any]:
        """开标前核验原投标单位名称并撤回密封标书。"""
        sb = tx.require(SealedBid, sealed_bid_id)
        if sb.status != "SEALED":
            raise InvariantError("仅密封状态标书可撤回", code="WITHDRAW_NOT_SEALED")
        proj = tx.require(TenderProject, sb.proj_id)
        if proj.status != "BIDDING":
            raise InvariantError("项目已结束投标受理，禁止撤回标书", code="WITHDRAW_STAGE_INVALID")
        if _as_utc(tx.now) >= _as_utc(proj.open_at):
            raise InvariantError("已到达开标截止时间，禁止撤回标书", code="WITHDRAW_AFTER_DEADLINE")
        _, orig_org, _ = _unpack_sealed_envelope(sb.sealed_payload)
        if orig_org != submitter_org.strip():
            raise InvariantError("核验失败：所填单位名称与原密封标书提交人不符", code="WITHDRAW_ORG_MISMATCH")
        sb.status = "WITHDRAWN"
        sb.sealed = False
        sb.sealed_payload = None
        return {"sealed_bid_id": sb.id, "status": sb.status}

    @op(readonly=False, roles=("OpenHostRole", "admin"))
    def open_bids(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="BIDDING"), field(description="待开标招标项目")],
        dual_token: Annotated[str, field(description="双人授权开标令牌（如 DUAL-2026-OK）")],
    ) -> dict[str, Any]:
        """原子开标：校验法定开标时间、有效投标人家数与双人令牌，统一解封并生成公开标书。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "BIDDING":
            raise InvariantError("仅投标中状态的项目可执行开标", code="OPEN_STAGE_INVALID")
        policy = tx.require(BiddingPolicy, proj.policy_id)
        if _as_utc(tx.now) < _as_utc(proj.open_at):
            raise InvariantError("未到达法定开标时间，严禁提前解封暗标", code="OPEN_TOO_EARLY")
        if not dual_token.strip():
            raise InvariantError("缺少双人授权开标令牌，禁止解封", code="DUAL_TOKEN_REQUIRED")
        sealed = tx.query(SealedBid, proj_id=proj.id, status="SEALED")
        if len(sealed) < policy.min_valid_bidders:
            raise InvariantError(
                f"有效密封投标人仅 {len(sealed)} 家，低于法定 {policy.min_valid_bidders} 家下限，须执行流标",
                code="INSUFFICIENT_BIDDERS",
            )
        over_cnt = 0
        for sb in sealed:
            _, bidder_org, bid_quote = _unpack_sealed_envelope(sb.sealed_payload)
            sb.status = "OPENED"
            sb.sealed = False
            sb.sealed_payload = None
            over = bid_quote > proj.control_price
            if over:
                over_cnt += 1
            ob = OpenedBid(
                proj_id=proj.id,
                sealed_bid_id=sb.id,
                bidder_org=bidder_org,
                quote=bid_quote,
                exceeds_control_price=over,
                opened_at=_as_utc(tx.now),
            )
            tx.add(ob)
        proj.status = "OPENED"
        return {
            "project_id": proj.id,
            "opened_count": len(sealed),
            "over_control_price_count": over_cnt,
            "status": proj.status,
        }

    @op(readonly=False, roles=("OpenHostRole", "admin"))
    def stream_project(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        reason: Annotated[str, field(default="有效投标人不足法定家数，依法流标", description="流标原因")] = "有效投标人不足法定家数，依法流标",
    ) -> dict[str, Any]:
        """依法流标并释放保证金：自动退还已冻结现金保证金并注销电子保函。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("PUBLISHED", "BIDDING", "OPENED", "EVALUATING", "PUBLIC_NOTICE", "DISPUTE_PAUSE"):
            raise InvariantError("当前项目状态不可执行流标", code="STREAM_STAGE_INVALID")
        proj.status = "STREAMED"
        refunded_count = 0
        for ledger in tx.query(BidBondLedger, proj_id=proj.id, status="FROZEN"):
            ledger.refunded_amount = ledger.frozen_amount
            ledger.status = "REFUNDED"
            ledger.lock_reason = f"项目流标自动退还：{reason}"
            refunded_count += 1
            if ledger.instrument_type == "CASH":
                tx.emit_service_call(
                    BankEscrowApi,
                    "refund",
                    params={
                        "ledger_id": ledger.id,
                        "amount": ledger.frozen_amount,
                        "account_no": ledger.bidder_org,
                        "idem_key": f"ref-{ledger.id}",
                    },
                    idempotency_key=f"ref-{ledger.id}",
                    dead_letter_role="ComplianceRole",
                )
            else:
                tx.emit_service_call(
                    GuaranteeApi,
                    "cancel",
                    params={"ledger_id": ledger.id, "guarantee_no": f"GUAR-{ledger.id}"},
                    idempotency_key=f"can-{ledger.id}",
                    dead_letter_role="ComplianceRole",
                )
        tx.emit_service_call(
            PublicPlatformApi,
            "publish",
            params={"project_id": proj.id, "kind": "流标公告", "payload": {"流标原因": reason}},
            idempotency_key=f"stream-{proj.id}",
            dead_letter_role="ComplianceRole",
        )
        return {"project_id": proj.id, "status": proj.status, "refunded_bonds": refunded_count}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def start_evaluation(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="OPENED"), field(description="已开标的招标项目")],
    ) -> dict[str, Any]:
        """启动评标阶段：仅已开标项目可执行。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "OPENED":
            raise InvariantError("仅已开标状态的项目可进入评标阶段", code="EVALUATION_STAGE_INVALID")
        proj.status = "EVALUATING"
        return {"project_id": proj.id, "status": proj.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def invite_expert(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        expert_id: Annotated[str, field(description="评标专家编号/姓名（如 孙教授）")],
    ) -> dict[str, Any]:
        """抽取并邀请评标专家。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("BIDDING", "OPENED", "EVALUATING"):
            raise InvariantError("仅投标中、已开标或评标中阶段可抽取专家", code="INVITE_STAGE_INVALID")
        exp = expert_id.strip()
        if not exp:
            raise InvariantError("评标专家编号/姓名不能为空", code="EXPERT_ID_REQUIRED")
        existing = [
            a
            for a in tx.query(ExpertAssignment, proj_id=proj.id, expert_id=exp)
            if a.status in ("INVITED", "ACCEPTED")
        ]
        if existing:
            raise InvariantError(f"专家「{exp}」已在本项目有效邀请/在岗名单中", code="DUPLICATE_EXPERT_INVITE")
        ea = ExpertAssignment(proj_id=proj.id, expert_id=exp, note="随机抽取邀请")
        tx.add(ea)
        return {"assignment_id": ea.id, "expert_id": ea.expert_id, "status": ea.status}

    @op(readonly=False, roles=("ComplaintOfficerRole", "admin"))
    def accept_expert_invitation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="INVITED"), field(description="待确认的专家抽取记录")],
    ) -> dict[str, Any]:
        """登记评标专家接受邀请。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "INVITED":
            raise InvariantError("仅已邀请状态的专家记录可登记接受", code="ACCEPT_NOT_INVITED")
        ea.status = "ACCEPTED"
        ea.note = "专家已确认参评"
        return {"assignment_id": ea.id, "status": ea.status}

    @op(readonly=False, roles=("ComplaintOfficerRole", "admin"))
    def decline_expert_invitation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="INVITED"), field(description="待确认的专家抽取记录")],
        reason: Annotated[str, field(description="专家拒单原因")],
    ) -> dict[str, Any]:
        """登记评标专家拒单并保留留痕。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "INVITED":
            raise InvariantError("仅已邀请状态的专家记录可登记拒单", code="DECLINE_NOT_INVITED")
        if not reason.strip():
            raise InvariantError("专家拒单必须填写具体理由", code="DECLINE_REASON_REQUIRED")
        ea.status = "DECLINED"
        ea.note = f"拒单：{reason.strip()}"
        return {"assignment_id": ea.id, "status": ea.status}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def expire_expert_invitation(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="INVITED"), field(description="超期未响应的专家记录")],
    ) -> dict[str, Any]:
        """标记评标专家超期未响应。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "INVITED":
            raise InvariantError("仅已邀请状态的专家记录可标记超期", code="EXPIRE_NOT_INVITED")
        ea.status = "EXPIRED"
        ea.note = "超过规定时限未响应"
        return {"assignment_id": ea.id, "status": ea.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def reassign_expert(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref[ExpertAssignment], field(description="需改派的原专家记录")],
        new_expert_id: Annotated[str, field(description="替补评标专家编号/姓名")],
        reason: Annotated[str, field(description="改派原因说明")],
    ) -> dict[str, Any]:
        """替补改派评标专家：保留原记录不可删除，为替补专家生成邀请记录。"""
        old = tx.require(ExpertAssignment, assignment_id)
        proj = tx.require(TenderProject, old.proj_id)
        if proj.status not in ("BIDDING", "OPENED", "EVALUATING"):
            raise InvariantError("仅投标/开标/评标阶段可改派专家", code="REASSIGN_STAGE_INVALID")
        if old.status not in ("ACCEPTED", "DECLINED", "EXPIRED"):
            raise InvariantError("仅已接受、已拒单或超期未响应记录允许改派", code="REASSIGN_STATE_INVALID")
        new_exp = new_expert_id.strip()
        if not new_exp or new_exp == old.expert_id:
            raise InvariantError("替补专家不能为空且不得与原专家相同", code="REASSIGN_EXPERT_INVALID")
        if not reason.strip():
            raise InvariantError("改派专家必须填写留痕原因", code="REASSIGN_REASON_REQUIRED")
        old.status = "REASSIGNED"
        old.note = f"{old.note}；已改派给「{new_exp}」：{reason.strip()}".strip("；")
        sub = ExpertAssignment(
            proj_id=old.proj_id,
            expert_id=new_exp,
            status="INVITED",
            note=f"替补「{old.expert_id}」：{reason.strip()}",
        )
        tx.add(sub)
        return {
            "old_assignment_id": old.id,
            "new_assignment_id": sub.id,
            "new_expert_id": sub.expert_id,
            "status": sub.status,
        }

    @op(readonly=False, roles=("ComplaintOfficerRole", "admin"))
    def create_recusal_declaration(
        self,
        tx: TxContext,
        *,
        assignment_id: Annotated[Ref.where(ExpertAssignment, status="ACCEPTED"), field(description="已接受邀请的评标专家")],
        assignee_actor_id: Annotated[str, field(description="定向签报专家终端账号（仅本人可见可签）")],
    ) -> dict[str, Any]:
        """发起评标专家回避声明待办：仅对已接受邀请的专家定向派发至其个人终端收件箱。"""
        ea = tx.require(ExpertAssignment, assignment_id)
        if ea.status != "ACCEPTED":
            raise InvariantError("仅已接受邀请的评标专家方可发起回避声明", code="EXPERT_NOT_ACCEPTED")
        proj = tx.require(TenderProject, ea.proj_id)
        if proj.status not in ("OPENED", "EVALUATING"):
            raise InvariantError("仅已开标或评标中阶段可发起回避声明", code="RECUSAL_STAGE_INVALID")
        assignee = assignee_actor_id.strip()
        if not assignee:
            raise InvariantError("必须指定专家本人终端账号，禁止无主广播派发", code="EXPERT_ASSIGNEE_REQUIRED")
        existing = [
            w
            for w in tx.query(RecusalDeclarationWorkItem, proj_id=proj.id, expert_id=ea.expert_id)
            if w.status in ("OPEN", "IN_PROGRESS", "COMPLETED")
        ]
        if existing:
            raise InvariantError(f"专家「{ea.expert_id}」已存在有效的回避声明工单，请勿重复发起", code="DUPLICATE_RECUSAL_WORKITEM")
        wi_id = tx.generate_id(RecusalDeclarationWorkItem)
        wi = RecusalDeclarationWorkItem(
            item_id=wi_id,
            proj_id=proj.id,
            expert_id=ea.expert_id,
            from_role=tx.actor.role,
            reply_role="ComplianceRole",
            to_target="ExpertTerminal",
            assignee_actor_id=assignee,
            operation="submit_recusal_declaration",
            summary=f"【回避声明】项目「{proj.name}」({proj.id}) · 请专家「{ea.expert_id}」本人核查并签报利害关系回避声明",
            payload={"项目编号": proj.id, "项目名称": proj.name, "评标专家": ea.expert_id},
        )
        tx.add(wi)
        return {"work_item_id": wi.item_id, "to_target": wi.to_target, "expert_id": ea.expert_id, "assignee_actor_id": assignee}

    @op(readonly=False, roles=("ComplianceRole", "ComplaintOfficerRole", "admin"))
    def apply_recusal_receipt(
        self,
        tx: TxContext,
        *,
        item_id: Annotated[Ref[RecusalDeclarationWorkItem], field(description="回避声明工单")],
    ) -> dict[str, Any]:
        """核销专家终端返回的回避声明回执并写回核验状态。"""
        wi = tx.require(RecusalDeclarationWorkItem, item_id)
        if wi.status not in ("COMPLETED", "REJECTED"):
            raise InvariantError("回避声明工单尚未办结，无法核销回执", code="RECUSAL_NOT_COMPLETED")
        res = wi.result_payload if isinstance(wi.result_payload, dict) else {}
        if wi.status == "REJECTED" or bool(res.get("relation_hit", False)) or not bool(res.get("declared_clear", True)):
            wi.declared_clear = False
            wi.relation_hit = True
            wi.relation_note = str(wi.resolution or res.get("relation_note") or "专家声明存在利害关系或拒签回避声明，已自动阻断评标资格")
            for ea in tx.query(ExpertAssignment, proj_id=wi.proj_id, expert_id=wi.expert_id, status="ACCEPTED"):
                ea.note = f"【已触发回避】{wi.relation_note}，请改派替补专家"
        else:
            wi.declared_clear = True
            wi.relation_hit = False
            wi.relation_note = str(res.get("relation_note") or wi.resolution or "已签报无利害关系")
        return {
            "item_id": wi.item_id,
            "declared_clear": wi.declared_clear,
            "relation_hit": wi.relation_hit,
            "relation_note": wi.relation_note,
        }

    @op(readonly=False, roles=("ComplaintOfficerRole", "admin"))
    def submit_score(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        expert_id: Annotated[str, field(description="评标专家编号/姓名")],
        bidder_org: Annotated[str, field(description="被评投标人单位名称")],
        score: Annotated[Decimal, field(description="评审得分（0-100分）")],
        comment: Annotated[str, field(default="技术与商务响应良好", description="评审意见")] = "技术与商务响应良好",
    ) -> dict[str, Any]:
        """录入专家评审得分：强制核验开标结果、限价废标与已办结回避声明。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("OPENED", "EVALUATING"):
            raise InvariantError("仅已开标或评标中阶段允许录入评分", code="SCORE_STAGE_INVALID")
        sc = _q2(score)
        if sc < _ZERO or sc > Decimal("100.00"):
            raise InvariantError("评审得分必须在 0 至 100 分之间", code="SCORE_OUT_OF_RANGE")
        org = bidder_org.strip()
        opened = tx.query(OpenedBid, proj_id=proj.id, bidder_org=org)
        if not opened:
            raise InvariantError(f"投标人「{org}」没有已解封的公开标书，禁止打分", code="OPENEDBID_REQUIRED")
        if all(ob.exceeds_control_price for ob in opened):
            raise InvariantError(f"投标人「{org}」报价超出最高投标限价已作废标处理，不得参与评分", code="BID_EXCEEDS_CONTROL_PRICE")
        exp = expert_id.strip()
        recusals = tx.query(RecusalDeclarationWorkItem, proj_id=proj.id, expert_id=exp)
        for w in recusals:
            res = w.result_payload if isinstance(w.result_payload, dict) else {}
            if w.status == "REJECTED" or w.relation_hit or bool(res.get("relation_hit", False)) or (
                w.status == "COMPLETED" and not (w.declared_clear or bool(res.get("declared_clear", False)))
            ):
                raise InvariantError(
                    f"专家「{exp}」已申报存在利害关系或拒签回避声明，已强制剥夺本项目评标资格，请先改派替补专家",
                    code="EXPERT_RECUSAL_CONFLICT",
                )
        approved = []
        for w in recusals:
            if w.status == "COMPLETED":
                res = w.result_payload if isinstance(w.result_payload, dict) else {}
                eff_clear = w.declared_clear or bool(res.get("declared_clear", False))
                eff_hit = w.relation_hit or bool(res.get("relation_hit", False))
                if eff_clear and not eff_hit:
                    approved.append(w)
        if not approved:
            raise InvariantError(
                f"专家「{exp}」尚未在专家终端完成且通过无利害关系回避声明，严禁录入评分",
                code="RECUSAL_WORKITEM_REQUIRED",
            )
        es = ExpertScore(
            proj_id=proj.id,
            expert_id=exp,
            bidder_org=org,
            score=sc,
            comment=comment.strip(),
            recusal_declared=True,
        )
        tx.add(es)
        return {"score_id": es.id, "bidder_org": es.bidder_org, "score": str(es.score)}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def start_public_notice(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref.where(TenderProject, status="EVALUATING"), field(description="评标中的招标项目")],
        winner_org: Annotated[str, field(description="拟中标候选人单位名称")],
        award_price: Annotated[Decimal, field(description="拟中标金额（元，须与公开报价一致且不超限价）")],
    ) -> dict[str, Any]:
        """发布中标候选人公示：校验评委会法定人数、全员有效标评分、公开报价与限价。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status != "EVALUATING":
            raise InvariantError("仅评标中状态的项目可发布中标候选人公示", code="PUBLIC_NOTICE_STAGE_INVALID")
        open_complaints = [c for c in tx.query(Complaint, proj_id=proj.id) if c.status != "CLOSED"]
        if open_complaints:
            raise InvariantError("存在未结案质疑投诉，禁止发布中标候选人公示", code="PUBLIC_NOTICE_BLOCKED_BY_COMPLAINT")
        _validate_committee_and_scores_for_decision(tx, proj)
        org = winner_org.strip()
        price = _q2(award_price)
        opened = tx.query(OpenedBid, proj_id=proj.id, bidder_org=org)
        if not opened:
            raise InvariantError(f"拟中标单位「{org}」未参与本项目有效开标", code="WINNER_NO_OPENED_BID")
        valid_ob = [ob for ob in opened if not ob.exceeds_control_price and _q2(ob.quote) == price]
        if not valid_ob:
            raise InvariantError("拟中标金额须与该单位有效公开报价一致且不超过最高投标限价", code="AWARD_PRICE_MISMATCH")
        scores = tx.query(ExpertScore, proj_id=proj.id, bidder_org=org)
        if not scores:
            raise InvariantError(f"拟中标单位「{org}」尚无专家评审得分记录，不可公示", code="WINNER_NO_SCORE")
        proj.winner_org = org
        proj.award_price = price
        proj.status = "PUBLIC_NOTICE"
        tx.emit_service_call(
            PublicPlatformApi,
            "publish",
            params={
                "project_id": proj.id,
                "kind": "中标候选人公示",
                "payload": {"拟中标单位": org, "拟中标金额（元）": str(price)},
            },
            idempotency_key=f"cand-{proj.id}-{org}",
            dead_letter_role="ComplianceRole",
        )
        return {"project_id": proj.id, "winner_org": proj.winner_org, "award_price": str(proj.award_price), "status": proj.status}

    @op(readonly=False, roles=("BidderAgentRole", "ComplaintOfficerRole", "admin"))
    def file_complaint(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        complainant_org: Annotated[str, field(description="提出质疑的单位名称")],
        reason: Annotated[str, field(description="质疑事项与事实理由")],
    ) -> dict[str, Any]:
        """提出质疑投诉：自动暂停项目授标与保证金退还，同步派发复核待办并预警纪检监管终端。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("BIDDING", "OPENED", "EVALUATING", "PUBLIC_NOTICE", "AWARDED", "DISPUTE_PAUSE"):
            raise InvariantError("当前项目阶段不支持提交质疑投诉", code="COMPLAINT_STAGE_INVALID")
        org = complainant_org.strip()
        if not org or not reason.strip():
            raise InvariantError("质疑单位与质疑理由均为必填项", code="COMPLAINT_INPUT_REQUIRED")
        c = Complaint(proj_id=proj.id, complainant_org=org, reason=reason.strip())
        tx.add(c)
        if proj.status != "DISPUTE_PAUSE":
            proj.paused_from_status = proj.status
            proj.status = "DISPUTE_PAUSE"
        review_wi = ComplaintReviewWorkItem(
            item_id=tx.generate_id(ComplaintReviewWorkItem),
            proj_id=proj.id,
            complaint_id=c.id,
            from_role=tx.actor.role,
            reply_role="ComplianceRole",
            to_target="ComplaintOfficerRole",
            operation="review_complaint",
            summary=f"【质疑复核】项目「{proj.name}」收到「{org}」质疑：{reason.strip()[:40]}",
            payload={"项目编号": proj.id, "项目名称": proj.name, "质疑投诉单": c.id, "质疑单位": org, "质疑理由": reason.strip()},
        )
        tx.add(review_wi)
        sup_wi = SupervisionAlertWorkItem(
            item_id=tx.generate_id(SupervisionAlertWorkItem),
            proj_id=proj.id,
            alert_type="COMPLAINT_FILED",
            detail_note=f"单位「{org}」对项目「{proj.name}」提出质疑，已自动暂停授标与保证金出账：{reason.strip()}",
            from_role=tx.actor.role,
            reply_role="ComplianceRole",
            to_target="SupervisorTerminal",
            operation="review_supervision_alert",
            summary=f"【质疑暂停预警】{proj.id} · 「{org}」提出质疑，授标已暂停",
            payload={"项目编号": proj.id, "质疑投诉单": c.id, "质疑单位": org, "质疑事项": reason.strip()},
        )
        tx.add(sup_wi)
        return {
            "complaint_id": c.id,
            "review_work_item_id": review_wi.item_id,
            "supervision_work_item_id": sup_wi.item_id,
            "project_status": proj.status,
        }

    @op(readonly=False, roles=("ComplaintOfficerRole", "admin"))
    def start_review(
        self,
        tx: TxContext,
        *,
        complaint_id: Annotated[Ref.where(Complaint, status="OPEN"), field(description="待受理质疑投诉单")],
    ) -> dict[str, Any]:
        """受理质疑投诉，状态推进至复核中并同步更新复核待办状态。"""
        c = tx.require(Complaint, complaint_id)
        if c.status != "OPEN":
            raise InvariantError("仅待受理状态的投诉单可进入复核", code="REVIEW_NOT_OPEN")
        c.status = "REVIEWING"
        for wi in tx.query(ComplaintReviewWorkItem, complaint_id=c.id):
            if wi.status == "OPEN":
                wi.status = "IN_PROGRESS"
                wi.claimed_by = tx.actor.actor_id
        return {"complaint_id": c.id, "status": c.status}

    @op(readonly=False, roles=("ComplaintOfficerRole", "ComplianceRole", "admin"))
    def close_complaint(
        self,
        tx: TxContext,
        *,
        complaint_id: Annotated[Ref.where(Complaint, status="REVIEWING"), field(description="复核中的质疑投诉单")],
        conclusion: Annotated[str, field(default="经核查异议不成立，维持原评标流程", description="复核结案结论")] = "经核查异议不成立，维持原评标流程",
        upheld: Annotated[bool, field(default=False, description="质疑是否成立（成立时公示期项目回退重评）")] = False,
    ) -> dict[str, Any]:
        """结案质疑投诉：同步销项关联复核待办，全部质疑结案后恢复项目原阶段。"""
        c = tx.require(Complaint, complaint_id)
        if c.status != "REVIEWING":
            raise InvariantError("必须先受理进入复核中状态，方可结案", code="CLOSE_NOT_REVIEWING")
        if not conclusion.strip():
            raise InvariantError("结案必须填写复核结论", code="CONCLUSION_REQUIRED")
        c.conclusion = conclusion.strip()
        c.status = "CLOSED"
        for wi in tx.query(ComplaintReviewWorkItem, complaint_id=c.id):
            if wi.status in ("OPEN", "IN_PROGRESS"):
                wi.status = "COMPLETED"
                wi.claimed_by = wi.claimed_by or tx.actor.actor_id
                wi.resolution = f"已复核结案：{c.conclusion}"
                wi.result_payload = {"upheld": upheld, "conclusion": c.conclusion}
        proj = tx.require(TenderProject, c.proj_id)
        remaining = [row for row in tx.query(Complaint, proj_id=proj.id) if row.status != "CLOSED"]
        if proj.status == "DISPUTE_PAUSE" and not remaining:
            resume = proj.paused_from_status or "EVALUATING"
            if upheld and resume == "PUBLIC_NOTICE":
                resume = "EVALUATING"
            proj.status = resume
            proj.paused_from_status = None
        return {"complaint_id": c.id, "status": c.status, "project_status": proj.status}

    @op(readonly=False, roles=("TenderOwnerRole", "admin"))
    def award(
        self,
        tx: TxContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
        winner_org: Annotated[str, field(description="中标单位名称")],
        award_price: Annotated[Decimal, field(description="最终中标金额（元）")],
    ) -> dict[str, Any]:
        """正式授标：强制校验无未结案投诉、评委会法定人数与全员有效标评分，发布中标公告。"""
        proj = tx.require(TenderProject, proj_id)
        if proj.status not in ("EVALUATING", "PUBLIC_NOTICE"):
            raise InvariantError("仅评标中或中标公示中的项目可办理授标", code="AWARD_STAGE_INVALID")
        for c in tx.query(Complaint, proj_id=proj.id):
            if c.status != "CLOSED":
                raise InvariantError("存在未结案的质疑投诉，严禁授标", code="AWARD_BLOCKED_BY_COMPLAINT")
        _validate_committee_and_scores_for_decision(tx, proj)
        org = winner_org.strip()
        price = _q2(award_price)
        if price <= _ZERO or price > proj.control_price:
            raise InvariantError("中标金额必须大于零且不得高于最高投标限价", code="AWARD_EXCEEDS_CONTROL")
        opened = tx.query(OpenedBid, proj_id=proj.id, bidder_org=org)
        if not opened or all(ob.exceeds_control_price for ob in opened):
            raise InvariantError(f"单位「{org}」无有效公开标书，禁止授标", code="WINNER_NO_OPENED_BID")
        proj.winner_org = org
        proj.award_price = price
        proj.status = "AWARDED"
        tx.emit_service_call(
            PublicPlatformApi,
            "publish",
            params={
                "project_id": proj.id,
                "kind": "中标结果公告",
                "payload": {"中标单位": org, "中标金额（元）": str(price)},
            },
            idempotency_key=f"award-{proj.id}",
            dead_letter_role="ComplianceRole",
        )
        return {"project_id": proj.id, "winner_org": proj.winner_org, "award_price": str(proj.award_price), "status": proj.status}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def lock_bond(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(BidBondLedger, status="FROZEN"), field(description="已冻结的保证金台账")],
        reason: Annotated[str, field(description="锁定核查理由（如疑似串标/弃标核查）")],
    ) -> dict[str, Any]:
        """锁定保证金待核查：锁定期间禁止退还并推送监管预警待办。"""
        ledger = tx.require(BidBondLedger, ledger_id)
        if ledger.status != "FROZEN":
            raise InvariantError("仅已冻结状态的保证金可执行锁定", code="LOCK_NOT_FROZEN")
        if not reason.strip():
            raise InvariantError("锁定保证金必须填写核查理由", code="LOCK_REASON_REQUIRED")
        ledger.status = "LOCKED"
        ledger.lock_reason = reason.strip()
        sup_wi = SupervisionAlertWorkItem(
            item_id=tx.generate_id(SupervisionAlertWorkItem),
            proj_id=ledger.proj_id,
            alert_type="BOND_LOCKED",
            detail_note=f"保证金 {ledger.id}（{ledger.bidder_org}，{ledger.frozen_amount} 元）已锁定待核查：{reason.strip()}",
            from_role=tx.actor.role,
            reply_role="ComplianceRole",
            to_target="SupervisorTerminal",
            operation="review_supervision_alert",
            summary=f"【保证金锁定核查】{ledger.id} · {ledger.bidder_org} · {ledger.frozen_amount:,.2f} 元",
            payload={"保证金台账": ledger.id, "项目编号": ledger.proj_id, "锁定核查理由": reason.strip()},
        )
        tx.add(sup_wi)
        return {"ledger_id": ledger.id, "status": ledger.status, "supervision_work_item_id": sup_wi.item_id}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def unlock_bond(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref.where(BidBondLedger, status="LOCKED"), field(description="锁定待核查的保证金台账")],
        reason: Annotated[str, field(default="经核查排除串标嫌疑，解除锁定", description="解除锁定说明")] = "经核查排除串标嫌疑，解除锁定",
    ) -> dict[str, Any]:
        """核查排除异常后解除保证金锁定，恢复为正常冻结态。"""
        ledger = tx.require(BidBondLedger, ledger_id)
        if ledger.status != "LOCKED":
            raise InvariantError("仅锁定待核查状态的保证金可解除锁定", code="UNLOCK_NOT_LOCKED")
        ledger.status = "FROZEN"
        ledger.lock_reason = f"已解锁：{reason.strip()}"
        return {"ledger_id": ledger.id, "status": ledger.status}

    @op(readonly=False, roles=("BondCustodianRole", "admin"))
    def refund_bond(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref[BidBondLedger], field(description="保证金台账")],
    ) -> dict[str, Any]:
        """合规原路退还保证金：现金原路退回银行，保函发起注销，严禁重复退还。"""
        ledger = tx.require(BidBondLedger, ledger_id)
        proj = tx.require(TenderProject, ledger.proj_id)
        if proj.status == "DISPUTE_PAUSE":
            raise InvariantError("项目处于质疑暂停期间，禁止退还保证金", code="REFUND_LOCKED_BY_DISPUTE")
        if ledger.status == "LOCKED":
            raise InvariantError("该保证金已被合规岗锁定待核查，须先解除锁定方可退还", code="REFUND_LOCKED_BY_COMPLIANCE")
        if ledger.status != "FROZEN":
            raise InvariantError("该笔保证金已进入终态，严禁重复退还", code="REFUND_DUPLICATE")
        ledger.refunded_amount = ledger.frozen_amount
        ledger.status = "REFUNDED"
        if ledger.instrument_type == "CASH":
            tx.emit_service_call(
                BankEscrowApi,
                "refund",
                params={
                    "ledger_id": ledger.id,
                    "amount": ledger.frozen_amount,
                    "account_no": ledger.bidder_org,
                    "idem_key": f"ref-{ledger.id}",
                },
                idempotency_key=f"ref-{ledger.id}",
                dead_letter_role="ComplianceRole",
            )
        else:
            tx.emit_service_call(
                GuaranteeApi,
                "cancel",
                params={"ledger_id": ledger.id, "guarantee_no": f"GUAR-{ledger.id}"},
                idempotency_key=f"can-{ledger.id}",
                dead_letter_role="ComplianceRole",
            )
        return {"ledger_id": ledger.id, "status": ledger.status, "refunded_amount": str(ledger.refunded_amount)}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def forfeit_bond(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref[BidBondLedger], field(description="保证金台账")],
        voucher: Annotated[str, field(description="《弃标/串标认定书》编号")],
    ) -> dict[str, Any]:
        """依法全额没收保证金：凭《弃标/串标认定书》没收并抄送监管终端。"""
        ledger = tx.require(BidBondLedger, ledger_id)
        v = voucher.strip()
        if not v:
            raise InvariantError("依法没收保证金必须填写《弃标/串标认定书》编号", code="VOUCHER_REQUIRED")
        if ledger.status not in ("FROZEN", "LOCKED"):
            raise InvariantError("保证金已进入终态，禁止重复没收", code="FORFEIT_DUPLICATE")
        ledger.forfeited_amount = ledger.frozen_amount
        ledger.status = "FORFEITED"
        ledger.lock_reason = f"依法没收（凭证：{v}）"
        if ledger.instrument_type == "CASH":
            tx.emit_service_call(
                BankEscrowApi,
                "forfeit",
                params={"ledger_id": ledger.id, "amount": ledger.frozen_amount, "idem_key": f"forf-{ledger.id}"},
                idempotency_key=f"forf-{ledger.id}",
                dead_letter_role="ComplianceRole",
            )
        sup_wi = SupervisionAlertWorkItem(
            item_id=tx.generate_id(SupervisionAlertWorkItem),
            proj_id=ledger.proj_id,
            alert_type="BOND_FORFEITED",
            detail_note=f"依据认定书 {v}，已依法没收「{ledger.bidder_org}」保证金 {ledger.frozen_amount} 元",
            from_role=tx.actor.role,
            reply_role="ComplianceRole",
            to_target="SupervisorTerminal",
            operation="review_supervision_alert",
            summary=f"【保证金没收备案】{ledger.id} · {ledger.bidder_org} · {ledger.frozen_amount:,.2f} 元",
            payload={"保证金台账": ledger.id, "认定书编号": v, "没收金额（元）": str(ledger.frozen_amount)},
        )
        tx.add(sup_wi)
        return {"ledger_id": ledger.id, "status": ledger.status, "forfeited_amount": str(ledger.forfeited_amount)}

    @op(readonly=False, roles=("ComplianceRole", "admin"))
    def forfeit_bond_with_shortage(
        self,
        tx: TxContext,
        *,
        ledger_id: Annotated[Ref[BidBondLedger], field(description="保证金台账")],
        required_amount: Annotated[Decimal, field(description="应扣划追缴总金额（元）")],
        voucher: Annotated[str, field(description="《弃标/串标认定书》编号")],
    ) -> dict[str, Any]:
        """按额没收或出具差额追缴单：余额不足时锁定台账并登记追缴缺口。"""
        ledger = tx.require(BidBondLedger, ledger_id)
        v = voucher.strip()
        if not v:
            raise InvariantError("缺少《弃标/串标认定书》编号", code="VOUCHER_REQUIRED")
        if ledger.status not in ("FROZEN", "LOCKED"):
            raise InvariantError("保证金已进入终态，禁止没收", code="FORFEIT_DUPLICATE")
        req = _q2(required_amount)
        if req <= _ZERO:
            raise InvariantError("应扣划金额必须大于零", code="FORFEIT_AMOUNT_INVALID")
        available = _q2(ledger.frozen_amount - ledger.refunded_amount - ledger.forfeited_amount)
        if available < req:
            shortfall = _q2(req - available)
            if ledger.status == "FROZEN":
                ledger.status = "LOCKED"
            ledger.lock_reason = f"余额不足待追缴差额 {shortfall} 元（凭证：{v}）"
            notice = BondShortageNotice(
                ledger_id=ledger.id,
                proj_id=ledger.proj_id,
                required_amount=req,
                available_amount=available,
                shortfall_amount=shortfall,
                voucher=v,
                created_at=_as_utc(tx.now),
            )
            tx.add(notice)
            sup_wi = SupervisionAlertWorkItem(
                item_id=tx.generate_id(SupervisionAlertWorkItem),
                proj_id=ledger.proj_id,
                alert_type="SHORTAGE_NOTICE",
                detail_note=f"「{ledger.bidder_org}」应扣划 {req} 元，当前可用 {available} 元，差额 {shortfall} 元，已出具追缴单 {notice.id}",
                from_role=tx.actor.role,
                reply_role="ComplianceRole",
                to_target="SupervisorTerminal",
                operation="review_supervision_alert",
                summary=f"【保证金差额追缴】{notice.id} · 缺口 {shortfall:,.2f} 元",
                payload={"追缴通知单": notice.id, "保证金台账": ledger.id, "差额缺口（元）": str(shortfall)},
            )
            tx.add(sup_wi)
            return {
                "shortage_notice_id": notice.id,
                "available_amount": str(available),
                "shortfall_amount": str(shortfall),
                "ledger_status": ledger.status,
            }
        ledger.forfeited_amount = _q2(ledger.forfeited_amount + req)
        ledger.status = "FORFEITED"
        ledger.lock_reason = f"依法按额没收 {req} 元（凭证：{v}）"
        if ledger.instrument_type == "CASH":
            tx.emit_service_call(
                BankEscrowApi,
                "forfeit",
                params={"ledger_id": ledger.id, "amount": req, "idem_key": f"forf-{ledger.id}"},
                idempotency_key=f"forf-{ledger.id}",
                dead_letter_role="ComplianceRole",
            )
        return {"ledger_id": ledger.id, "status": ledger.status, "forfeited_amount": str(ledger.forfeited_amount)}

    @op(
        readonly=True,
        roles=(
            "TenderOwnerRole",
            "BidderAgentRole",
            "BondCustodianRole",
            "OpenHostRole",
            "ComplaintOfficerRole",
            "ComplianceRole",
            "admin",
        ),
    )
    def inspect_project_overview(
        self,
        ctx: ReadContext,
        *,
        proj_id: Annotated[Ref[TenderProject], field(description="招标项目")],
    ) -> dict[str, Any]:
        """项目全景看板：只读汇总项目进度、开标、保证金与投诉情况。"""
        proj = ctx.get(TenderProject, proj_id)
        if proj is None:
            raise InvariantError(f"未找到招标项目 {proj_id}", code="PROJECT_NOT_FOUND")
        sealed = [s for s in ctx.query(SealedBid, proj_id=proj.id) if s.status == "SEALED"]
        opened = ctx.query(OpenedBid, proj_id=proj.id)
        bonds = ctx.query(BidBondLedger, proj_id=proj.id)
        experts = ctx.query(ExpertAssignment, proj_id=proj.id)
        scores = ctx.query(ExpertScore, proj_id=proj.id)
        complaints = ctx.query(Complaint, proj_id=proj.id)
        return {
            "项目编号": proj.id,
            "项目名称": proj.name,
            "当前阶段": TenderProject.__state_labels__.get(proj.status, proj.status),
            "最高投标限价": str(proj.control_price),
            "拟中标或中标单位": proj.winner_org or "待定",
            "中标金额": str(proj.award_price) if proj.award_price is not None else "待定",
            "当前密封标书份数": len(sealed),
            "已解封公开标书": [
                {
                    "投标人": ob.bidder_org,
                    "公开报价": str(ob.quote),
                    "是否超限价": "是（废标）" if ob.exceeds_control_price else "否（有效）",
                }
                for ob in opened
            ],
            "保证金台账数": len(bonds),
            "冻结中保证金总额": str(sum((b.frozen_amount for b in bonds if b.status in ("FROZEN", "LOCKED")), _ZERO)),
            "已邀请或接受专家数": sum(1 for e in experts if e.status in ("INVITED", "ACCEPTED")),
            "有效评分条数": len(scores),
            "未结案质疑数": sum(1 for c in complaints if c.status != "CLOSED"),
        }


# =====================================================================
# 9. 对外公开查询台（public=True：仅展示公开公告与开标后结果，零暗标泄露）
# =====================================================================
@public_bidding.service
class PublicBiddingPortal(Service):
    """对外公共交易公示查询台：面向社会公众与外部投标人提供只读招标公告与开标结果查询。"""

    public: ClassVar[bool] = True

    @op(readonly=True)
    def list_public_notices(self, ctx: ReadContext) -> list[dict[str, Any]]:
        """查询已公开发布的招标公告：立项草稿不对外可见。"""
        rows: list[dict[str, Any]] = []
        for proj in ctx.query(TenderProject):
            if proj.status == "DRAFT":
                continue
            rows.append(
                {
                    "项目编号": proj.id,
                    "项目名称": proj.name,
                    "当前阶段": TenderProject.__state_labels__.get(proj.status, proj.status),
                    "最高投标限价": str(proj.control_price),
                    "开标时间": proj.open_at.isoformat(),
                    "中标单位": proj.winner_org or "未公布",
                    "中标金额": str(proj.award_price) if proj.award_price is not None else "未公布",
                }
            )
        return rows

    @op(readonly=True)
    def list_opened_bids(
        self,
        ctx: ReadContext,
        *,
        proj_id: Annotated[str, field(description="已开标项目的项目编号（如 PRJ-001）")],
    ) -> list[dict[str, Any]]:
        """查询已开标项目的公开唱标结果：未开标项目物理不可查任何暗标。"""
        proj = ctx.get(TenderProject, proj_id)
        if proj is None or proj.status in ("DRAFT", "PUBLISHED", "BIDDING"):
            return []
        return [
            {
                "公开标书号": ob.id,
                "投标人": ob.bidder_org,
                "公开报价": str(ob.quote),
                "是否超限价": "是（废标）" if ob.exceeds_control_price else "否（有效）",
                "开标时间": ob.opened_at.isoformat() if ob.opened_at else "",
            }
            for ob in ctx.query(OpenedBid, proj_id=proj.id)
        ]
