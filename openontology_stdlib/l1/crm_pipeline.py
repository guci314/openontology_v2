"""OpenOntology Standard Library — L1 CRM & Lead-to-Opportunity Pipeline Pack (``crm_pipeline``).

Extends ``party_catalog`` monotonically (diamond-safe) and brings v1 ``std_crm``
pre-sales pipeline & customer support governance into v2 pure PIM:
* ``CrmAccount``       -- Customer account profile linking ``BusinessParty`` & ``AccountingEntity``
* ``CrmDeal``          -- Sales opportunity funnel (``prospecting -> qualification -> proposal -> negotiation -> closed_won | closed_lost``)
  with cross-entity unresolved-critical-ticket protection before closing won
* ``CrmSupportTicket`` -- Customer service ticket lifecycle (``open -> in_progress -> resolved -> closed``)
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, ClassVar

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
from .party_catalog import AccountingEntity, BusinessParty, party_catalog

_TICKET_PRIORITIES = ("low", "medium", "high", "critical")


def _q2(val: Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


crm_pipeline = Ontology(
    "std_crm_pipeline",
    description="标准客户关系与商机漏斗（CRM/L2O）：客户主档、售前商机阶段推进、赢单风控与客户服务工单闭环",
    extends=(party_catalog,),
)

mod_crm = crm_pipeline.module(
    "crm_pipeline",
    label="客户关系与商机漏斗 CRM",
    description="客户账户档案、线索到赢单商机漏斗推进、严重未结客诉赢单阻断与客服工单闭环",
)


@mod_crm.entity(kind="master", archetype="party")
class CrmAccount(Entity):
    """标准 CRM 客户账户档案：连接往来主体与法人核算边界。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "active": ("dormant", "archived"),
        "dormant": ("active", "archived"),
        "archived": (),
    }

    account_id: str = field(primary_key=True, description="客户账户编号")
    party_id: Ref[BusinessParty] = field(index=True, description="关联往来主体")
    entity_id: Ref[AccountingEntity] = field(index=True, description="归属法人核算主体")
    name: str = field(description="客户账户名称")
    industry: str = field(default="", description="所属行业")
    owner_name: str = field(default="", description="客户经理")
    status: str = field(default="active", index=True, description="客户状态")

    @action(roles=("CrmSalesManager", "admin"), description="标记客户进入休眠状态")
    def mark_dormant(self) -> None:
        if self.status != "active":
            raise InvariantError(f"客户账户 {self.account_id} 非活跃状态", code="CRM_ACCOUNT_NOT_ACTIVE")
        self.status = "dormant"

    @action(roles=("CrmSalesManager", "admin"), description="重新激活休眠客户账户")
    def reactivate(self) -> None:
        if self.status != "dormant":
            raise InvariantError(f"客户账户 {self.account_id} 非休眠状态", code="CRM_ACCOUNT_NOT_DORMANT")
        self.status = "active"

    @action(roles=("CrmSalesManager", "admin"), description="归档停用客户账户")
    def archive(self) -> None:
        if self.status == "archived":
            raise InvariantError(f"客户账户 {self.account_id} 已归档", code="CRM_ACCOUNT_ARCHIVED")
        self.status = "archived"


@mod_crm.entity(kind="document")
class CrmDeal(Entity):
    """标准 CRM 销售商机单据：覆盖线索、资质确认、报价、商务谈判到赢单/输单闭环。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "prospecting": ("qualification", "closed_lost"),
        "qualification": ("proposal", "closed_lost"),
        "proposal": ("negotiation", "closed_won", "closed_lost"),
        "negotiation": ("proposal", "closed_won", "closed_lost"),
        "closed_won": (),
        "closed_lost": (),
    }

    deal_id: str = field(primary_key=True, description="商机编号")
    account_id: Ref[CrmAccount] = field(index=True, description="关联客户账户")
    title: str = field(description="商机标题")
    expected_amount: Decimal = field(default=Decimal("0.00"), description="预计签约金额")
    loss_reason: str = field(default="", description="输单复盘原因")
    converted_order_ref: str = field(default="", index=True, description="赢单转化的销售订单号")
    status: str = field(default="prospecting", index=True, description="商机阶段")

    @action(roles=("CrmSalesManager", "admin"), description="推进或回退商机销售阶段（线索 -> 资质 -> 报价 <-> 谈判）")
    def advance_stage(self, next_stage: str, expected_amount: Decimal | None = None) -> None:
        allowed = {
            "prospecting": ("qualification",),
            "qualification": ("proposal",),
            "proposal": ("negotiation",),
            "negotiation": ("proposal",),
        }.get(self.status, ())
        if next_stage not in allowed:
            raise InvariantError(
                f"商机 {self.deal_id} 无法从阶段 {self.status!r} 直接推进至 {next_stage!r}",
                code="INVALID_DEAL_STAGE_TRANSITION",
            )
        if expected_amount is not None:
            if expected_amount < Decimal("0.00"):
                raise InvariantError("商机预计金额不可为负", code="NEGATIVE_DEAL_AMOUNT")
            self.expected_amount = _q2(expected_amount)
        self.status = next_stage

    @action(roles=("CrmSalesManager", "admin"), description="确认商机赢单（须处于报价/谈判阶段，且默认拦截存在未结严重客诉工单的客户）")
    def win(
        self,
        tx: TxContext,
        converted_order_ref: str = "",
        block_on_critical_ticket: bool = True,
    ) -> None:
        if self.status not in ("proposal", "negotiation"):
            raise InvariantError(f"商机 {self.deal_id} 仅报价或谈判阶段可赢单", code="INVALID_DEAL_STAGE")
        acct = tx.require(CrmAccount, self.account_id)
        if acct.status != "active":
            raise InvariantError(f"客户账户 {acct.account_id} 非活跃状态，禁止赢单签约", code="CRM_ACCOUNT_NOT_ACTIVE")
        if self.expected_amount <= Decimal("0.00"):
            raise InvariantError(f"商机 {self.deal_id} 赢单金额必须大于零", code="NON_POSITIVE_WIN_AMOUNT")
        if block_on_critical_ticket:
            open_crit = [
                t
                for t in tx.query(CrmSupportTicket, account_id=self.account_id)
                if t.priority == "critical" and t.status in ("open", "in_progress")
            ]
            if open_crit:
                raise InvariantError(
                    f"客户 {acct.name} 存在未解决的严重级客诉工单 {open_crit[0].ticket_id}，须先妥善处理方可赢单",
                    code="OPEN_CRITICAL_TICKET_BLOCKS_WIN",
                )
        if converted_order_ref.strip():
            self.converted_order_ref = converted_order_ref.strip()
        self.status = "closed_won"

    @action(roles=("CrmSalesManager", "admin"), description="标记商机输单并记录复盘原因")
    def lose(self, loss_reason: str) -> None:
        if self.status not in ("prospecting", "qualification", "proposal", "negotiation"):
            raise InvariantError(f"商机 {self.deal_id} 已结案，不可重复标记输单", code="DEAL_ALREADY_CLOSED")
        if not loss_reason.strip():
            raise InvariantError("标记输单必须填写明确的输单原因", code="MISSING_LOSS_REASON")
        self.loss_reason = loss_reason.strip()
        self.status = "closed_lost"


@mod_crm.entity(kind="document")
class CrmSupportTicket(Entity):
    """标准 CRM 客户支持工单：跟踪客户咨询、故障投诉与解决关闭全生命周期。"""

    __transitions__: ClassVar[dict[str, tuple[str, ...]]] = {
        "open": ("in_progress", "resolved", "closed"),
        "in_progress": ("resolved", "closed"),
        "resolved": ("closed", "in_progress"),
        "closed": (),
    }

    ticket_id: str = field(primary_key=True, description="客服工单号")
    account_id: Ref[CrmAccount] = field(index=True, description="关联客户账户")
    subject: str = field(description="工单主题")
    priority: str = field(default="medium", index=True, description="优先级")
    resolution_summary: str = field(default="", description="处理结论摘要")
    status: str = field(default="open", index=True, description="工单状态")

    @action(roles=("CrmSupportSpecialist", "admin"), description="受理并开始处理客户工单")
    def start_work(self) -> None:
        if self.status != "open":
            raise InvariantError(f"客服工单 {self.ticket_id} 仅待处理状态可受理", code="TICKET_NOT_OPEN")
        self.status = "in_progress"

    @action(roles=("CrmSupportSpecialist", "admin"), description="填写处理方案并解决客户工单")
    def resolve(self, resolution_summary: str) -> None:
        if self.status not in ("open", "in_progress"):
            raise InvariantError(f"客服工单 {self.ticket_id} 当前状态不可解决", code="INVALID_TICKET_STATUS")
        if not resolution_summary.strip():
            raise InvariantError("解决客户工单必须填写处理结论摘要", code="MISSING_RESOLUTION_SUMMARY")
        self.resolution_summary = resolution_summary.strip()
        self.status = "resolved"

    @action(roles=("CrmSupportSpecialist", "admin"), description="客户反馈未解决，重新打开工单继续处理")
    def reopen(self, reason: str = "") -> None:
        if self.status != "resolved":
            raise InvariantError(f"客服工单 {self.ticket_id} 仅已解决状态可重开", code="TICKET_NOT_RESOLVED")
        if reason.strip():
            self.resolution_summary = f"{self.resolution_summary} [重开:{reason.strip()}]".strip()
        self.status = "in_progress"

    @action(roles=("CrmSupportSpecialist", "admin"), description="客户确认满意后关闭客服工单")
    def close(self, resolution_summary: str = "") -> None:
        if self.status not in ("open", "in_progress", "resolved"):
            raise InvariantError(f"客服工单 {self.ticket_id} 已关闭", code="TICKET_ALREADY_CLOSED")
        if resolution_summary.strip():
            self.resolution_summary = resolution_summary.strip()
        if not self.resolution_summary.strip():
            raise InvariantError("关闭客服工单前必须具备处理结论摘要", code="MISSING_RESOLUTION_SUMMARY")
        self.status = "closed"


@mod_crm.invariant(
    code="STD_CRM_PIPELINE_INTEGRITY",
    description="商机金额非负，赢单金额须为正、输单须写明原因，客服工单优先级合法且已结案须有处理摘要",
)
def inv_crm_pipeline_integrity(ctx: ReadContext) -> None:
    for deal in ctx.query(CrmDeal):
        if deal.expected_amount < Decimal("0.00"):
            raise InvariantError(f"商机 {deal.deal_id} 预计金额不可为负", code="NEGATIVE_DEAL_AMOUNT")
        if deal.status == "closed_won" and deal.expected_amount <= Decimal("0.00"):
            raise InvariantError(f"已赢单商机 {deal.deal_id} 金额必须大于零", code="NON_POSITIVE_WIN_AMOUNT")
        if deal.status == "closed_lost" and not deal.loss_reason.strip():
            raise InvariantError(f"已输单商机 {deal.deal_id} 必须填写输单原因", code="MISSING_LOSS_REASON")
    for t in ctx.query(CrmSupportTicket):
        if t.priority not in _TICKET_PRIORITIES:
            raise InvariantError(f"客服工单 {t.ticket_id} 优先级非法: {t.priority!r}", code="INVALID_TICKET_PRIORITY")
        if t.status in ("resolved", "closed") and not t.resolution_summary.strip():
            raise InvariantError(f"已解决/关闭工单 {t.ticket_id} 必须记录处理结论摘要", code="MISSING_RESOLUTION_SUMMARY")


@mod_crm.service
class CrmPipelineService(Service):
    """客户账户、售前商机漏斗与客户支持工单服务"""

    @op(roles=("CrmSalesManager", "admin"), description="建立 CRM 客户账户档案")
    def register_crm_account(
        self,
        tx: TxContext,
        account_id: str,
        party_id: Ref[BusinessParty],
        entity_id: Ref[AccountingEntity],
        name: str,
        industry: str = "",
        owner_name: str = "",
    ) -> str:
        tx.require(BusinessParty, party_id)
        tx.require(AccountingEntity, entity_id)
        tx.add(
            CrmAccount(
                account_id=account_id,
                party_id=party_id,
                entity_id=entity_id,
                name=name,
                industry=industry,
                owner_name=owner_name,
                status="active",
            )
        )
        return account_id

    @op(roles=("CrmSalesManager", "admin"), description="登记新售前销售商机")
    def create_deal(
        self,
        tx: TxContext,
        deal_id: str,
        account_id: Ref[CrmAccount],
        title: str,
        expected_amount: Decimal = Decimal("0.00"),
    ) -> str:
        acct = tx.require(CrmAccount, account_id)
        if acct.status != "active":
            raise InvariantError(f"客户账户 {account_id} 非活跃状态，禁止新建商机", code="CRM_ACCOUNT_NOT_ACTIVE")
        tx.add(
            CrmDeal(
                deal_id=deal_id,
                account_id=account_id,
                title=title,
                expected_amount=_q2(expected_amount),
                status="prospecting",
            )
        )
        return deal_id

    @op(roles=("CrmSupportSpecialist", "CrmSalesManager", "admin"), description="受理客户支持或投诉工单")
    def open_support_ticket(
        self,
        tx: TxContext,
        ticket_id: str,
        account_id: Ref[CrmAccount],
        subject: str,
        priority: str = "medium",
    ) -> str:
        tx.require(CrmAccount, account_id)
        prio = priority.strip().lower()
        if prio not in _TICKET_PRIORITIES:
            raise InvariantError(f"不支持的工单优先级: {priority!r}", code="INVALID_TICKET_PRIORITY")
        tx.add(
            CrmSupportTicket(
                ticket_id=ticket_id,
                account_id=account_id,
                subject=subject,
                priority=prio,
                status="open",
            )
        )
        return ticket_id

    @op(readonly=True, roles=("CrmSalesManager", "CrmSupportSpecialist", "admin"), description="汇总客户当前商机管道总额与未结客诉风险")
    def get_account_pipeline_summary(self, tx: ReadContext, account_id: str) -> dict[str, Any]:
        acct = tx.require(CrmAccount, account_id)
        deals = tx.query(CrmDeal, account_id=account_id)
        tickets = tx.query(CrmSupportTicket, account_id=account_id)
        open_pipeline = _q2(
            sum(
                (d.expected_amount for d in deals if d.status in ("prospecting", "qualification", "proposal", "negotiation")),
                Decimal("0.00"),
            )
        )
        won_total = _q2(sum((d.expected_amount for d in deals if d.status == "closed_won"), Decimal("0.00")))
        open_crit = [t.ticket_id for t in tickets if t.priority == "critical" and t.status in ("open", "in_progress")]
        return {
            "account_id": acct.account_id,
            "name": acct.name,
            "status": acct.status,
            "deal_count": len(deals),
            "open_pipeline_amount": str(open_pipeline),
            "closed_won_amount": str(won_total),
            "open_critical_tickets": open_crit,
        }


@mod_crm.role
class CrmSalesManager(Role):
    """售前客户与商机经理：维护客户主档、推进商机漏斗、把控赢单风险并衔接销售订单。"""

    allowed_actions = (
        CrmPipelineService.register_crm_account,
        CrmAccount.mark_dormant,
        CrmAccount.reactivate,
        CrmAccount.archive,
        CrmPipelineService.create_deal,
        CrmDeal.advance_stage,
        CrmDeal.win,
        CrmDeal.lose,
        CrmPipelineService.open_support_ticket,
    )

    @sop(trigger="收到新客户商机线索、阶段推进汇报或赢单签约申请")
    def manage_sales_pipeline(self) -> str:
        """按阶段推进商机，赢单前核验客户无未解决严重级客诉工单后正式签约转销售订单。"""
        return "按线索到谈判阶段推进商机，核验无未结严重客诉后赢单签约。"


@mod_crm.role
class CrmSupportSpecialist(Role):
    """客户支持专员：负责受理客户服务工单、推进处理、客户重开跟进与满意关单。"""

    allowed_actions = (
        CrmPipelineService.open_support_ticket,
        CrmSupportTicket.start_work,
        CrmSupportTicket.resolve,
        CrmSupportTicket.reopen,
        CrmSupportTicket.close,
    )

    @sop(trigger="收到客户服务咨询、故障报障或严重级客诉工单")
    def handle_support_tickets(self) -> str:
        """及时受理并优先处置严重级客诉工单，填写明确结论后经客户确认关单。"""
        return "按优先级受理并解决客户工单，记录结论摘要后确认关单。"


crm_pipeline.flow(
    "crm_flow",
    title="客户建档、商机漏斗赢单与客服工单主流程",
    description="客户主档建立、线索至谈判商机推进、严重客诉赢单风控及客服工单解决关闭闭环",
    entities=(CrmAccount, CrmDeal, CrmSupportTicket),
    roles=(CrmSalesManager, CrmSupportSpecialist),
)

__all__ = [
    "crm_pipeline",
    "CrmAccount",
    "CrmDeal",
    "CrmSupportTicket",
    "CrmPipelineService",
    "CrmSalesManager",
    "CrmSupportSpecialist",
]
